"""job_pilot online (Streamlit), for one person (2026-11-23).

    streamlit run app/web/streamlit_app.py

Same agents, same actions as the Flask interface (agent000.act); this file only reads the base and asks the owning
agents to act. Online, the instance folder (your base, profile, criteria, files) is restored from its encrypted snapshot
(common_cloud.py) at the start and saved after each action; while GitHub Actions runs a chain, the page is read-only.
Secrets (Streamlit settings → Secrets): DEEPSEEK_API_KEY, JOB_PILOT_DATABASE_URL, JOB_PILOT_SNAPSHOT_KEY, optional
JOB_PILOT_APP_PASSWORD, IMAP_PASSWORD, PORTFOLIO_TOKEN, JOB_PILOT_GITHUB_TOKEN (button that runs a chain on GitHub
Actions now). Locally without them: your usual app/instance folder.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# STREAMLIT_IMPORT_PATH (real case 2026-11-23): `streamlit run app/web/streamlit_app.py` puts app/web/ first on the path,
# where app.py (the Flask interface) would shadow the package `app`. The project root goes first, app/web/ out.
_here = Path(__file__).resolve().parent
sys.path[:] = [x for x in sys.path if Path(x or ".").resolve() != _here]
sys.path.insert(0, str(ROOT))
if "app" in sys.modules and not hasattr(sys.modules["app"], "__path__"):
    del sys.modules["app"]

import streamlit as st  # noqa: E402


def _fresh_code() -> None:
    """STALE_ORCHESTRATOR: when an update changed a file of the agents or the schemas since the last run of this
    process, job_pilot's modules are imported again from scratch (Streamlit only reruns this script)."""
    files = [*(ROOT / "app" / "agent").glob("*.py"), *(ROOT / "app" / "schemas").glob("*.json")]
    stamp = str(max((f.stat().st_mtime_ns for f in files), default=0))
    if os.environ.get("_JOB_PILOT_CODE_STAMP") not in (None, stamp):
        for name in [m for m in sys.modules if m == "app" or m.startswith("app.")]:
            del sys.modules[name]
    os.environ["_JOB_PILOT_CODE_STAMP"] = stamp


_fresh_code()

st.set_page_config(page_title="Job Pilot", page_icon=":material/explore:", layout="wide")

_AUTH_COOKIE_NAME = "job_pilot_auth"
_AUTH_COOKIE_TTL = timedelta(days=30)
_AUTH_COOKIE_MANAGER = None


def _auth_cookie_manager():
    """Cookie component used only to issue/revoke the signed remember-me cookie."""
    global _AUTH_COOKIE_MANAGER
    if _AUTH_COOKIE_MANAGER is None:
        try:
            import extra_streamlit_components as stx
        except ImportError:
            return None
        _AUTH_COOKIE_MANAGER = stx.CookieManager(key="job-pilot-auth-cookie")
    return _AUTH_COOKIE_MANAGER


def _auth_cookie_key(password: str) -> bytes | None:
    """Derive a purpose-specific key from existing high-entropy deployment secrets."""
    snapshot_key = os.environ.get("JOB_PILOT_SNAPSHOT_KEY")
    if not snapshot_key:
        return None
    password_hash = hashlib.sha256(password.encode()).hexdigest()
    return hmac.new(snapshot_key.encode(), f"job-pilot-auth-cookie-v1:{password_hash}".encode(), hashlib.sha256).digest()


def _auth_cookie_value(password: str, expires_at: int) -> str | None:
    key = _auth_cookie_key(password)
    if not key:
        return None
    signature = hmac.new(key, f"v1:{expires_at}".encode(), hashlib.sha256).hexdigest()
    return f"{expires_at}.{signature}"


def _browser_auth_cookie() -> str | None:
    """BROWSER_COOKIE_READ: the remember-me cookie as the browser holds it, read by the cookie component in the page.
    Needed online (real case 2026-12-18: every refresh asked for the password again): the Streamlit Community Cloud
    proxy strips almost every cookie from the request, so st.context.cookies never sees it. The component answers
    once the page has loaded and Streamlit reruns the script by itself; until then this returns None. Ignored after
    « Se déconnecter » in the same session (the component may still hold the deleted cookie)."""
    if st.session_state.get("logged_out"):
        return None
    manager = _auth_cookie_manager()
    value = (getattr(manager, "cookies", None) or {}).get(_AUTH_COOKIE_NAME) if manager else None
    return str(value) if value else None


