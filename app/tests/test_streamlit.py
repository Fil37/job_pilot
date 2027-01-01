"""The Streamlit interface (online, for one person, 2026-11-23): every page renders without error on a fresh instance,
the optional password blocks, an action goes through the owning agent and the encrypted snapshot is saved. Runs in a
separate process with a temporary instance folder and snapshot store (your real data is never touched)."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from conftest import run_main  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = r'''
import json, sys
from streamlit.testing.v1 import AppTest
out = {}
for page in ["Accueil", "Offre", "Projets", "Supervision", "Premiers pas"]:
    at = AppTest.from_file("app/web/streamlit_app.py", default_timeout=120)
    at.session_state["page"] = page
    at.session_state["auth"] = True
    at.run()
    out[page] = [str(e.value)[:200] for e in at.exception]
at = AppTest.from_file("app/web/streamlit_app.py", default_timeout=120)
at.run()
out["gate"] = bool(at.text_input) and not at.sidebar.radio
at = AppTest.from_file("app/web/streamlit_app.py", default_timeout=120)
at.session_state["page"] = "Premiers pas"
at.session_state["auth"] = True
at.run()
roles = next(t for t in at.text_area if t.label.startswith("Postes"))
roles.set_value("Data engineer")
next(m for m in at.multiselect if m.label == "Contrats").set_value(["CDI"])
next(b for b in at.button if "Enregistrer ma recherche" in b.label).click()
at.run()
out["after_save"] = [str(e.value)[:200] for e in at.exception]
print("RESULT" + json.dumps(out))
'''


def test_streamlit_pages_password_and_snapshot():
    try:
        import streamlit  # noqa: F401
        from cryptography.fernet import Fernet
    except ImportError:
        return
    tmp = Path(tempfile.mkdtemp())
    env = {**os.environ, "JOB_PILOT_INSTANCE_DIR": str(tmp / "instance"), "JOB_PILOT_SNAPSHOT_DIR": str(tmp / "store"),
           "JOB_PILOT_SNAPSHOT_KEY": Fernet.generate_key().decode(), "JOB_PILOT_APP_PASSWORD": "secret-password-1",
           "DEEPSEEK_API_KEY": ""}
    r = subprocess.run([sys.executable, "-c", SCRIPT], capture_output=True, text=True, cwd=ROOT, env=env, timeout=600)
    line = next((x for x in r.stdout.splitlines() if x.startswith("RESULT")), None)
    assert line, (r.stdout[-1500:], r.stderr[-1500:])
    out = json.loads(line[6:])
    for page in ["Accueil", "Offre", "Projets", "Supervision", "Premiers pas"]:
        assert out[page] == [], (page, out[page])
    assert out["gate"] is True and out["after_save"] == []
    inst = json.loads((tmp / "instance" / "job_pilot.json").read_text(encoding="utf-8"))
    assert inst["criteria"]["roles"] == ["Data engineer"]
    meta = json.loads((tmp / "store" / "main.json").read_text(encoding="utf-8"))
    assert meta["version"] >= 1 and b"Data engineer" not in (tmp / "store" / "main.bin").read_bytes()   # saved, encrypted


PASTE_PREP = r'''
import json, sqlite3, sys
from pathlib import Path
S = Path(sys.argv[1]); sys.path.insert(0, "app/tests"); sys.path.insert(0, ".")
(S / "instance").mkdir(parents=True, exist_ok=True)
(S / "store").mkdir(parents=True, exist_ok=True)
from conftest import make_instance
import test_fit_audit as t
from app.agent.agent000_job_pilot import Orchestrator
inst = make_instance(S / "instance")
(S / "instance" / "job_pilot.json").write_text(json.dumps(inst, ensure_ascii=False))
o = Orchestrator(db_path=S / "instance" / "job_pilot.db", instance=inst, runs_dir=S / "instance" / "runs", backup=False)
o.instance_path = S / "instance" / "job_pilot.json"
o.startup()
t.seed(o, 1)
t.run_with_model(o, "relecture", [])
with sqlite3.connect(o.db_path) as c:
    c.execute("UPDATE offers SET description_complete=0")
'''
PASTE_RUN = r'''
import json, os, sqlite3
from streamlit.testing.v1 import AppTest
at = AppTest.from_file("app/web/streamlit_app.py", default_timeout=120)
at.session_state["page"] = "Offre"; at.session_state["auth"] = True; at.session_state["offer"] = "o0"
at.run()
next(x for x in at.text_area if x.label == "Texte complet").set_value(
    "Vous concevrez des cartes électroniques numériques.\\n" + "Présentation de l'entreprise et de ses activités. " * 6)
next(b for b in at.button if "Coller le texte complet" in b.label).click()
at.run()
import time
db = os.environ["JOB_PILOT_INSTANCE_DIR"] + "/job_pilot.db"
for _ in range(60):                         # the re-reading runs in a thread of the server: wait for it
    runs = [r[0] for r in sqlite3.connect(db).execute("SELECT title FROM sup_runs WHERE status!='running'")]
    if any("texte collé" in r for r in runs):
        break
    time.sleep(0.5)
time.sleep(1)
meta = json.load(open(os.environ["JOB_PILOT_SNAPSHOT_DIR"] + "/main.json"))
print("RESULT" + json.dumps({"exc": [str(e.value)[:200] for e in at.exception], "runs": runs,
                             "flash": [x.value for x in at.success], "lease": meta.get("lease_owner")}))
'''


def test_a_pasted_text_starts_the_re_ranking():
    """ACT_SUCCESS_IS_TRUTHY and REREAD_IN_BACKGROUND (real cases 2026-12-08: 10 offers pasted online, none judged
    again; then readings cut by a reload of the page): pasting the full text of an offer saves it AND reads it again in
    a thread of the server, whose result is saved and the lease released."""
    try:
        import streamlit  # noqa: F401
        from cryptography.fernet import Fernet
    except ImportError:
        return
    tmp = Path(tempfile.mkdtemp())
    subprocess.run([sys.executable, "-c", PASTE_PREP, str(tmp)], check=True, cwd=ROOT, capture_output=True, timeout=300)
    env = {**os.environ, "JOB_PILOT_INSTANCE_DIR": str(tmp / "instance"), "JOB_PILOT_SNAPSHOT_DIR": str(tmp / "store"),
           "JOB_PILOT_SNAPSHOT_KEY": Fernet.generate_key().decode(), "JOB_PILOT_APP_PASSWORD": "secret-password-1",
           "JOB_PILOT_DATABASE_URL": "", "DEEPSEEK_API_KEY": ""}
    r = subprocess.run([sys.executable, "-c", PASTE_RUN], capture_output=True, text=True, cwd=ROOT, env=env, timeout=600)
    line = next((x for x in r.stdout.splitlines() if x.startswith("RESULT")), None)
    assert line, (r.stdout[-1500:], r.stderr[-1500:])
    out = json.loads(line[6:])
    assert out["exc"] == [] and "relecture o0 (texte collé)" in out["runs"], out
    assert out["lease"] is None                       # the data are free again once the reading is saved


TP_RUN = r'''
import json, os, sys, time
sys.path.insert(0, "app/tests")
import test_tp as t
from app.agent import INSTANCE_DIR, common_tp
assert str(INSTANCE_DIR) == os.environ["JOB_PILOT_INSTANCE_DIR"] != "", INSTANCE_DIR        # never your real instance
from app.agent.agent000_job_pilot import Orchestrator
o = Orchestrator(); o.startup(); t.project(o)
real = common_tp.make_llm
def fake(ctx, agent_id):
    ctx.llm_transport = t.transport_for(lambda n, body: t.answer(json.loads(body["messages"][1]["content"])))
    return real(ctx, agent_id)
common_tp.make_llm = fake
common_tp.link_answers.__code__ = (lambda ctx, http, url: False).__code__
common_tp.step_sources = lambda *a: []
from streamlit.testing.v1 import AppTest
at = AppTest.from_file("app/web/streamlit_app.py", default_timeout=120)
at.session_state["page"] = "Projets"; at.session_state["auth"] = True; at.session_state["brief"] = "b_tp"
at.run()
exc = [str(e.value)[:300] for e in at.exception]
next(b for b in at.button if b.label == "Générer le document").click()
at.run()
for _ in range(60):
    if common_tp.load_tp(o.runs_dir, "b_tp"):
        break
    time.sleep(0.5)
time.sleep(2)
at.run()
exc += [str(e.value)[:300] for e in at.exception]
closed = [e.label for e in at.expander]
next(c for c in at.checkbox if "Étape 1" in c.label).check().run()
next(b for b in at.button if b.label == "Enregistrer mon avancement").click().run()
exc += [str(e.value)[:300] for e in at.exception]
tp = common_tp.load_tp(o.runs_dir, "b_tp") or {}
meta = json.load(open(os.environ["JOB_PILOT_SNAPSHOT_DIR"] + "/main.json"))
print("RESULT" + json.dumps({"exc": exc, "closed": closed, "done": tp.get("done"), "steps": len(tp.get("steps") or []),
                             "errors": [e.value for e in at.error], "lease": meta.get("lease_owner")}))
'''


def test_the_hands_on_document_online():
    """« Générer le document » (2026-12-28): written in a thread of the server, shown with its closed panels, saved online,
    the lease released, and your ticked boxes kept."""
    try:
        import streamlit  # noqa: F401
        from cryptography.fernet import Fernet
    except ImportError:
        return
    tmp = Path(tempfile.mkdtemp())
    subprocess.run([sys.executable, "-c", PASTE_PREP, str(tmp)], check=True, cwd=ROOT, capture_output=True, timeout=300)
    env = {**os.environ, "JOB_PILOT_SNAPSHOT_DIR": str(tmp / "store"),
           "JOB_PILOT_SNAPSHOT_KEY": Fernet.generate_key().decode(), "JOB_PILOT_APP_PASSWORD": "secret-password-1",
           "JOB_PILOT_DATABASE_URL": "", "JOB_PILOT_INSTANCE_DIR": str(tmp / "instance"), "DEEPSEEK_API_KEY": "test-key-long"}
    # conftest blanks the online variables at import: they are put back for the page
    code = TP_RUN.replace("import test_tp as t\n", "keep = dict(os.environ)\nimport conftest\nos.environ.update(keep)\nimport test_tp as t\n")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT, env=env, timeout=600)
    line = next((x for x in r.stdout.splitlines() if x.startswith("RESULT")), None)
    assert line, (r.stdout[-1500:], r.stderr[-2500:])
    out = json.loads(line[6:])
    assert out["exc"] == [] and out["steps"] == 6 and out["done"] == [1] and out["errors"] == [], out
    assert "Voir la solution" in out["closed"] and out["lease"] is None, out


LANG_RUN = r'''
import json, os, sys, types
sys.path.insert(0, "app/tests")
sys.modules["conftest"] = types.SimpleNamespace(SCHEMAS={"words": {"skill_lexicon": {}}}, FakeWeb=None, env_vars=None,
                                                ft_offer=None, make_orch=None, run_main=None)
import yaml
from pathlib import Path
from app.agent import INSTANCE_DIR
assert str(INSTANCE_DIR) == os.environ["JOB_PILOT_INSTANCE_DIR"], INSTANCE_DIR
from app.agent import common_language as cl
src = Path("app/tests/test_two_languages.py").read_text(encoding="utf-8")
ns = {}
exec(src[src.index("FR = {"):src.index("class Model")], ns)
from app.agent.agent000_job_pilot import Orchestrator
o = Orchestrator(); o.startup()
o.act("agent001", "save_profile", yaml_text=yaml.safe_dump(ns["FR"], allow_unicode=True))
import app.agent.agent001_profile_builder as a1
def fake(client, system, payload, check, **k):
    if "texts" in payload:
        ans = {"texts": {x: ns["EN"].get(t, t) for x, t in payload["texts"].items()}}
    else:
        ans = {"projects": [{"name": "Robot suiveur", "kind": "personal", "bullets": [{"text": "Robot en Python.", "skills": ["python"]}]}]}
    return (ans, check(ans), 0)
a1.ask_with_corrections = fake
a1._portfolio_text = lambda ctx, url: {"text": "Robot suiveur\\nRobot en Python.\\n" + "Les projets de la page. " * 20, "method": "page publique", "pages": 1}
from streamlit.testing.v1 import AppTest
exc = []
def page(name):
    at = AppTest.from_file("app/web/streamlit_app.py", default_timeout=120)
    at.session_state["page"] = name; at.session_state["auth"] = True; at.session_state["offer"] = "o0"
    at.run(); exc.extend(str(e.value)[:300] for e in at.exception)
    return at
def click(at, label):
    next(b for b in at.button if b.label == label).click().run(); exc.extend(str(e.value)[:300] for e in at.exception)
offer = page("Offre")
before = [w.value for w in offer.warning]
r = next(x for x in offer.radio if x.label.startswith("Langue"))
first = r.value
r.set_value("en").run(); after = [w.value for w in offer.warning]
at = page("Premiers pas")
click(at, "Proposer la version en anglais")
shown = next(x.value for x in at.text_area if "en anglais" in x.label)
next(b for b in at.button if b.label == "Valider ce profil" and "profile_en" in str(b.proto.form_id)).click().run()
saved = bool(cl.own_profile(o.instance, "en"))
next(x for x in at.text_input if "lien" in x.label).set_value("https://a.fr/")
click(at, "Lire mon portfolio"); click(at, "Ajouter au brouillon de mon profil")
print("RESULT" + json.dumps({"exc": exc, "first": first, "before": before, "after": after, "shown": shown, "saved": saved,
      "draft": (INSTANCE_DIR / "profile.draft.yaml").read_text(encoding="utf-8")}))
'''


def test_the_two_profiles_and_the_portfolio_on_the_page():
    """TWO_LANGUAGES: language choice on the offer page, English version proposed then validated, portfolio project added."""
    try:
        import streamlit  # noqa: F401
        from cryptography.fernet import Fernet
    except ImportError:
        return
    tmp = Path(tempfile.mkdtemp())
    subprocess.run([sys.executable, "-c", PASTE_PREP, str(tmp)], check=True, cwd=ROOT, capture_output=True, timeout=300)
    env = {**os.environ, "JOB_PILOT_INSTANCE_DIR": str(tmp / "instance"), "JOB_PILOT_SNAPSHOT_DIR": str(tmp / "store"),
           "JOB_PILOT_SNAPSHOT_KEY": Fernet.generate_key().decode(), "JOB_PILOT_APP_PASSWORD": "secret-password-1",
           "JOB_PILOT_DATABASE_URL": "", "DEEPSEEK_API_KEY": "test-key-long"}
    r = subprocess.run([sys.executable, "-c", LANG_RUN], capture_output=True, text=True, cwd=ROOT, env=env, timeout=600)
    line = next((x for x in r.stdout.splitlines() if x.startswith("RESULT")), None)
    assert line, (r.stdout[-1500:], r.stderr[-2500:])
    out = json.loads(line[6:])
    assert out["exc"] == [] and out["first"] == "fr" and out["saved"], out
    assert not any("profil anglais" in x for x in out["before"]) and any("profil anglais" in x for x in out["after"]), out
    assert "Junior data engineer" in out["shown"] and "Robot suiveur" in out["draft"]


STALE_RUN = r'''
import json, os
from pathlib import Path
from streamlit.testing.v1 import AppTest
at = AppTest.from_file("app/web/streamlit_app.py", default_timeout=120)
at.session_state["page"] = "Accueil"; at.session_state["auth"] = True
at.run()
os.environ["_JOB_PILOT_CODE_STAMP"] = "0"                 # an update arrived: the modules are loaded again
at.run()
from app.agent import INSTANCE_DIR, common_cloud as cloud
s = cloud.store_from_env()
if s.version() == 0:
    cloud.push(s, INSTANCE_DIR)
at.session_state["pulled"] = False
at.run()
other = Path(os.environ["OTHER"]); other.mkdir()
cloud.pull(s, other); newer = cloud.push(s, other)        # GitHub Actions saved meanwhile
at.session_state["page"] = "Premiers pas"
at.run()
next(b for b in at.button if b.label == "Enregistrer les réglages de collecte").click().run()
print("RESULT" + json.dumps({"exc": [str(e.value)[:300] for e in at.exception], "newer": newer, "here": cloud.local_version(INSTANCE_DIR),
                             "warning": [w.value for w in at.warning]}))
'''


def test_a_newer_snapshot_after_an_update_reloads_instead_of_breaking_the_page():
    """STALE_STORE (real case 2026-12-23)."""
    try:
        import streamlit  # noqa: F401
        from cryptography.fernet import Fernet
    except ImportError:
        return
    tmp = Path(tempfile.mkdtemp())
    subprocess.run([sys.executable, "-c", PASTE_PREP, str(tmp)], check=True, cwd=ROOT, capture_output=True, timeout=300)
    env = {**os.environ, "JOB_PILOT_INSTANCE_DIR": str(tmp / "instance"), "JOB_PILOT_SNAPSHOT_DIR": str(tmp / "store"),
           "JOB_PILOT_SNAPSHOT_KEY": Fernet.generate_key().decode(), "JOB_PILOT_APP_PASSWORD": "secret-password-1",
           "JOB_PILOT_DATABASE_URL": "", "DEEPSEEK_API_KEY": "", "OTHER": str(tmp / "other")}
    r = subprocess.run([sys.executable, "-c", STALE_RUN], capture_output=True, text=True, cwd=ROOT, env=env, timeout=600)
    line = next((x for x in r.stdout.splitlines() if x.startswith("RESULT")), None)
    assert line, (r.stdout[-1500:], r.stderr[-2500:])
    out = json.loads(line[6:])
    assert out["exc"] == [] and out["here"] == out["newer"] and any("rechargées" in w for w in out["warning"]), out


LINK_RUN = r'''
import json, os, sys, time
import types
sys.path.insert(0, "app/tests")
sys.modules["conftest"] = types.SimpleNamespace(run_main=None)      # the real one blanks the temporary folder set here
import test_one_link as t
from app.agent import INSTANCE_DIR
assert str(INSTANCE_DIR) == os.environ["JOB_PILOT_INSTANCE_DIR"], INSTANCE_DIR
from streamlit.testing.v1 import AppTest
url = "https://a.fr/1"
t.link.pages._robots_ok = lambda *a: True
with t.World({url: t.PAGE}):
    at = AppTest.from_file("app/web/streamlit_app.py", default_timeout=120).run()
    next(x for x in at.text_input if x.label == "Lien de l'offre").set_value(url)
    next(b for b in at.button if b.label == "Lire l'offre").click().run()
    draft = {x.label: x.value for x in at.text_input}
    next(b for b in at.button if b.label == "Ajouter et évaluer").click().run()
    title = at.title[0].value if at.title else ""
    text = " ".join(str(m.value) for m in at.markdown)
    from app.agent import DB_PATH, db_connect
    for _ in range(80):
        with db_connect(DB_PATH) as c:
            runs = [r[0] for r in c.execute("SELECT title FROM sup_runs WHERE completed_at IS NOT NULL")]
        if any("relecture" in r for r in runs):
            break
        time.sleep(0.5)
    with db_connect(DB_PATH) as c:
        offers = [tuple(r) for r in c.execute("SELECT title, company, source_id, description_complete FROM offers")]
    print("RESULT" + json.dumps({"exc": [str(e.value)[:300] for e in at.exception], "draft": draft, "offers": offers,
          "page": at.session_state["page"], "runs": runs, "shown": "Ingénieur FPGA" in title + text}))
'''


def test_an_offer_added_from_a_link_on_the_page():
    """ONE_LINK: the link is read, the draft shown, the offer added, opened and judged."""
    try:
        import streamlit  # noqa: F401
        from cryptography.fernet import Fernet
    except ImportError:
        return
    tmp = Path(tempfile.mkdtemp())
    env = {**os.environ, "JOB_PILOT_INSTANCE_DIR": str(tmp / "instance"), "JOB_PILOT_SNAPSHOT_DIR": str(tmp / "store"),
           "JOB_PILOT_SNAPSHOT_KEY": Fernet.generate_key().decode(), "JOB_PILOT_APP_PASSWORD": "",
           "JOB_PILOT_EXTERNAL_AUTH": "1", "JOB_PILOT_DATABASE_URL": "", "DEEPSEEK_API_KEY": ""}
    r = subprocess.run([sys.executable, "-c", LINK_RUN], capture_output=True, text=True, cwd=ROOT, env=env, timeout=600)
    line = next((x for x in r.stdout.splitlines() if x.startswith("RESULT")), None)
    assert line, (r.stdout[-1500:], r.stderr[-2500:])
    out = json.loads(line[6:])
    assert out["exc"] == [] and out["draft"]["Titre"] == "Ingénieur FPGA" and out["draft"]["Ville"] == "Grenoble", out
    assert out["offers"] == [["Ingénieur FPGA", "Acme", "manual", 1]] and out["page"] == "Offre" and out["shown"], out
    assert any("relecture" in x for x in out["runs"]), out


FAILCLOSED = r'''
import json
from streamlit.testing.v1 import AppTest
at = AppTest.from_file("app/web/streamlit_app.py", default_timeout=120)
at.run()
print("RESULT" + json.dumps({"error": [str(e.value)[:200] for e in at.error], "sidebar": bool(at.sidebar.radio)}))
'''


def test_hosted_without_password_fails_closed():
    """HOSTED_FAIL_CLOSED: with a cloud store configured (hosted) and no password, the app must refuse access
    rather than expose personal dossiers; declaring an upstream auth (JOB_PILOT_EXTERNAL_AUTH=1) opens it again."""
    try:
        import streamlit  # noqa: F401
        from cryptography.fernet import Fernet
    except ImportError:
        return
    tmp = Path(tempfile.mkdtemp())
    base = {**os.environ, "JOB_PILOT_INSTANCE_DIR": str(tmp / "instance"), "JOB_PILOT_SNAPSHOT_DIR": str(tmp / "store"),
            "JOB_PILOT_SNAPSHOT_KEY": Fernet.generate_key().decode(), "JOB_PILOT_APP_PASSWORD": "",
            "JOB_PILOT_EXTERNAL_AUTH": "", "JOB_PILOT_DATABASE_URL": "", "DEEPSEEK_API_KEY": ""}

    def run(env):
        r = subprocess.run([sys.executable, "-c", FAILCLOSED], capture_output=True, text=True, cwd=ROOT, env=env,
                           timeout=600)
        line = next((x for x in r.stdout.splitlines() if x.startswith("RESULT")), None)
        assert line, (r.stdout[-1500:], r.stderr[-1500:])
        return json.loads(line[6:])

    closed = run(base)
    assert closed["error"] and not closed["sidebar"], closed                 # hosted + no secret -> fail closed
    opened = run({**base, "JOB_PILOT_EXTERNAL_AUTH": "1"})
    assert not opened["error"] and opened["sidebar"], opened                 # upstream auth declared -> open


BROWSER_COOKIE = r'''
import hashlib, hmac, json, os, sys, time, types
from streamlit.testing.v1 import AppTest
pw, snap = os.environ["JOB_PILOT_APP_PASSWORD"], os.environ["JOB_PILOT_SNAPSHOT_KEY"]
key = hmac.new(snap.encode(), f"job-pilot-auth-cookie-v1:{hashlib.sha256(pw.encode()).hexdigest()}".encode(),
               hashlib.sha256).digest()
exp = int(time.time()) + 3600
valid = f"{exp}.{hmac.new(key, f'v1:{exp}'.encode(), hashlib.sha256).hexdigest()}"
fake = types.ModuleType("extra_streamlit_components")


class CookieManager:                                   # the browser component, as it answers once the page loaded
    def __init__(self, key="init"):
        self.cookies = dict(BROWSER)

    def set(self, *a, **k):
        pass

    def delete(self, *a, **k):
        pass


fake.CookieManager = CookieManager
sys.modules["extra_streamlit_components"] = fake
out = {}
for name, token, extra in [("valid", valid, {}), ("forged", f"{exp}.{'0' * 64}", {}),
                           ("logged_out", valid, {"logged_out": True})]:
    BROWSER = {"job_pilot_auth": token}
    at = AppTest.from_file("app/web/streamlit_app.py", default_timeout=120)
    for k, v in extra.items():
        at.session_state[k] = v
    at.run()
    out[name] = {"form": any(x.label == "Mot de passe" for x in at.text_input), "app": bool(at.sidebar.radio), "exc": [str(e.value)[:200] for e in at.exception]}
print("RESULT" + json.dumps(out))
'''


def test_a_refresh_keeps_the_login_through_the_browser_cookie():
    """BROWSER_COOKIE_READ (cas réel 2026-12-18 : en ligne, chaque actualisation redemandait le mot de passe) : le
    proxy de Streamlit Community Cloud retire le cookie de la requête, il est donc relu dans le navigateur par le
    composant. Un cookie signé valide ouvre l'application ; un cookie falsifié, ou une session qui vient de se
    déconnecter, redemandent le mot de passe."""
    try:
        import streamlit  # noqa: F401
        from cryptography.fernet import Fernet
    except ImportError:
        return
    tmp = Path(tempfile.mkdtemp())
    env = {**os.environ, "JOB_PILOT_INSTANCE_DIR": str(tmp / "instance"), "JOB_PILOT_SNAPSHOT_DIR": str(tmp / "store"),
           "JOB_PILOT_SNAPSHOT_KEY": Fernet.generate_key().decode(), "JOB_PILOT_APP_PASSWORD": "secret-password-1",
           "JOB_PILOT_DATABASE_URL": "", "DEEPSEEK_API_KEY": ""}
    r = subprocess.run([sys.executable, "-c", BROWSER_COOKIE], capture_output=True, text=True, cwd=ROOT, env=env,
                       timeout=600)
    line = next((x for x in r.stdout.splitlines() if x.startswith("RESULT")), None)
    assert line, (r.stdout[-1500:], r.stderr[-1500:])
    out = json.loads(line[6:])
    assert out["valid"] == {"form": False, "app": True, "exc": []}, out
    assert out["forged"]["form"] and not out["forged"]["app"], out
    assert out["logged_out"]["form"] and not out["logged_out"]["app"], out


if __name__ == "__main__":
    run_main(globals())