def _valid_auth_cookie(password: str, token: str | None = None) -> bool:
    """A signed, unexpired remember-me token: the one given, else the one in the request (works locally)."""
    token = token or st.context.cookies.get(_AUTH_COOKIE_NAME)
    key = _auth_cookie_key(password)
    if not token or not key:
        return False
    try:
        exp_text, supplied = token.split(".", 1)
        expires_at = int(exp_text)
    except (ValueError, TypeError):
        return False
    now = int(time.time())
    if expires_at <= now or expires_at > now + int(_AUTH_COOKIE_TTL.total_seconds()) + 60:
        return False
    expected = hmac.new(key, f"v1:{expires_at}".encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(supplied, expected)


def _remember_auth(password: str) -> None:
    value = _auth_cookie_value(password, int(time.time() + _AUTH_COOKIE_TTL.total_seconds()))
    manager = _auth_cookie_manager()
    if value and manager:
        manager.set(_AUTH_COOKIE_NAME, value, key="job-pilot-auth-set", path="/",
                    expires_at=datetime.now(timezone.utc) + _AUTH_COOKIE_TTL, secure=True, same_site="lax")


def _secrets_to_env() -> None:
    """Streamlit secrets become environment variables BEFORE job_pilot is imported (paths and keys are read there)."""
    try:
        items = {k: v for k, v in st.secrets.items() if isinstance(v, (str, int, float))}
    except Exception:  # noqa: BLE001 - no secrets file locally
        items = {}
    for k, v in items.items():
        os.environ.setdefault(k, str(v))
    if os.environ.get("JOB_PILOT_DATABASE_URL"):            # online: the instance lives in a temporary folder
        os.environ.setdefault("JOB_PILOT_INSTANCE_DIR", str(Path(tempfile.gettempdir()) / "job_pilot_instance"))


_secrets_to_env()

from app.agent import INSTANCE_DIR, NotFound, db_connect, load_schemas, runs_path  # noqa: E402
from app.agent import common_cloud as cloud  # noqa: E402
from app.agent import common_board, common_tp, common_tp_view  # noqa: E402
from app.agent.agent000_job_pilot import Orchestrator, application_params, build_digest, setup_checks  # noqa: E402
from app.agent.common_profile import load_profile  # noqa: E402
from app.agent.common_projects import hw_item  # noqa: E402
from app.agent.common_text import download_name  # noqa: E402
from app.agent.common_scoring import project_gain, skill_label  # noqa: E402
from app.agent import common_language as cl
from app.agent.common_audit import compare_reference, package_review  # noqa: E402

WORDS = load_schemas()["words"]
FR = {**WORDS["ui_text"]["fr"], **WORDS.get("skill_text", {}).get("fr", {})}
PATTERNS = [(re.compile(a), b) for a, b in WORDS.get("ui_patterns", {}).get("fr", [])]


def tr(text) -> str:
    """The French label of an interface or agent message (the same tables as the Flask interface)."""
    if not isinstance(text, str) or not text:
        return text
    if text in FR:
        return FR[text]
    for rx, rep in PATTERNS:
        text = rx.sub(rep, text)
    return text


MD_SPECIAL = re.compile(r"([\\`*_\[\]$~|<>#])")


def md(text) -> str:
    """MD_ESCAPE (real case 2026-11-25: offer and model texts broke the page layout: a '$' opened a formula, '*' or '_'
    italics, '[' a link). Texts from offers, companies and models are escaped before going into Markdown."""
    return MD_SPECIAL.sub(r"\\\1", str(text or ""))


def file_md(text) -> str:
    """NO_OUTSIDE_IMAGE (prompt injection audit 2026-12-31): a file written with texts of offers and models keeps its titles and
    lists, but no image is loaded (its address would tell a stranger that you opened it, and could carry your data) and a link
    shows where it goes."""
    text, before = re.sub(r"!+\[", "[", str(text or "")), None
    while text != before:                                 # a link around an image: the inner one first
        before, text = text, re.sub(r"\[([^\[\]]*)\]\(\s*<?([^)\s>]+)[^)]*\)", r"\1 (\2)", text)
    return text


STATE_COLOR = {"keep": "green", "succeeded": "green", "healthy": "green", "ready": "green", "ok": "green",
               "reject": "red", "failed": "red", "critical": "red", "missing": "red",
               "review": "orange", "partial": "orange", "degraded": "orange",
               "running": "blue", "sent": "blue", "optional": "gray"}


def skin() -> None:
    """Studio Kit 1.2 « console » look on top of the Streamlit theme (web overhaul 2026-12-07): monospace for headings,
    figures and buttons, thin borders, small radii, no shadow; the magenta family colour stays the accent."""
    st.markdown("""<style>
      :root { --jp-mono: ui-monospace, "SFMono-Regular", "JetBrains Mono", Menlo, Consolas, "DejaVu Sans Mono", monospace;
              --jp-accent: #c42a9e; --jp-line: rgba(128,128,128,.28); }
      @media (prefers-color-scheme: dark) { :root { --jp-accent: #ff63d6; } }
      .block-container { padding-top: 2.2rem; max-width: 1180px; }
      h1, h2, h3, [data-testid="stMetricValue"], .stButton > button, .stDownloadButton > button, .stLinkButton > a,
      [data-testid="stExpander"] summary { font-family: var(--jp-mono) !important; letter-spacing: 0 !important; }
      .jp-head h1 { font-size: 1.5rem; margin: 0; } .jp-head h1:before { content: "~/ "; opacity: .55; font-weight: 400; }
      .jp-head p { margin: 4px 0 14px; opacity: .75; }
      .jp-config { border: 1px solid var(--jp-line); border-radius: 4px; font-family: var(--jp-mono); font-size: .86rem;
                   margin-bottom: 16px; overflow: hidden; }
      .jp-config header { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 4px 14px; padding: 7px 12px;
                          border-bottom: 1px solid var(--jp-line); background: rgba(128,128,128,.08); opacity: .9; font-size: .78rem; }
      .jp-config header b:before { content: "> "; color: var(--jp-accent); }
      .jp-kv { display: grid; grid-template-columns: 1.1em minmax(12ch, 17ch) minmax(8ch, 11ch) 1fr; gap: 2px 12px;
               padding: 8px 12px; border-bottom: 1px dashed var(--jp-line); align-items: baseline; }
      .jp-kv:last-child { border-bottom: 0; }
      .jp-kv .k, .jp-kv .c { opacity: .75; } .jp-kv .v { font-weight: 700; }
      .jp-kv.good .v, .jp-kv.good .m { color: #2fae7a; } .jp-kv.warn .v, .jp-kv.warn .m { color: #d99a1e; }
      .jp-kv.bad .v, .jp-kv.bad .m { color: #e0564f; }
      @media (max-width: 640px) { .jp-kv { grid-template-columns: 1.1em 1fr auto; } .jp-kv .c { grid-column: 2 / -1; } }
      [data-testid="stMetric"] { border-radius: 4px; padding: 12px 14px; border: 1px solid var(--jp-line); }
      .stButton > button, .stDownloadButton > button, .stLinkButton > a { border-radius: 4px; font-size: .85rem; }
      [data-testid="stExpander"] details, [data-testid="stVerticalBlockBorderWrapper"] { border-radius: 4px !important; }
    </style>""", unsafe_allow_html=True)


def hero(title: str, subtitle: str) -> None:
    """The page head in the console look; texts are HTML-escaped (they may come from an offer)."""
    import html as _html
    st.markdown(f'<div class="jp-head"><h1>{_html.escape(title)}</h1><p>{_html.escape(subtitle)}</p></div>',
                unsafe_allow_html=True)


MARK = {"good": "&#10003;", "warn": "!", "bad": "!"}   # text marks, not emoji (check mark / exclamation)


def config_block(name: str, note: str, lines: list[tuple[str, str, str, str]]) -> None:
    """A .config block: (state, label, value, comparison) per line, every text escaped; figures from common_board."""
    import html as _html
    e = _html.escape
    body = "".join(f'<div class="jp-kv {st_}"><span class="m">{MARK[st_]}</span><span class="k">{e(k)}</span>'
                   f'<span class="v">{e(str(v))}</span><span class="c">{e(c)}</span></div>' for st_, k, v, c in lines)
    st.markdown(f'<section class="jp-config"><header><b>{e(name)}</b><span>{e(note)}</span></header>{body}</section>',
                unsafe_allow_html=True)


# =========================================================================== access, snapshot, orchestrator
def gate() -> bool:
    """Access gate. The password (JOB_PILOT_APP_PASSWORD) is OPTIONAL for local use but REQUIRED in hosted mode
    (a cloud store is configured): there the app fails CLOSED rather than exposing personal dossiers (profile, CV,
    applications) to anyone who reaches the URL. An operator who already enforces an upstream authentication
    (platform login / OIDC / reverse proxy) opts out with JOB_PILOT_EXTERNAL_AUTH=1."""
    pw = os.environ.get("JOB_PILOT_APP_PASSWORD")
    if store() is not None and not pw and not os.environ.get("JOB_PILOT_EXTERNAL_AUTH"):
        st.title("Job Pilot")
        st.error("Accès fermé. En mode hébergé, définis le secret `JOB_PILOT_APP_PASSWORD` pour protéger tes "
                 "données personnelles — ou `JOB_PILOT_EXTERNAL_AUTH=1` si une authentification est déjà imposée "
                 "en amont par l'hébergeur.")
        st.stop()
    if not pw or st.session_state.get("auth"):
        return True
    if _valid_auth_cookie(pw) or _valid_auth_cookie(pw, _browser_auth_cookie()):
        st.session_state.auth = True
        return True
    st.title("Job Pilot")
    if st.session_state.get("tries", 0) >= 10:          # slow brute force down without locking a legitimate user out
        st.error("Trop de tentatives. Recharge la page pour réessayer.")
        st.stop()
    entered = st.text_input("Mot de passe", type="password")
    if entered:
        if hmac.compare_digest(entered.encode(), pw.encode()):
            st.session_state.auth = True
            st.session_state.tries = 0
            st.session_state.pop("logged_out", None)
            _remember_auth(pw)
            return True
        st.session_state.tries = st.session_state.get("tries", 0) + 1
        st.error("Mot de passe incorrect.")
    st.stop()
    return False


@st.cache_resource
def _store(code: int):
    return cloud.store_from_env()


def store():
    """STALE_STORE (real case 2026-12-23: after an update, a newer snapshot saved meanwhile broke the page: the store kept
    from the old code raised the OLD SnapshotConflict, that the new code does not recognise): one store per loaded code."""
    return _store(id(cloud.SnapshotConflict))


@st.cache_resource
def _orch(version: int, code: int) -> Orchestrator:
    """STALE_ORCHESTRATOR (real case 2026-11-25: after an update, the cached orchestrator was built from the OLD code:
    "AttributeError: approve_all_skills"). The cache key includes the identity of the Orchestrator class: when an
    update reloads the code, a new orchestrator is built."""
    o = Orchestrator(backup=store() is None)
    o.startup()
    return o


def orch() -> Orchestrator:
    s = store()
    if s and not st.session_state.get("pulled"):
        cloud.pull(s, INSTANCE_DIR)
        st.session_state.pulled = True
    return _orch(cloud.local_version(INSTANCE_DIR) if s else 0, id(Orchestrator))


def busy_by() -> str | None:
    s = store()
    return s.lease_holder() if s else None


def save_online() -> bool:
    """After a change: save the snapshot; if GitHub Actions saved in between, reload (the change must be redone).
    False = the change was dropped, and the message says so."""
    s = store()
    if not s:
        return True
    # SAVE_RESPECTS_LEASE (real case 2026-12-18: a click saved during the GitHub collection, the collection could no
    # longer save and its 7 minutes of offers were lost): while a task of GitHub Actions holds the lease, nothing is
    # saved from the page; the change is dropped (said so) and the data are reloaded at the next click.
    holder = s.lease_holder()
    if holder and not holder.startswith("streamlit"):
        st.session_state.pulled = False
        st.session_state.flash = ("warning", f"Lecture seule : une tâche automatique travaille ({holder}). Ton dernier "
                                             "changement n'a pas été enregistré ; refais-le dans quelques minutes.")
        return False
    try:
        cloud.push(s, INSTANCE_DIR)
    except cloud.SnapshotConflict:
        cloud.pull(s, INSTANCE_DIR)
        st.session_state.flash = ("warning", "Les données ont été mises à jour entre-temps par une tâche automatique : "
                                             "elles sont rechargées, refais ton action.")
        return False
    return True


def act(agent_id: str, action: str, ok: str | None = None, **params):
    """USER_ACTIONS through the orchestrator, then saved online. Returns the result or None (message shown)."""
    holder = busy_by()
    if holder:
        st.warning(f"Lecture seule : une tâche automatique travaille ({holder}). Réessaie dans quelques minutes.")
        return None
    try:
        res = orch().act(agent_id, action, **params)
    except (ValueError, RuntimeError) as exc:
        st.error(tr(str(exc)))
        return None
    except NotFound:
        st.error("Introuvable.")
        return None
    if not save_online():
        st.rerun()                  # DROPPED_IS_SAID (2026-12-23): « enregistré » used to replace the message of the drop
        return None
    if ok:
        st.session_state.flash = ("success", ok)
    # ACT_SUCCESS_IS_TRUTHY (real case 2026-12-08: 10 offers pasted, none judged again): the orchestrator removes the
    # event fields from the result, so a successful action often returned {} and the follow-up (re-ranking after a
    # pasted text, publication request after a project date, draft removal after the profile) never ran
    return res or {"done": True}


REREAD_OWNER = "streamlit:relecture"


@st.cache_resource
def _rereads() -> dict:
    """REREAD_IN_BACKGROUND: the re-readings of this server ({offer_id: state}), shared by every page, with a lock."""
    return {"lock": threading.Lock(), "jobs": {}}


def reread_offer(oid: str) -> bool:
    """REREAD_IN_BACKGROUND (real case 2026-12-08: a pasted text, then « Tâche automatique en cours (streamlit) » and
    nothing: the re-ranking ran inside the page, any reload of the page cut it, and it read up to 40 offers). The offer
    is judged again in a thread of the server, this offer first and at most scoring.fit.chains.paste readings, then
    saved online. Reloading, changing page or closing the tab no longer stops it. False when a task holds the data."""
    s = store()
    if s and not s.lease(REREAD_OWNER, 900):
        return False
    reg = _rereads()
    started = time.time()
    with reg["lock"]:
        reg["jobs"][oid] = {"state": "running", "started": started}

    def work():
        job = {"state": "failed", "started": started}
        try:
            o = Orchestrator(backup=s is None)
            o.startup()
            rep = o.run("rescore", params={"agent004": {"fit_chain": "paste", "first_offers": [oid]}},
                        title=f"relecture {oid} (texte collé)")
            if s:
                cloud.push(s, INSTANCE_DIR)
            with db_connect(o.db_path) as c:
                row = c.execute("SELECT score, json_extract(components, '$.label'), json_extract(components, "
                                "'$.fit_source'), eliminated FROM scores WHERE offer_id=? ORDER BY scored_at DESC "
                                "LIMIT 1", (oid,)).fetchone()
            job.update(state="done" if rep["status"] in ("succeeded", "partial") else "failed",
                       summary=rep.get("summary"), score=row[0] if row else None, label=row[1] if row else None,
                       source=row[2] if row else None, eliminated=bool(row[3]) if row else False)
        except cloud.SnapshotConflict:
            cloud.pull(s, INSTANCE_DIR)
            job["error"] = "les données ont changé entre-temps (tâche automatique) : relance la relecture"
        except Exception as exc:  # noqa: BLE001 - shown on the offer page
            job["error"] = f"{type(exc).__name__} : {exc}"[:200]
        finally:
            if s:
                s.release(REREAD_OWNER)
            job["ended"] = time.time()
            with reg["lock"]:
                reg["jobs"][oid] = job
    threading.Thread(target=work, daemon=True, name=f"reread-{oid}").start()
    return True


@st.fragment(run_every=3)
def _reread_watch(oid: str) -> None:
    """While the offer is being read: the elapsed time, refreshed every 3 s; the whole page reloads when it ends."""
    job = _rereads()["jobs"].get(oid) or {}
    if job.get("state") != "running":
        st.rerun()
    st.info(f"Relecture de l'offre en cours ({int(time.time() - job['started'])} s, environ une minute). "
            "Tu peux changer de page ou fermer l'onglet : elle continue.", icon=":material/hourglass_top:")


def reread_panel(oid: str, off: dict) -> None:
    """REREAD_IN_BACKGROUND: where the reading of a pasted text stands, and « Relire maintenant » when a pasted text
    has not been read yet (a reading cut before this version, or one that failed)."""
    job = _rereads()["jobs"].get(oid)
    if job and job["state"] == "running":
        _reread_watch(oid)
        return
    if job and time.time() - job.get("ended", 0) < 600:
        if job["state"] == "done":
            if job.get("eliminated"):
                st.success("Relecture terminée : avec le texte complet, l'offre est éliminée (voir la décision "
                           "d'expérience).", icon=":material/check:")
            elif job.get("source") == "lecture":
                st.success(f"Relecture terminée : {job['score']:.0f} / 100 · {job.get('label') or ''}.",
                           icon=":material/check:")
            else:
                st.warning("Relecture terminée, mais l'offre n'a pas pu être lue par le modèle : le score reste une "
                           "estimation. Réessaie avec « Relire maintenant ».")
        else:
            st.error("La relecture a échoué" + (f" : {job['error']}" if job.get("error") else "") + ".")
    fit = one("SELECT read_at FROM offer_fits WHERE offer_id=? ORDER BY read_at DESC LIMIT 1", oid)
    pending = (off.get("status") in ("new", "applied") and off.get("text_updated_at") and off.get("description_complete") == 1
               and (not fit or fit["read_at"] < off["text_updated_at"]))
    if pending and not (job and job["state"] == "done" and time.time() - job.get("ended", 0) < 600):
        st.warning("Le texte complet de cette offre n'a pas encore été relu face à ton CV.")
        if st.button("Relire maintenant", icon=":material/refresh:", key=f"reread{oid}"):
            if not reread_offer(oid):
                st.warning("Une tâche automatique travaille : réessaie dans quelques minutes.")
            st.rerun()


def run_chain(chain: str, params: dict | None = None, title: str | None = None):
    """A chain run from the page (lease held meanwhile, then saved online)."""
    s, owner = store(), "streamlit"
    if s and not s.lease(owner, 1800):
        st.warning(f"Une tâche automatique travaille déjà ({s.lease_holder()}).")
        return None
    try:
        with st.spinner("En cours… (quelques minutes pour la recherche du jour)"):
            report = orch().run(chain, params=params, title=title or f"{chain} (Streamlit)")
        if save_online():
            st.session_state.flash = ("success" if report["status"] == "succeeded" else "warning", tr(report["summary"]))
        return report
    finally:
        if s:
            s.release(owner)


def _github(path: str, body: dict | None = None) -> tuple[int, dict]:
    """One call to the GitHub API with the dispatch token (settings.online_runs.token_env), never logged."""
    cfg = orch().config.get("online_runs") or {}
    token = os.environ.get(cfg.get("token_env") or "JOB_PILOT_GITHUB_TOKEN")
    if not token or not cfg.get("github_repo"):
        return 0, {}
    req = urllib.request.Request(
        f"https://api.github.com/repos/{cfg['github_repo']}/actions/workflows/{cfg.get('workflow', 'job_pilot.yml')}"
        + path, data=json.dumps(body).encode() if body is not None else None, method="POST" if body is not None else "GET",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "job-pilot"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        return exc.code, {}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return -1, {}


def online_dispatch_ready() -> bool:
    cfg = orch().config.get("online_runs") or {}
    return bool(store() and os.environ.get(cfg.get("token_env") or "JOB_PILOT_GITHUB_TOKEN") and cfg.get("github_repo"))


def dispatch_online(chain: str) -> bool:
    """ONLINE_DISPATCH: ask GitHub Actions to run this chain now (the same run as the morning one, every source,
    LinkedIn included). The page is not blocked; the result is saved online and read with « Recharger les données »."""
    ref = (orch().config.get("online_runs") or {}).get("ref", "master")
    status, _ = _github("/dispatches", {"ref": ref, "inputs": {"chain": chain}})
    if status == 204:
        st.cache_data.clear()
        st.session_state.flash = ("success", "Recherche lancée sur GitHub : quelques minutes. Les boutons reviennent quand "
                                             "elle est finie ; clique alors sur « Recharger les données ».")
        st.session_state.pulled = False
        return True
    st.session_state.flash = ("error", f"GitHub a refusé le lancement (code {status}). Vérifie le secret "
                                       "JOB_PILOT_GITHUB_TOKEN (droit Actions : lecture et écriture sur le dépôt).")
    return False


@st.cache_data(ttl=30, show_spinner=False)
def last_online_run() -> dict | None:
    """The latest run launched by hand on GitHub Actions (status, start), refreshed every 30 s at most."""
    status, data = _github("/runs?event=workflow_dispatch&per_page=1")
    runs = data.get("workflow_runs") or [] if status == 200 else []
    if not runs:
        return None
    r = runs[0]
    return {"status": r.get("status"), "conclusion": r.get("conclusion"), "created_at": r.get("created_at") or "",
            "url": r.get("html_url")}


def rows(sql: str, *args) -> list[dict]:
    with db_connect(orch().db_path) as c:
        return [dict(r) for r in c.execute(sql, args)]


def one(sql: str, *args):
    with db_connect(orch().db_path) as c:
        r = c.execute(sql, args).fetchone()
    return dict(r) if r else None


def flash() -> None:
    if st.session_state.get("flash"):
        kind, msg = st.session_state.pop("flash")
        getattr(st, kind)(msg)


def go(page: str, **state) -> None:
    st.session_state.update(state, page=page)
    st.rerun()


# =========================================================================== pages
def add_offer_panel() -> None:
    """ONE_LINK: an offer from a link or a PDF: read step by step, shown to you, then added and judged at once."""
    draft = st.session_state.get("offer_draft")
    with st.expander("Ajouter une offre (lien ou PDF)", icon=":material/add_link:", expanded=bool(draft)):
        with st.form("offer_link", border=False):
            url = st.text_input("Lien de l'offre", placeholder="LinkedIn, site de l'entreprise, site d'emploi…")
            up = st.file_uploader("Ou le PDF de l'offre", type=["pdf"])
            read = st.form_submit_button("Lire l'offre", icon=":material/travel_explore:", disabled=bool(busy_by()))
        if read:
            with st.spinner("Lecture en cours : la page d'abord, puis les autres méthodes si besoin (jusqu'à 3 minutes)…"):
                res = act("agent002", "read_offer", url=url, pdf=up.getvalue() if up else None)
            if res:
                st.session_state.offer_draft = draft = res["draft"]
                st.session_state.offer_draft_id = st.session_state.get("offer_draft_id", 0) + 1
        if not draft:
            return
        steps = " · ".join(f"{s['method']} : {s['result']}" for s in draft["steps"])
        if draft["ok"]:
            st.success(f"Offre lue ({draft['method']}). Vérifie, puis ajoute-la.")
        else:
            st.warning("Aucune méthode n'a pu lire cette offre. Copie son texte depuis le site et colle-le ci-dessous.")
        st.caption(md(steps))
        n = st.session_state.get("offer_draft_id", 0)
        with st.form(f"offer_draft{n}"):
            a, b = st.columns(2)
            values = {"title": a.text_input("Titre", draft["title"]), "company": b.text_input("Entreprise", draft["company"]),
                      "location": a.text_input("Ville", draft["location"]), "contract": b.text_input("Contrat", draft["contract"]),
                      "salary_text": a.text_input("Salaire", draft["salary_text"]),
                      "text": st.text_area("Texte de l'offre", draft["text"], height=260)}
            c1, c2 = st.columns(2)
            save = c1.form_submit_button("Ajouter et évaluer", type="primary", disabled=bool(busy_by()), width="stretch")
            drop = c2.form_submit_button("Abandonner", width="stretch")
        if drop:
            st.session_state.pop("offer_draft", None)
            st.rerun()
        if save:
            res = act("agent002", "add_read_offer", url=draft["url"], **values)
            if res:
                st.session_state.pop("offer_draft", None)
                st.session_state.flash = ("success", "Offre ajoutée : elle est lue face à ton CV, environ une minute."
                                          if res["kind"] == "new" else "Cette offre était déjà connue : son texte est à jour "
                                          "et elle est relue face à ton CV.")
                reread_offer(res["offer_id"])
                go("Offre", offer=res["offer_id"])


def page_home() -> None:
    """Web overhaul 2026-12-07: the figures of the day compared (common_board, same as the local site), the next
    actions, the applications by step, then the offers; nothing is sent from here."""
    o = orch()
    digest = build_digest(o.db_path, o.config["digest"], o.config["scoring"]["weights_version"])
    hero("Aujourd'hui", "Ta recherche d'emploi, triée et préparée chaque jour. Rien n'est envoyé sans toi.")
    follow = o.config["followup"]["after_days"]
    with db_connect(o.db_path) as c:
        head = {h["key"]: h for h in common_board.headline(c, digest, follow, top_n=o.config["digest"]["top_n"])}
        board = common_board.board(c, follow)
    last = one("SELECT status, created_at FROM sup_runs ORDER BY created_at DESC LIMIT 1")
    h = head
    config_block("search.today", f"dernier run · {tr(last['status'])} · {last['created_at'][:16].replace('T', ' ')}"
                 if last else "pas encore de recherche", [
        (h["new_offers"]["state"], "Nouvelles offres (24 h)", h["new_offers"]["value"],
         f"la veille {h['new_offers']['before']}"),
        (h["best"]["state"], "Offres retenues", f"{h['best']['value']} / {h['best']['cap']}",
         (f"meilleur score {h['best']['best_score']} / 100 · " if h["best"]["best_score"] is not None else "")
         + f"{h['best']['review']} à revoir"),
        (h["ready"]["state"], "Prêtes à envoyer", h["ready"]["value"],
         f"la plus ancienne attend depuis {h['ready']['oldest_days']} jour(s)" if h["ready"]["value"] else "rien en attente"),
        (h["follow_up"]["state"], "À relancer", h["follow_up"]["value"],
         f"sans réponse après {h['follow_up']['after_days']} jour(s) · {h['follow_up']['waiting']} en attente de réponse"),
        (h["answers"]["state"], "Réponses", f"{h['answers']['rate']} %" if h["answers"]["rate"] is not None else "aucune",
         f"{h['answers']['value']} / {h['answers']['sent']} envoyée(s) · {h['answers']['interviews']} entretien(s) ou test(s)"
         + (f" · analyse de la semaine {h['answers']['weekly_rate']} %" if h["answers"]["weekly_rate"] is not None else "")),
        (h["alerts"]["state"], "Alertes", h["alerts"]["value"], f"{h['alerts']['urgent']} immédiate(s)"),
    ])
    b1, b2, b3, b4 = st.columns(4)
    if online_dispatch_ready():
        if b1.button("Chercher les offres maintenant", icon=":material/travel_explore:", disabled=bool(busy_by()),
                     type="primary", width="stretch", help="Lance sur GitHub la même recherche que celle du matin."):
            dispatch_online("daily")
            st.rerun()
        run = last_online_run()
        if run and run["status"] != "completed":
            st.caption(f"Recherche en ligne en cours (lancée à {run['created_at'][11:16]} UTC) · [voir]({run['url']})")
        elif run and run["conclusion"] not in (None, "success"):
            st.caption(f"La dernière recherche lancée à la main a échoué · [voir]({run['url']})")
    elif b1.button("Lancer la recherche du jour", icon=":material/play_arrow:", disabled=bool(busy_by()), type="primary",
                   width="stretch"):
        run_chain("daily")
        st.rerun()
    if b2.button("Re-classer", icon=":material/refresh:", disabled=bool(busy_by()), width="stretch"):
        run_chain("rescore")
        st.rerun()
    if b3.button("Lire la boîte mail", icon=":material/mail:", disabled=bool(busy_by()), width="stretch"):
        run_chain("inbox")
        st.rerun()
    add_offer_panel()
    target = h["ready"]["target"] or h["follow_up"]["target"] or h["best"]["target"]
    if target and b4.button("Ouvrir la suivante", icon=":material/arrow_forward:", width="stretch",
                            help=target["title"]):
        go("Offre", offer=target["offer_id"])

    st.subheader(f"Candidatures ({board['total']})")
    if board["total"]:
        names = {"ready": "Prête", "sent": "Envoyée", "answer": "Réponse reçue", "interview": "Test ou entretien",
                 "offer": "Offre", "closed": "Close"}
        cols = st.columns(len(board["columns"]))
        for col, data in zip(cols, board["columns"]):
            col.markdown(f"**{names[data['key']]}** · {len(data['cards'])}")
            for card in data["cards"]:
                with col.container(border=True):
                    st.markdown(f"**{md(card['title'])}**  \n:grey[{md(card['company'])} · {tr(card['status'])} · "
                                f"{card['age_days']} j]" + ("  \n:orange[À relancer]" if card["follow_up"] else ""))
                    if st.button("Ouvrir", key=f"bd{card['application_id']}", width="stretch"):
                        go("Offre", offer=card["offer_id"])
    else:
        st.caption("Pas encore de candidature.")

    alerts = rows("SELECT * FROM alerts WHERE seen_at IS NULL ORDER BY alert_id DESC LIMIT 30")
    with st.expander(f"Alertes ({h['alerts']['value']})", icon=":material/notifications:",
                     expanded=bool(alerts) and len(alerts) <= 6):
        for a in alerts:
            with st.container(border=True):
                col1, col2 = st.columns([9, 1])
                with col1:
                    st.badge(tr(a["category"]), color="blue" if a["kind"] == "immediate" else "gray")
                    st.markdown(f"{md(a['message'])}  \n:grey[{a['created_at'][:16].replace('T', ' ')}]")
                if col2.button("Vu", icon=":material/check:", key=f"al{a['alert_id']}"):
                    act("agent000", "mark_alerts_seen", alert_id=a["alert_id"])
                    st.rerun()
    for title, items, review in (("Meilleures offres du jour", digest["top"], False), ("À revoir", digest["review"], True)):
        with st.expander(f"{title} ({len(items)})", expanded=not review):
            for r in items:
                with st.container(border=True):
                    col0, col1, col2 = st.columns([1, 8, 1.2], vertical_alignment="center")
                    col0.markdown(f"### {r['score']:.0f}")
                    with col1:
                        st.markdown(f"**{md(r['title'])}**  \n{md(r['company'])} · {md(r.get('location') or '?')}"
                                    f"{' · ' + md(r['contract']) if r.get('contract') else ''}  \n:grey[{md(' · '.join(r['why']))}]")
                        if review:
                            st.badge(md(r["reason"])[:120], color="orange")
                    if col2.button("Ouvrir", key=f"{title[:3]}{r['offer_id']}", width="stretch"):
                        go("Offre", offer=r["offer_id"])


def your_name() -> str:
    """The full name of the profile, for the downloaded file names (PACKAGE_FILE_NAME); empty when unreadable."""
    try:
        return str((load_profile(Path(orch().instance["profile_path"])).get("identity") or {}).get("full_name") or "")
    except (ValueError, KeyError):
        return ""


def offer_projects(offer_id: str) -> list:
    """OFFER_TO_PROJECT: the projects made for this offer, then those that improve it (their best offers are kept
    in coverage.top), so that you open them from the offer instead of looking for them in the list."""
    found = []
    for b in rows("SELECT brief_id, title, offer_id, brief FROM project_briefs WHERE status!='superseded' ORDER BY created_at DESC LIMIT 100"):
        top = (json.loads(b["brief"] or "{}").get("coverage") or {}).get("top") or []
        gain = next((x.get("score_gain") for x in top if x.get("offer_id") == offer_id), None)
        if b["offer_id"] == offer_id or gain is not None:
            found.append({"brief_id": b["brief_id"], "title": b["title"], "gain": gain, "own": b["offer_id"] == offer_id})
    return sorted(found, key=lambda b: (not b["own"], -(b["gain"] or 0)))


def page_offer() -> None:
    o = orch()
    filter_labels = {"À traiter": "new", "À revérifier": "stale", "Écartées": "dismissed",
                     "Expirées": "expired", "Candidatures envoyées": "applied", "Toutes": None}
    offer_filter = st.selectbox("Offres à afficher", list(filter_labels), key="offer_status_filter")
    status = filter_labels[offer_filter]
    where, params = ("WHERE o.status=?", (status,)) if status else ("", ())
    partial_cap = float(o.config["scoring"]["fit"].get("partial_description_cap", 0.54)) * 100
    latest_score = "(SELECT s.score FROM scores s WHERE s.offer_id=o.offer_id ORDER BY s.scored_at DESC LIMIT 1)"
    # LATEST_SCORE (real case 2026-12-08: « 92 dans la barre en haut, 35 Peu compatible dans l'offre »: MAX() took the
    # old optimistic score of an earlier profile version): the list shows the score the page shows, the latest one
    choices = rows(f"SELECT o.offer_id, o.title, o.company, o.description_complete, "
                   f"CASE WHEN o.description_complete=0 THEN MIN(COALESCE({latest_score},0), ?) "
                   f"ELSE COALESCE({latest_score},0) END score FROM offers o "
                   f"{where} ORDER BY score DESC LIMIT 300", partial_cap, *params)
    ids = [c["offer_id"] for c in choices]
    label = {c["offer_id"]: f"{c['score']:.0f}{' · texte incomplet' if c.get('description_complete') == 0 else ''} · {c['title']} · {c['company']}"
             for c in choices}
    cur = st.session_state.get("offer")
    oid = st.selectbox("Offre", ids, index=ids.index(cur) if cur in ids else 0, format_func=label.get) if ids else None
    if not oid:
        st.info("Aucune offre dans cette liste. Choisis « Toutes » ou lance une nouvelle recherche.")
        return
    st.session_state.offer = oid
    off = one("SELECT * FROM offers WHERE offer_id=?", oid)
    dec = one("SELECT * FROM experience_decisions WHERE offer_id=? ORDER BY decided_at DESC LIMIT 1", oid)
    sc = one("SELECT * FROM scores WHERE offer_id=? ORDER BY scored_at DESC LIMIT 1", oid)
    hero(off["title"], " · ".join(x for x in (off["company"], off.get("location"), off.get("contract"),
                                               off.get("salary_text"), tr(off["source_id"])) if x))
    if (off.get("url") or "").startswith(("http://", "https://")):
        st.link_button("Voir l'annonce", off["url"], icon=":material/open_in_new:")
    for b in offer_projects(oid):
        if st.button(f"Projet : {md(b['title'])}" + (f" (+{b['gain']:.0f} points)" if b["gain"] else ""),
                     key=f"project_{b['brief_id']}", icon=":material/build:"):
            go("Projets", brief=b["brief_id"])
    if dec:
        d = dec.get("user_override") or dec["decision"]
        st.badge(f"Expérience : {tr(d)}" + (" (ta décision)" if dec.get("user_override") else ""),
                 color=STATE_COLOR.get(d, "gray"))
        st.markdown(md(dec["reason"]) + (f"  \n> {md(dec['source_sentence'])}" if dec.get("source_sentence") else ""))
        k1, k2, k3, k4 = st.columns(4)
        if k1.button("Garder"):
            act("agent003", "set_user_decision", offer_id=oid, choice="keep", ok="Décision enregistrée.")
            st.rerun()
        if k2.button("Rejeter et écarter"):
            rejected = act("agent003", "set_user_decision", offer_id=oid, choice="reject", ok="Offre rejetée et écartée.")
            if rejected and off.get("status") in ("new", "stale"):
                act("agent002", "set_offer_status", offer_id=oid, status="dismissed")
            st.rerun()
        if k3.button("Écarter l'offre"):
            act("agent002", "set_offer_status", offer_id=oid, status="dismissed", ok="Offre écartée.")
            st.rerun()
        if k4.button("Offre expirée", help="L'offre n'est plus en ligne : elle sort des listes"):
            act("agent002", "set_offer_status", offer_id=oid, status="expired", ok="Offre marquée expirée.")
            st.rerun()
    if off["status"] == "dismissed":
        st.warning("Cette offre est écartée : elle reste dans l'historique, mais sort de la liste « À traiter ».")
    elif off["status"] in ("stale", "expired"):
        st.warning("Cette offre est " + tr(off["status"]) + " : elle n'apparaît pas dans la liste « À traiter ».")
    reread_panel(oid, off)
    if sc:
        comp = json.loads(sc["components"])
        shown_score = float(sc["score"])
        if off.get("description_complete") == 0:
            cap = float(o.config["scoring"]["fit"].get("partial_description_cap", 0.54))
            comp["values"]["fit"] = min(float(comp["values"].get("fit", 0.0)), cap)
            comp["notes"]["fit"] = f"texte incomplet, score provisoire plafonné à {cap * 100:.0f}/100"
            shown_score = round(100 * sum(comp["weights"][k] * comp["values"][k] for k in comp["weights"]), 1)
            comp["label"] = "À vérifier · texte incomplet"
            st.caption(f"Texte incomplet : score provisoire plafonné à {cap * 100:.0f}/100. Ajoute l'annonce complète pour obtenir "
                       "un score fiable ; il sera recalculé après relecture.")
        elif comp.get("fit_source") == "estimation":
            if len(off.get("description") or "") < 600:
                st.caption("Estimation sur l'intitulé seulement : seul un court extrait de l'offre est connu (alerte "
                           "mail). Colle son texte complet plus bas pour qu'elle soit lue face à ton CV.")
            else:
                st.caption("Estimation : l'offre n'a pas encore été lue en entier face à ton CV.")
        st.subheader(f"Correspondance CV : {shown_score:.0f} / 100" + (f" · {comp['label']}" if comp.get("label") else ""))
        st.caption("Ce score estime l'adéquation de ton CV à cette annonce ; ce n'est pas le score ni la probabilité de sélection de l'ATS de l'employeur.")
        if comp.get("requirements"):
            st.dataframe([{"exigence": r["label"], "mots de l'offre": r["quote"], "demandée": tr(r["importance"]),
                           "ton CV": tr(r["match"]), "pourquoi": r.get("why", "")} for r in comp["requirements"]],
                         hide_index=True, width="stretch")
        st.dataframe([{"composante": tr(k), "valeur": round(comp["values"][k], 2), "poids": w, "note": tr(comp["notes"].get(k, ""))}
                      for k, w in comp["weights"].items()], hide_index=True, width="stretch")
        st.markdown("**Satisfait :** " + (", ".join(f"{m['skill']} ({tr(m['level'])})" for m in json.loads(sc["matched"])) or "aucune")
                    + "  \n**Manques :** " + (", ".join(json.loads(sc["missing"])) or "aucun"))
    hellowork_panel(oid, sc)
    for b in rows("SELECT brief_id, skill, title, json_extract(brief, '$.alternatives') alts FROM project_briefs WHERE offer_id=?", oid):
        g = project_gain_for(oid, b["skill"])
        st.info(f"**Projet proposé** : {md(b['title'])} ({', '.join(skill_label(x.strip(), json.loads(b['alts'] or '{}')) for x in b['skill'].split(','))})"
                + (f"  \nCouverture du CV optimal : {g['coverage_now']} % puis {g['coverage_with']} % ({g['coverage_gain']:+d} points) · "
                   f"score {g['score_now']:.0f} puis {g['score_with']:.0f}" if g else ""))
    st.subheader("Candidature")
    apps = rows("SELECT * FROM applications WHERE offer_id=? ORDER BY created_at DESC", oid)
    for a in apps:
        folder = o.runs_dir / a["package_ref"]
        cols = st.columns(4)
        cols[0].badge(tr(a["status"]), color=STATE_COLOR.get(a["status"], "gray"))
        cols[0].caption(a["created_at"][:16].replace("T", " "))
        for i, f in enumerate(("cv.pdf", "letter.pdf")):
            if (folder / f).is_file():
                cols[i + 1].download_button(f"{f}", (folder / f).read_bytes(), key=f"{a['application_id']}{f}",
                                            file_name=download_name(f, your_name(), off["company"], off["title"]))
        if a["status"] == "ready" and cols[3].button("Marquer envoyée", icon=":material/check:", key=f"sent{a['application_id']}"):
            done = act("agent006", "mark_sent", application_id=a["application_id"])
            if done:
                act("agent002", "set_offer_status", offer_id=done["offer_id"], status="applied", ok="Candidature marquée envoyée.")
            st.rerun()
        cv_review_panel(a, folder, sc)
        if (folder / "package.md").is_file():
            with st.expander("Dossier de candidature (contrôle qualité inclus)"):
                st.markdown(file_md((folder / "package.md").read_text(encoding="utf-8")))
    letter = st.checkbox("Avec lettre de motivation")
    found = cl.offer_language(off)
    lang = st.radio("Langue du CV et de la lettre", list(cl.LANGS), index=cl.LANGS.index(found), horizontal=True, key=f"lang{oid}",
                    format_func=lambda x: cl.NAMES[x] + (" (langue de l'offre)" if x == found else ""))
    if lang == "en" and not cl.own_profile(o.instance, "en"):
        st.warning("Ton profil anglais n'est pas encore validé : le CV sera en français. Crée-le dans « Premiers pas ».")
    elif lang == "en" and cl.pair_state(o.instance)["en_behind"]:
        st.warning("Ton profil français a changé depuis la version anglaise : mets-la à jour dans « Premiers pas ».")
    if st.button("Préparer la candidature (CV adapté)", icon=":material/edit:", disabled=bool(busy_by())):
        try:
            cloud.ensure_tectonic()
        except Exception as exc:  # noqa: BLE001
            st.error(f"Tectonic indisponible : {exc}")
            return
        run_chain("application", params=application_params(oid, letter, lang if lang != found else None), title=f"candidature {oid} (Streamlit)")
        st.rerun()
    if off.get("description_complete") == 0:
        with st.form("full_text"):
            st.markdown("**Seul un extrait est connu.** Copie toute l'offre depuis son site et colle-la ici.")
            text = st.text_area("Texte complet", height=220)
            if st.form_submit_button("Coller le texte complet"):
                if act("agent002", "set_full_text", offer_id=oid, text=text):
                    act("agent000", "mark_alerts_seen", category="full_text", ref=oid)
                    if reread_offer(oid):            # REREAD_IN_BACKGROUND
                        st.session_state.flash = ("success", "Texte enregistré : relecture de l'offre lancée.")
                    else:
                        st.session_state.flash = ("warning", "Texte enregistré. Une tâche automatique travaille : "
                                                             "clique sur « Relire maintenant » dans quelques minutes.")
                st.rerun()
    with st.expander("Description de l'annonce"):
        st.text(off["description"])


def cv_review_panel(a: dict, folder: Path, sc) -> None:
    """CV_REVIEW (proposal of the user 2026-12-08): Job Pilot's own review of the generated CV, filled as soon as the
    CV exists; separate from the HelloWork review you paste."""
    try:
        prof = load_profile(Path(orch().instance["profile_path"]))
    except (ValueError, KeyError, OSError):
        prof = None
    reqs = (json.loads(sc["components"]).get("requirements") if sc else None) or []
    pr = package_review(folder, reqs, prof, cl.own_profile(orch().instance, "en"))
    if not pr:
        return
    with st.expander(f"Contrôle du CV personnalisé (version {a['cv_version']})", expanded=a["status"] == "ready"):
        m, rv = pr["match"], pr["review"]
        k = st.columns(3)
        if m:
            k[0].metric("Compétences demandées dans le CV", f"{m['coverage']} %")
            k[1].metric("De ce que ton profil permet", f"{m['coverage_reachable']} %")
        if rv and rv["shown_share"] is not None:
            k[2].metric("Exigences remplies que le CV montre", f"{rv['shown_share']} %")
        if rv:
            if rv["shown"]:
                st.markdown("**Visibles dans le CV** : " + " · ".join(
                    md(x["label"]) + ("" if x["match"] == "oui" else " (en partie)") for x in rv["shown"]))
            if rv["not_shown"]:
                st.warning("**Ton profil les montre, ce CV ne les met pas en avant** : "
                           + " · ".join(md(x["label"]) for x in rv["not_shown"]))
            if rv["missing"]:
                st.markdown("**Manquent à ton profil** : " + " · ".join(
                    md(x["label"]) + (" (souhaité)" if x["importance"] == "souhaite" else "") for x in rv["missing"]))
        else:
            st.caption("L'offre n'est pas encore lue en entier : seules les compétences sont contrôlées.")
        if m and m.get("omitted"):
            st.markdown("**Compétences de ton profil absentes du CV** : " + md(", ".join(m["omitted"])))
        if m and m.get("lacking"):
            st.caption("Compétences demandées que ton profil n'a pas : " + ", ".join(m["lacking"]))


def hellowork_panel(oid: str, sc) -> None:
    """SK_HELLOWORK_REFERENCE (option 3, 2026-12-08): you paste HelloWork's CV review, the program compares it with our
    reading. job_pilot never opens HelloWork itself (its conditions forbid automated use)."""
    ref = one("SELECT * FROM fit_references WHERE offer_id=?", oid)
    with st.expander("Revue HelloWork" + (f" : {ref['label']}" if ref else " (à coller)")):
        if ref and sc:
            comp = json.loads(sc["components"])
            c = compare_reference({**ref, "missing": json.loads(ref["missing"]), "score": ref["ref_score"]},
                                  sc["score"], comp.get("label"), comp.get("requirements") or [])
            st.markdown(f"**HelloWork : {md(c['hellowork_label'])}** · notre lecture : {sc['score']:.0f} / 100 "
                        f"({md(comp.get('label') or 'estimation')}) · écart {c['offset']:+.0f} points")
            for d in c["divergences"]:
                st.warning(f"HelloWork y voit un manque, notre lecture le voit rempli (« {md(d['ours'])} ») : "
                           f"{md(d['hellowork'])}")
            for u in c["unseen"]:
                st.info(f"Manque relevé par HelloWork, absent de notre lecture : {md(u)}")
            if c["agreed"]:
                st.caption(f"{c['agreed']} manque(s) relevé(s) des deux côtés.")
        with st.form(f"hellowork_{oid}"):
            st.caption("Colle ici toute la revue de CV de HelloWork pour cette offre. Elle sert de référence au "
                       "contrôle des analyses (bilan chaque semaine dans Supervision).")
            text = st.text_area("Revue HelloWork", height=200)
            if st.form_submit_button("Enregistrer la revue"):
                act("agent012", "set_reference", offer_id=oid, text=text,
                    ok="Revue enregistrée : elle sert de référence au contrôle des analyses.")
                st.rerun()


def fit_audit_panel() -> None:
    """The last control of the readings (agent012): daily quality, weekly second reader, stability, bias, HelloWork."""
    st.subheader("Contrôle des analyses")
    day = one("SELECT report, created_at FROM fit_audits ORDER BY created_at DESC LIMIT 1")
    week = one("SELECT report, created_at FROM fit_audits WHERE json_extract(report, '$.weekly')=1 "
               "ORDER BY created_at DESC LIMIT 1")
    if not day:
        st.caption("Pas encore de contrôle : il passe après chaque chaîne quotidienne, et en entier chaque lundi.")
        return
    q = json.loads(day["report"])["quality"]
    k = st.columns(4)
    k[0].metric("Offres lues", q["read"])
    k[1].metric("Pas encore lues", q["not_read"],
                help=f"Sans compter {q.get('title_only', 0)} offre(s) connue(s) par leur seul intitulé (alerte mail) : "
                     "elles seront lues quand leur texte complet sera collé.")
    k[2].metric("Lectures réparées", f"{q['repaired_share']:.0%}")
    k[3].metric("Médiane des lues", "?" if q["median_read"] is None else f"{q['median_read']:.0f}")
    if not week:
        st.caption("Le contrôle complet (second lecteur, stabilité, biais, HelloWork) passe chaque lundi.")
        return
    w = json.loads(week["report"])
    st.caption(f"Contrôle complet du {week['created_at'][:10]}")
    sr = w.get("second_reader") or {}
    if sr.get("offers"):
        st.markdown(f"**Second lecteur ({md(sr.get('model', ''))})** : écart moyen "
                    f"{sr['mean_gap'] if sr['mean_gap'] is not None else '?'} points, {sr['over_limit']} offre(s) "
                    "au-delà de la limite.")
        st.dataframe([{"offre": o["title"], "DeepSeek": o["ours"], "Haiku": o["second"], "écart": o["gap"]}
                      for o in sr["offers"]], hide_index=True, width="stretch")
    elif sr:
        st.markdown(f"**Second lecteur** : {md(sr.get('status', ''))}")
    stab = w.get("stability") or {}
    st.markdown(f"**Stabilité de DeepSeek** : " + (f"écart moyen {stab['mean_gap']} points en relisant "
                f"{len(stab.get('offers', []))} offre(s)" if stab.get("mean_gap") is not None else md(stab.get("status", "?"))))
    b = w.get("bias") or {}
    if b.get("checks"):
        names = {"ecole_etrangere": "école à l'étranger", "stages_etranger": "stages à l'étranger",
                 "emplois": "emplois au lieu de stages"}
        st.markdown("**Biais (profil fictif)** : " + " ; ".join(
            f"{names.get(c['variant'], c['variant'])} {'ok' if c['ok'] else 'à revoir' if c['ok'] is False else '?'}"
            + (f" ({c['delta']:+.1f})" if c.get("delta") is not None else "") for c in b["checks"])
            + (" ; identité jamais envoyée" if b.get("identity_never_sent") else " ; IDENTITÉ ENVOYÉE"))
    cal = w.get("calibration") or {}
    if cal.get("references"):
        st.markdown(f"**HelloWork** : {cal['references']} revue(s), même verdict "
                    f"{(cal['same_verdict_share'] or 0):.0%}, écart moyen {cal['mean_offset']:+.1f} points"
                    + (" : un réglage des seuils t'attend dans les validations." if cal.get("proposal") else "."))
    else:
        st.markdown("**HelloWork** : aucune revue collée pour l'instant (sur la page d'une offre).")
    if w.get("signals"):
        st.markdown("**Exigences qui te manquent le plus souvent**")
        st.dataframe([{"exigence": g["label"], "offres": g["offers"], "non": g["non"], "en partie": g["partiel"]}
                      for g in w["signals"]], hide_index=True, width="stretch")


def project_gain_for(oid: str, skill_csv: str):
    o = orch()
    with db_connect(o.db_path) as c:
        return project_gain(c, oid, [x.strip() for x in skill_csv.split(",")], criteria=o.instance["criteria"],
                            words=o.schemas["words"], scoring=o.config["scoring"])


TP_OWNER = "streamlit:document"


@st.cache_resource
def _tp_jobs() -> dict:
    """TP_IN_BACKGROUND: the documents being written by this server ({brief_id: state})."""
    return {"lock": threading.Lock(), "jobs": {}}


def write_tp_in_background(bid: str, resume: bool) -> bool:
    """« Générer le document »: a few minutes of writing, in a thread of the server, then saved online (like
    reread_offer: reloading or closing the tab does not stop it). False when a task holds the data."""
    s, reg = store(), _tp_jobs()
    with reg["lock"]:
        if any(j["state"] == "running" for j in reg["jobs"].values()):
            return False
        if s and not s.lease(TP_OWNER, 1800):
            return False
        job = reg["jobs"][bid] = {"state": "running", "step": 0, "total": 0, "error": "", "started": time.time()}

    def work():
        state, error = "failed", ""
        try:
            o = Orchestrator(backup=s is None)
            o.startup()
            o.act("agent007", "make_tp", brief_id=bid, resume=resume,
                  progress=lambda phase, step, total: job.update(phase=phase, step=step, total=total))
            if s:
                cloud.push_with_file(s, INSTANCE_DIR, common_tp.tp_file(o.runs_dir, bid))
            state = "done"
        except cloud.SnapshotConflict:
            cloud.pull(s, INSTANCE_DIR)
            error = "les données ont changé entre-temps (tâche automatique) : relance la génération"
        except Exception as exc:  # noqa: BLE001 - shown on the project page
            error = str(exc)[:300] if isinstance(exc, ValueError) else f"{type(exc).__name__} : {exc}"[:200]
        finally:
            if s:
                s.release(TP_OWNER)
            job.update(error=error, state=state)
    threading.Thread(target=work, daemon=True, name=f"tp-{bid}").start()
    return True


@st.fragment(run_every=4)
def _tp_watch(bid: str) -> None:
    job = _tp_jobs()["jobs"].get(bid) or {}
    if job.get("state") != "running":
        st.rerun()
    where = common_tp.progress_text(job)
    st.info(f"Rédaction en cours : {where} ({int(time.time() - job['started'])} s). Tu peux changer de page ou fermer "
            "l'onglet : elle continue.", icon=":material/hourglass_top:")


def tp_panel(bid: str, ans: dict) -> None:
    """The hands-on document at the end of a project (common_tp.py): same content as the Flask page."""
    st.divider()
    st.subheader("Le réaliser pas à pas")
    job, tp = _tp_jobs()["jobs"].get(bid) or {}, common_tp.load_tp(orch().runs_dir, bid)
    if job.get("state") == "running":
        _tp_watch(bid)
    elif job.get("state") == "failed":
        st.error("Le document n'a pas pu être généré : " + md(job["error"]))
    missing = sum(1 for s in tp["steps"] if s.get("missing")) if tp else 0
    if not tp:
        st.caption("Le projet sous forme de TP : câblage, étapes, quoi trouver et où, comment vérifier. Le code à trous et la "
                   "solution restent fermés tant que tu ne les ouvres pas.")
    c1, c2, c3 = st.columns(3)
    asked = None
    if job.get("state") != "running":
        if c1.button("Régénérer le document" if tp else "Générer le document", type="secondary" if tp else "primary",
                     icon=":material/build:", help="L'actuel est archivé." if tp else None, key=f"tp{bid}"):
            asked = False
        if missing and c2.button(f"Rédiger les {missing} étape(s) manquante(s)", key=f"tpmiss{bid}"):
            asked = True
    if asked is not None:
        if not write_tp_in_background(bid, asked):
            st.warning("Une autre tâche travaille : réessaie dans quelques minutes.")
        else:
            st.rerun()
    if not tp:
        return
    c3.download_button("Télécharger le PDF", _tp_pdf(json.dumps(tp, ensure_ascii=False)), common_tp_view.pdf_name(tp),
                       "application/pdf", icon=":material/download:", key=f"tppdf{bid}")
    if (ans.get("edited_at") or "") > tp["created_at"]:
        st.warning("Tu as modifié le projet après la rédaction de ce document.")
    st.markdown(f"**{md(tp['goal'])}**")
    for title, items in (("À savoir avant de commencer", tp["warnings"]), ("Prérequis", tp["prerequisites"])):
        if items:
            st.markdown(f"**{title}**\n" + "\n".join(f"- {md(x)}" for x in items))
    w = tp["wiring"]
    st.markdown("#### " + ("Schéma de câblage" if w["kind"] == "board" else "Schéma d'ensemble"))
    st.image(common_tp_view.wiring_svg(w), width="stretch")
    st.caption(md(common_tp_view.pins_note(tp)))
    if checks := common_tp_view.to_check(tp):
        st.warning(("**À vérifier avant de brancher**\n" if w["kind"] == "board" else "**À vérifier**\n") + "\n".join(f"- {md(x)}" for x in checks))
    if w.get("caution"):
        st.warning(md(w["caution"]))
    st.dataframe([{"De": x["a"], "Broche": x["a_pin"], "Vers": x["b"], "Broche ": x["b_pin"], "Signal": x["signal"],
                   "Note": x.get("note") or ""} for x in w["links"]], hide_index=True, width="stretch")
    st.markdown("#### Documentation\n" + "\n".join(
        f"- [{md(d['title'])}](<{d['url']}>)" + ("" if d["checked"] else " _(recherche)_") + f" : {md(d['find'])}" for d in tp["docs"]))
    if common_tp_view.code_note(tp):
        st.caption(md(common_tp_view.code_note(tp)))
    done = []
    for n, s in enumerate(tp["steps"], 1):
        with st.container(border=True):
            if st.checkbox(f"**Étape {n} : {md(s['title'])}**", value=n in tp["done"], key=f"tpdone{bid}{tp['created_at']}{n}"):
                done.append(n)
            st.caption(" · ".join(x for x in (common_tp.KIND_LABEL.get(s["kind"]), f"environ {s['minutes']} min" if s.get("minutes")
                                              else "", md(s["file"]) if s.get("file") else "") if x))
            st.markdown(md(s["goal"]))
            if s.get("missing"):
                st.info("Cette étape n'est pas encore rédigée. " + md(s["result"]))
                continue
            st.markdown("**À faire**\n" + "\n".join(f"{i}. {md(x)}" for i, x in enumerate(s["do"], 1)))
            st.table([{"Ce que tu dois trouver": md(x["what"]), "Où chercher": md(x["where"])} for x in s["find"]])
            with st.expander("Je suis bloqué : voir le code à trous"):
                st.code(s["skeleton"], language=s["language"])
                st.markdown("\n".join(f"- {md(x)}" for x in s["hints"]))
            with st.expander("Voir la solution"):
                st.code(s["solution"], language=s["language"])
                st.markdown(md(s["explanation"]))
            st.markdown(f"**Tu vérifies :** {md(s['check']['action'])}  \n**Résultat attendu :** {md(s['check']['expected'])}")
            if s.get("sources"):
                st.caption("Écrit à partir de : " + ", ".join(f"[{md(x['title'] or x['url'])}](<{x['url']}>)" for x in s["sources"]))
            if s["faults"]:
                with st.expander("Ça ne marche pas"):
                    st.markdown("\n".join(f"- **{md(x['symptom'])}** : {md(x['cause'])}" for x in s["faults"]))
    # one save for all the boxes: each save sends the whole snapshot online
    if done != tp["done"] and st.button("Enregistrer mon avancement", type="primary", icon=":material/save:", key=f"tpsave{bid}"):
        if act("agent007", "set_tp_progress", "Avancement enregistré.", brief_id=bid, done=done):
            st.rerun()


@st.cache_data(max_entries=4, show_spinner=False)
def _tp_pdf(tp_json: str) -> bytes:
    return common_tp_view.tp_pdf(json.loads(tp_json))


def page_projects() -> None:
    o = orch()
    hero("Projets", "Pour combler un manque, renforcer une compétence ou en élargir une, avec le gain pour tes offres.")
    briefs = rows("SELECT b.*, json_extract(b.brief, '$.kind') kind, json_extract(b.brief, '$.coverage.offers') covers "
                  "FROM project_briefs b WHERE status!='superseded' ORDER BY created_at DESC LIMIT 100")
    if not briefs:
        st.info("Aucune idée de projet pour l'instant.")
        return
    kinds = {"reinforce": "renforcement", "broaden": "élargissement"}
    label = {b["brief_id"]: f"{b['title']} · {kinds.get(b['kind'], 'combler un manque')}"
                            + (f" · améliore {b['covers']} offre(s)" if b["covers"] else "") for b in briefs}
    ids = list(label)
    cur = st.session_state.get("brief")
    bid = st.selectbox("Projet", ids, index=ids.index(cur) if cur in ids else 0, format_func=label.get)
    st.session_state.brief = bid
    b = next(x for x in briefs if x["brief_id"] == bid)
    ans = json.loads(b["brief"])
    tab1, tab2, tab3 = st.tabs(["Le projet", "Modifier", "Projet réalisé"])
    with tab1:
        if b.get("offer_id"):
            off = one("SELECT title, company, url FROM offers WHERE offer_id=?", b["offer_id"])
            if off:
                c1, c2 = st.columns([6, 1])
                if c1.button(f"Offre visée : {md(off['title'])} · {md(off['company'])}"):
                    go("Offre", offer=b["offer_id"])
                if (off.get("url") or "").startswith(("http://", "https://")):
                    c2.link_button("Annonce", off["url"], icon=":material/open_in_new:")
        path = runs_path(b["path"], o.runs_dir)
        text = path.read_text(encoding="utf-8") if path and path.is_file() else ""
        hw_section = re.compile(r"## Matériel\n.*?(?=\n## )", re.S)
        body = re.sub(r"\A# .*\n", "", hw_section.sub("", text))       # the title is already in the selector
        st.subheader(ans.get("title", ""))
        st.markdown(file_md(body).replace("$", "\\$") if text else "_(fichier du brief absent)_")
        hw = [hw_item(h) for h in ans.get("hardware") or []]
        if hw:
            st.subheader("Matériel (survole « ? » pour le détail)")
            for h in hw:
                detail = "  \n".join(x for x in (f"**Rôle** : {h['role']}" if h["role"] else "",
                                                  f"**À vérifier** : {h['specs']}" if h["specs"] else "",
                                                  f"**Exemple** : {h['example']}" if h["example"] else "",
                                                  f"**Alternative** : {h['alternative']}" if h["alternative"] else "") if x)
                st.markdown(f"- **{md(h['name'])}**" + (" _(facultatif)_" if h["optional"] else ""), help=detail or None)
        tp_panel(bid, ans)
    with tab2:
        with st.form("edit"):
            f = {"title": st.text_input("Titre", ans.get("title", "")), "objective": st.text_area("Objectif", ans.get("objective", "")),
                 "builds_on": st.text_input("S'appuie sur (séparées par des virgules)", ", ".join(ans.get("builds_on") or [])),
                 "architecture": st.text_area("Architecture", ans.get("architecture", "")),
                 "hardware": st.text_area("Matériel (un par ligne : nom | rôle | à vérifier | exemple | alternative | facultatif)",
                                          "\n".join(" | ".join([d["name"], d["role"], d["specs"], d["example"], d["alternative"],
                                                                "facultatif" if d["optional"] else ""]).rstrip(" |")
                                                    for d in (hw_item(h) for h in ans.get("hardware") or []))),
                 "software": st.text_area("Logiciels (un par ligne)", "\n".join(ans.get("software") or [])),
                 "steps": st.text_area("Étapes (jours | jalon | livrable)", "\n".join(
                     " | ".join(str(s.get(k, "")) for k in ("days", "milestone", "deliverable")) for s in ans.get("steps") or [])),
                 "success_criteria": st.text_area("Critères de réussite", "\n".join(ans.get("success_criteria") or [])),
                 "pitfalls": st.text_area("Pièges", "\n".join(ans.get("pitfalls") or [])),
                 "interview_pitch": st.text_area("Le présenter en entretien", ans.get("interview_pitch", "")),
                 "portfolio_summary": st.text_area("Résumé public (carte du portfolio)", ans.get("portfolio_summary", "")),
                 "done_on": st.text_input("Réalisé en (date réelle : AAAA, AAAA-MM ou AAAA-MM-JJ)", ans.get("done_on") or "")}
            if st.form_submit_button("Enregistrer"):
                act("agent007", "edit_brief", brief_id=bid, form=f, ok="Projet enregistré.")
                st.rerun()
    with tab3:
        card = ans.get("card") or {}
        cats = o.config["portfolio"].get("categories") or {}
        with st.form("done"):
            form = {"done_on": st.text_input("Réalisé en (date réelle)", ans.get("done_on") or ""),
                    "short_name": st.text_input("Nom court", card.get("short_name", "")),
                    "domain": st.text_input("Domaine", card.get("domain", "")),
                    "context": st.text_input("Contexte (avant l'année)", card.get("context", "Seul")),
                    "title": st.text_input("Titre", card.get("title", ans.get("title", ""))),
                    "summary": st.text_area("Ce que tu as construit", card.get("summary", ans.get("portfolio_summary", ""))),
                    "details_title": st.text_input("Titre du volet dépliable", card.get("details_title", "Architecture")),
                    "details": st.text_area("Texte du volet", card.get("details", ans.get("architecture", ""))),
                    "tags": st.text_input("Mots-clés (virgules)", ", ".join(card.get("tags") or [])),
                    "link_url": st.text_input("Lien (https://…)", card.get("link_url", "")),
                    "link_label": st.text_input("Texte du lien", card.get("link_label", "Code sur GitHub")),
                    "image_alt": st.text_input("Description de l'image", card.get("image_alt", "")),
                    "position": "first"}
            figs = card.get("figures") or []
            figures = [(st.text_input(f"Chiffre {i + 1}", figs[i]["value"] if i < len(figs) else "", key=f"fv{i}"),
                        st.text_input(f"Ce qu'il mesure {i + 1}", figs[i]["label"] if i < len(figs) else "", key=f"fl{i}"))
                       for i in range(3)]
            chosen = st.multiselect("Catégories de ton portfolio", list(cats), default=[c for c in card.get("categories") or []
                                                                                       if c in cats], format_func=cats.get) if cats else []
            img = st.file_uploader("Image (png, jpg, webp, svg ; 2 Mo au plus)", type=["png", "jpg", "jpeg", "webp", "svg"])
            if st.form_submit_button("Enregistrer la fiche"):
                act("agent007", "save_project_sheet", brief_id=bid, form=form, categories=chosen, figures=figures,
                    image=(img.name, img.getvalue()) if img else None, ok="Fiche enregistrée.")
                st.rerun()
        if o.config["portfolio"].get("repo"):
            if st.button("Démo de la carte", disabled=bool(busy_by())):
                run_chain("portfolio", params={"agent008": {"brief_id": bid}}, title=f"démo portfolio {bid} (Streamlit)")
                st.rerun()
            entry = one("SELECT * FROM portfolio_entries WHERE brief_id=?", bid)
            demo = runs_path(entry.get("demo_path"), o.runs_dir) if entry else None
            if demo and demo.is_file():
                st.download_button("Page de démo (index.html)", demo.read_bytes(), file_name="index.html")
                with st.form("publish"):
                    pub = st.text_input("Date de publication (AAAA-MM-JJTHH:MM)")
                    exp = st.text_input("Date de fin (facultative)")
                    if st.form_submit_button("Demander la publication"):
                        if act("agent007", "set_done_on", brief_id=bid, done_on=form["done_on"]):
                            act("agent008", "request_publication", entry_id=entry["entry_id"], publish_at=pub,
                                expire_at=exp or None, done_on=form["done_on"],
                                ok="Publication demandée : valide-la dans Supervision.")
                        st.rerun()


def page_supervision() -> None:
    o = orch()
    hero("Supervision", "Santé des agents, validations, incidents et derniers runs.")
    data = o.store.dashboard(o.agent_ids)
    st.subheader("Santé des agents")
    st.dataframe([{"agent": a["id"], "rôle": tr(a["id"]), "état": tr(a["state"]), "détail": tr(a["detail"] or "")}
                  for a in data["agents"]], hide_index=True, width="stretch")
    apps = o.store.approvals()
    st.subheader(f"Validations en attente ({len(apps)})")
    n_skills = sum(1 for a in apps if a["action"] == "activate_skill")
    if n_skills and st.button(f"Tout approuver ({n_skills} skill(s))", type="primary",
                              help="Seulement les activations de skills ; les publications, relances, rendez-vous et "
                                   "nouveaux poids restent à valider un par un."):
        if busy_by():
            st.warning("Lecture seule : une tâche automatique travaille. Réessaie dans quelques minutes.")
        else:
            done = o.approve_all_skills()
            if save_online():
                st.session_state.flash = ("success", f"{done} skill(s) approuvée(s).")
            st.rerun()
    for a in apps:
        c1, c2, c3 = st.columns([6, 1, 1])
        c1.markdown(f"**{md(tr(a['action']))}** · `{a['target']}`")
        if a["action"] == "change_application_status":
            p = a["parameters"]
            c1.caption(f"{md(p['offer'])} : {md(tr(p['status']))}. Mail « {md(p['subject'])} » de {md(p['from'])}")
        for col, label, ok in ((c2, "Approuver", True), (c3, "Rejeter", False)):
            if col.button(label, key=f"ap{a['approval_id']}{ok}"):
                try:
                    o.decide(a["approval_id"], ok)
                    save_online()
                except (ValueError, RuntimeError) as exc:
                    st.error(str(exc))
                st.rerun()
    st.subheader(f"Incidents ouverts ({len(data['incidents'])})")
    for i in data["incidents"]:
        # INCIDENT_AS_TEXT (real case 2026-11-25: a LaTeX log with a line of '====' turned into a huge Markdown title):
        # one translated, escaped summary line; the raw technical log in a folded code block
        msg = str(i["message"] or "")
        first = next((ln.strip() for ln in msg.splitlines() if ln.strip()), "")
        with st.container(border=True):
            c1, c2 = st.columns([7, 1], vertical_alignment="center")
            with c1:
                st.badge(tr(i["error_category"]), color="red")
                st.markdown(f"**{md(i['agent'])}** · {md(tr(i['agent']))} · {md(tr(first))[:240]}")
                if msg.strip() != first:
                    with st.expander("Détail technique"):
                        st.code(msg[:4000], language=None)
            if c2.button("Résolu", key=f"inc{i['id']}"):
                o.store.close_incident(i["id"], "resolved")
                save_online()
                st.rerun()
    states = {r["status"]: r["n"] for r in rows("SELECT status, count(*) n FROM offers GROUP BY status")}
    st.subheader("Offres plus en ligne")
    e = st.columns(3)
    e[0].metric("À examiner", states.get("new", 0))
    e[1].metric("Retirées", states.get("expired", 0))
    e[2].metric("Probablement expirées", states.get("stale", 0))
    fit_audit_panel()
    st.subheader("Runs récents")
    st.dataframe([{"run": tr(r.get("title") or r["run_id"]), "statut": tr(r["status"]),
                   "résumé": tr(json.loads(r["totals"]).get("summary", "")) if r.get("totals") else ""}
                  for r in (data.get("runs_recent") or [])[:20]], hide_index=True, width="stretch")


def profile_panel(o) -> None:
    """TWO_LANGUAGES (request of the user 2026-12-23): your profile from a CV in French or in English, the other language
    proposed, and the projects of your portfolio (PDF or link). Nothing is used before you validate it."""
    st.subheader("1. Ton profil à partir de ton CV")
    st.caption("CV en français ou en anglais : la langue est reconnue. Ton e-mail et ton téléphone sont masqués avant que le "
               "modèle lise ton CV ; chaque phrase du brouillon est écrite mot pour mot dans ton CV. Rien n'est utilisé avant "
               "ta validation.")
    up = st.file_uploader("Ton CV (PDF)", type=["pdf"])
    if up and st.button("Lire mon CV", disabled=bool(busy_by())):
        with st.spinner("Lecture du CV…"):
            r = act("agent001", "import_cv", pdf=up.getvalue())
        if r:
            st.session_state.profile_notes = {r["lang"]: r["differences"]}
            st.session_state.flash = ("success" if not r["problems"] else "warning",
                                      f"CV en {cl.NAMES[r['lang']]} lu : vérifie le brouillon ci-dessous, puis valide." if not r["problems"]
                                      else "Brouillon prêt, avec des points à corriger : " + "; ".join(r["problems"][:3]))
            st.rerun()
    have = {lg: cl.own_profile(o.instance, lg) for lg in cl.LANGS}
    notes = st.session_state.get("profile_notes") or {}
    if have["en"] and cl.pair_state(o.instance)["en_behind"]:
        st.warning("Ton profil français a changé depuis la version anglaise : mets-la à jour ci-dessous. Les parties venues de "
                   "ton propre CV anglais ne sont pas retouchées : relis-les.")
    for lg in cl.LANGS:
        draft, prof = cl.draft_file(o.instance_dir, lg), cl.profile_file(o.instance, lg)
        other = "en" if lg == "fr" else "fr"
        state = "brouillon à valider" if draft.is_file() else "validé" if have[lg] else "pas encore créé"
        with st.expander(f"Profil en {cl.NAMES[lg]} : {state}", expanded=draft.is_file() or (lg == "fr" and not have["fr"])):
            if have[other] and st.button("Mettre à jour depuis l'autre langue" if have[lg] else f"Proposer la version en {cl.NAMES[lg]}",
                                         key=f"translate_{lg}", icon=":material/translate:", disabled=bool(busy_by())):
                with st.spinner("Traduction en cours, puis contrôle des chiffres…"):
                    r = act("agent001", "translate_profile", to=lg)
                if r:
                    st.session_state.profile_notes = {lg: r["to_check"] + r["differences"]}
                    st.session_state.flash = ("success", f"Version en {cl.NAMES[lg]} proposée ({r['translated']} textes traduits) : "
                                              "relis-la, puis valide.")
                    st.rerun()
            for x in notes.get(lg) or []:
                st.markdown("- " + md(x))
            source = draft if draft.is_file() else prof
            if not source.is_file():
                continue
            text = source.read_text(encoding="utf-8")
            with st.form(f"profile_{lg}"):
                # the key follows the text: a new draft replaces what the field showed before
                y = st.text_area(f"Ton profil en {cl.NAMES[lg]} (YAML) : vérifie chaque ligne, puis valide", text, height=420,
                                 key=f"yaml_{lg}_{hash(text)}")
                if st.form_submit_button("Valider ce profil", icon=":material/check:") and act(
                        "agent001", "save_profile", yaml_text=y, lang=lg, ok="Profil enregistré : il est utilisé dès le prochain run."):
                    st.session_state.pop("profile_notes", None)
                    st.rerun()
    if have["fr"] and have["en"]:
        gaps = cl.differences(have["fr"], have["en"])
        if gaps:
            with st.expander(f"Différences entre tes deux profils ({len(gaps)})", icon=":material/compare_arrows:"):
                st.markdown("\n".join("- " + md(x) for x in gaps))
    portfolio_panel()


def portfolio_panel() -> None:
    """PORTFOLIO_PROJECTS: the projects of your portfolio, chosen by you, added to the draft of your profile."""
    found = st.session_state.get("portfolio_found")
    with st.expander("Compléter avec ton portfolio (facultatif)", icon=":material/folder_open:", expanded=bool(found)):
        st.caption("En PDF ou par un lien. Une page en français complète le profil français, une page en anglais le profil "
                   "anglais. Les projets déjà dans ton profil sont signalés et décochés.")
        links = [u for lg in cl.LANGS if (u := (((cl.own_profile(orch().instance, lg) or {}).get("identity") or {}).get("links") or {}).get("portfolio"))]
        if links:
            st.markdown("**Suivi automatique** : les fiches de projet de " + " et ".join(f"[{md(u.split('//')[-1])}]({u})" for u in links)
                        + " rejoignent tes profils toutes seules, à chaque collecte (chaque heure en ligne). Un projet que tu "
                        "modifies ou retires de ton profil n'est jamais réécrit.")
            if st.button("Mettre à jour maintenant", icon=":material/sync:", disabled=bool(busy_by())):
                with st.spinner("Lecture de ton portfolio…"):
                    r = act("agent001", "sync_portfolio")
                if r:
                    st.session_state.flash = ("warning" if r["problems"] else "success",
                                              " ".join(r["problems"] + r["told"]) or (
                                                  "Un brouillon de profil attend : valide-le d'abord." if r.get("waiting") else None) or "Ton profil est déjà à jour avec ton portfolio.")
                    st.rerun()
        with st.form("portfolio", border=False):
            up = st.file_uploader("Ton portfolio (PDF)", type=["pdf"])
            url = st.text_input("Ou son lien (facultatif)", placeholder="https://…")
            read = st.form_submit_button("Lire mon portfolio", disabled=bool(busy_by()))
        if read:
            with st.spinner("Lecture du portfolio…"):
                res = act("agent001", "import_portfolio", pdf=up.getvalue() if up else None, url=url)
            if res:
                st.session_state.portfolio_found = found = res
        if not found:
            return
        if not found["projects"]:
            st.warning("Aucun projet reconnu dans ce portfolio.")
            return
        st.caption(f"{len(found['projects'])} projet(s) lus ({found['method']}), en {cl.NAMES[found['lang']]}.")
        with st.form("portfolio_projects"):
            kept = []
            for i, p in enumerate(found["projects"]):
                if st.checkbox(f"**{md(p['name'])}**" + (f" (déjà dans ton profil : {md(p['same_as'])})" if p["same_as"] else ""),
                               value=not p["same_as"], key=f"pf_{i}_{hash(p['name'])}"):
                    kept.append(p)
                st.caption(" ".join(md(b["variants"][0]) for b in p["bullets"]))
            add = st.form_submit_button("Ajouter au brouillon de mon profil", type="primary", disabled=bool(busy_by()))
        if add:
            res = act("agent001", "add_projects", projects=kept, lang=found["lang"])
            if res:
                st.session_state.pop("portfolio_found", None)
                st.session_state.flash = ("success", f"{res['added']} projet(s) ajoutés au brouillon en {cl.NAMES[res['lang']]} : "
                                          "relis-le, puis valide-le.")
                st.rerun()


def page_setup() -> None:
    o = orch()
    hero("Premiers pas", "Vérifie l'installation, importe ton CV et règle ta recherche.")
    st.subheader("Vérification")
    st.dataframe([{"élément": tr(c["item"]), "état": tr(c["state"]), "détail": c["detail"], "à faire": tr(c["fix"])}
                  for c in setup_checks(o)], hide_index=True, width="stretch")
    s = store()
    st.caption("En ligne : tes données sont sauvegardées chiffrées (version "
               f"{cloud.local_version(INSTANCE_DIR)})." if s else "Local : dossier d'instance de ta machine.")
    u = storage()
    if u:
        st.caption(f"Base en ligne, {u['days']} derniers jours : {u['used_gb']:.2f} Go téléchargés"
                   + (f" sur {u['limit_gb']:g}" if u["limit_gb"] else "") + f" en {u['downloads']} fois ; "
                   f"sauvegarde de {u['snapshot_mb']:.1f} Mo ; base allumée environ {u['awake_hours']:.0f} h.")
    profile_panel(o)
    st.subheader("2. Ta recherche")
    crit, pf = o.instance.get("criteria") or {}, o.config["portfolio"]
    with st.form("criteria"):
        form = {"roles": st.text_area("Postes visés (un par ligne)", "\n".join(crit.get("roles") or [])),
                "title_families": st.multiselect("Familles de métiers", sorted(WORDS.get("title_families", {})),
                                                 default=[f for f in crit.get("title_families") or [] if f in WORDS.get("title_families", {})]),
                "contracts": st.multiselect("Contrats", ["CDI", "CDD", "INTERIM", "STAGE", "ALTERNANCE", "FREELANCE"],
                                            default=crit.get("contracts") or []),
                "cities": st.text_area("Villes préférées (une par ligne)", "\n".join(z["label"] for z in crit.get("zones") or [])),
                "mobility_france": st.checkbox("Mobile partout en France", bool(crit.get("mobility_france"))),
                "remote_ok": st.checkbox("Télétravail complet accepté", bool(crit.get("remote_ok"))),
                "salary_min_eur": st.text_input("Salaire minimum (€/an, facultatif)", str(crit.get("salary_min_eur") or "")),
                "max_years_required": st.text_input("Années d'expérience demandées au maximum",
                                                    str((crit.get("experience_rule") or {}).get("max_years_required", 2))),
                "excluded_keywords": st.text_area("Mots exclus (un par ligne)", "\n".join(crit.get("excluded_keywords") or [])),
                "target_companies": st.text_area("Entreprises suivies (Nom | greenhouse:tableau, lever:id ou ashby:tableau)", "\n".join(
                    f"{t['name']} | " + (f"greenhouse:{t['greenhouse']}" if t.get("greenhouse") else
                                           f"lever:{t['lever']}" if t.get("lever") else f"ashby:{t.get('ashby', '')}")
                    for t in crit.get("target_companies") or [])),
                "portfolio_repo": st.text_input("Dépôt de ton portfolio (facultatif) : https://github.com/toi/toi.github.io",
                                                pf.get("repo") or ""),
                "portfolio_categories": st.text_area("Catégories de ton portfolio (clé | libellé)",
                                                     "\n".join(f"{k} | {v}" for k, v in (pf.get("categories") or {}).items()))}
        if st.form_submit_button("Enregistrer ma recherche", icon=":material/check:"):
            act("agent000", "save_criteria", form=form, ok="Recherche enregistrée.")
            _orch.clear()
            st.rerun()
    st.subheader("3. Réglages de collecte")
    st.caption("Ces options sont enregistrées dans ta configuration en ligne et appliquées à la prochaine collecte.")
    access = o.config.get("access") or {}
    with st.form("collection_options"):
        exa = st.checkbox("Chercher les annonces complètes avec Exa via Agent Reach",
                          bool(o.config["sources"].get("offer_enrichment", {}).get("enabled")))
        render = st.checkbox("Rendre les pages publiques JavaScript presque vides avec Scrapling",
                             bool(o.config.get("render", {}).get("enabled")))
        allow_robots = st.checkbox("Autoriser les pages que robots.txt interdit",
                                   bool(access.get("allow_robots_blocked")))
        restricted_sites = st.text_area("Sites à ne pas lire automatiquement (un par ligne : domaine | raison)",
                                        "\n".join(f"{x['host']} | {x.get('reason', '')}"
                                                  for x in access.get("restricted_sites") or []))
        blocked_challenges = st.text_area("Marqueurs qui arrêtent le rendu (un par ligne)",
                                          "\n".join(access.get("blocked_challenges") or []))
        st.caption("Les connexions, CAPTCHA/reCAPTCHA et protections anti-bot ne sont pas résolus. Les domaines restreints sont vérifiés avant toute lecture.")
        if st.form_submit_button("Enregistrer les réglages de collecte", icon=":material/check:"):
            act("agent000", "save_options", exa=exa, render=render, allow_robots_blocked=allow_robots,
                restricted_sites=restricted_sites, blocked_challenges=blocked_challenges,
                ok="Réglages de collecte enregistrés.")
            _orch.clear()
            st.rerun()


PAGES = {"Accueil": page_home, "Offre": page_offer, "Projets": page_projects, "Supervision": page_supervision,
         "Premiers pas": page_setup}


def main() -> None:
    skin()
    if not gate():
        return
    st.sidebar.title("Job Pilot")
    page = st.sidebar.radio("Pages", list(PAGES), index=list(PAGES).index(st.session_state.get("page", "Accueil")),
                            label_visibility="collapsed")
    st.session_state.page = page
    holder = busy_by()
    if holder:
        what = {REREAD_OWNER: "relecture d'une offre collée, environ une minute", "streamlit": "tâche lancée depuis "
                "le site"}.get(holder, holder)
        st.sidebar.warning(f"Tâche en cours ({what}) : modifications bloquées jusqu'à la fin.")
    if store() and st.sidebar.button("Recharger les données", icon=":material/refresh:"):
        st.session_state.pulled = False
        st.rerun()
    if os.environ.get("JOB_PILOT_APP_PASSWORD") and st.sidebar.button("Se déconnecter", icon=":material/logout:"):
        manager = _auth_cookie_manager()
        if manager:
            manager.delete(_AUTH_COOKIE_NAME, key="job-pilot-auth-delete")
        st.session_state.pop("auth", None)
        st.session_state.pop("tries", None)
        st.session_state.logged_out = True
        st.success("Session terminée.")
        st.stop()
    budget_note()
    flash()
    PAGES[page]()


@st.cache_data(ttl=600, show_spinner=False)
def storage() -> dict | None:
    s = store()
    return cloud.storage_summary(s) if s else None


def budget_note() -> None:
    """TRANSFER_BUDGET: what is slowed down, said on every page."""
    u = storage() or {}
    text = {"reduced": "une seule recherche automatique par jour",
            "reserve": "les recherches automatiques sont arrêtées, le reste est gardé pour le site",
            "closed": "les recherches automatiques sont arrêtées"}.get(u.get("level"))
    if text:
        st.sidebar.warning(f"Base en ligne : {u['used_gb']:.1f} Go téléchargés sur {u['limit_gb']:g} en {u['days']} jours. "
                           f"Pour ne pas dépasser : {text}.")


def store_closed(exc: cloud.StoreUnavailable) -> None:
    """STORE_UNAVAILABLE (real case 2026-12-22): say what happens instead of an error trace."""
    st.title("Job Pilot")
    if isinstance(exc, cloud.TransferBudgetSpent):
        st.error("Le site s'est arrêté de lui-même, juste avant la limite gratuite de la base en ligne. Tes données ne "
                 "sont pas effacées. Il revient tout seul quand les plus anciens téléchargements ont plus d'un mois.")
    elif exc.quota:
        st.error("La base de données en ligne (Neon) a épuisé son quota gratuit du mois. Tes données ne sont pas "
                 "effacées : le site revient quand le quota se renouvelle, ou dès que la formule est changée sur "
                 "console.neon.tech.")
    else:
        st.error("La base de données en ligne ne répond pas. Recharge la page dans quelques minutes.")


try:
    main()
except cloud.StoreUnavailable as closed:
    store_closed(closed)
