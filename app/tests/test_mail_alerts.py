"""Source mail_alerts (user request 2026-12-01: « la lecture des offres qui me sont envoyées par mail par les sites
comme Meteojob »). Fake mailbox and made-up alerts (no real mail in the tests): no network, nothing written to a
mailbox."""
import base64
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from conftest import FakeWeb, env_vars, ft_offer, make_instance, make_orch, run_main  # noqa: E402

from app.agent.source_mail_alerts import parse_apec, parse_linkedin, parse_meteojob, place  # noqa: E402

LINKEDIN = """Your job alert for Embedded Software Engineer in France
Data Engineer (H/F)
ACME SAS
75 - Paris 11e
This company is actively hiring
Apply with resume & profile
View job: https://www.linkedin.com/comm/jobs/view/4000000001/?trackingId=SECRETTRACKING&refId=x
---------------------------------------------------------
Sales Engineer
Shop Example
Paris
3 school alumni
View job: https://www.linkedin.com/comm/jobs/view/4000000002/?trackingId=OTHER
---------------------------------------------------------
See all jobs on LinkedIn:  https://www.linkedin.com/comm/jobs/search-results/?keywords=x
"""

METEOJOB = """        Bonjour Prénom Nom,
         2 nouvelles offres a été repérées à partir de vos critères de recherche d'emploi Meteojob :
            Data Engineer Python F/H
            Pour voir l'offre, copier coller ce lien dans votre navigateur : https://www.meteojob.com/jobs/51111111?my-meteo=true&auth=LOGINTOKEN
                BETA INDUSTRIE -
            CDI
            - Pau (64) - Nouvelle-Aquitaine
            - 36 000 € - 42 000 € par an
            ---------------------------
            Ingénieur data SQL (H/F)
            Pour voir l'offre, copier coller ce lien dans votre navigateur : https://www.meteojob.com/jobs/52222222?my-meteo=true&auth=LOGINTOKEN
                GAMMA &amp; CO -
            Intérim
              - 1 mois
            - Rennes (35) - Bretagne
            ---------------------------
"""


def apec_html():
    e = base64.b64encode(b"p1=www.apec.fr&p2=123456789W").decode().rstrip("=")
    me = base64.b64encode(b"p1=%40PERSONALTOKEN").decode()
    link = f"https://neomarket.diffusion.apec.fr/r/?id=h1,2,3&e={e}"
    return (f'<a href="https://neomarket.diffusion.apec.fr/r/?id=h1&e={me}">cliquez ici</a>'
            f'<a href="{link}">Data Engineer F/H</a><a href="{link}">DELTA</a>'
            f'<a href="{link}">CDI&nbsp;•</a><a href="{link}">Toulouse - 31</a>')


def message(frm, subject, text=None, html_=None):
    from email.message import EmailMessage
    m = EmailMessage()
    m["From"], m["Subject"], m["Date"] = frm, subject, "Mon, 30 Nov 2026 08:00:00 +0100"
    m["Message-ID"] = f"<{abs(hash(subject))}@example>"
    if text:
        m.set_content(text)
    if html_:
        if text:
            m.add_alternative(html_, subtype="html")
        else:
            m.set_content(html_, subtype="html")
    return m.as_bytes()


class FakeIMAP:
    """Records every command; answers SEARCH FROM "<sender>" SINCE ... and FETCH BODY.PEEK[]."""

    def __init__(self, mails):
        self.mails, self.calls = mails, []       # [(sender, raw bytes)]

    def login(self, u, p):
        self.calls.append(("login",))
        return "OK", [b""]

    def select(self, box, readonly=False):
        self.calls.append(("select", box, readonly))
        return "OK", [b"1"]

    def uid(self, cmd, *args):
        self.calls.append(("uid", cmd) + args)
        if cmd == "SEARCH":
            sender = args[1].split('"')[1]
            hits = [str(i + 1) for i, (frm, _) in enumerate(self.mails) if sender in frm]
            return "OK", [" ".join(hits).encode()]
        if cmd == "FETCH":
            assert args[1] == "(BODY.PEEK[])"
            return "OK", [(b"1 (BODY[]", self.mails[int(args[0]) - 1][1]), b")"]
        raise AssertionError(cmd)

    def logout(self):
        self.calls.append(("logout",))


def test_parsers_keep_offer_lines_only_and_clean_links():
    """LinkedIn / Meteojob / APEC: title, company, place, contract, salary, number; the stored link is rebuilt from the
    offer number (no tracking id, no login token, no identifier of yours)."""
    li = parse_linkedin(LINKEDIN)
    assert [o["title"] for o in li] == ["Data Engineer (H/F)", "Sales Engineer"]
    assert li[0]["company"] == "ACME SAS" and li[0]["url"] == "https://www.linkedin.com/jobs/view/4000000001/"
    mj = parse_meteojob(METEOJOB)
    assert mj[0] == {"external_id": "51111111", "title": "Data Engineer Python F/H", "company": "BETA INDUSTRIE",
                     "contract": "CDI", "location": "Pau (64) - Nouvelle-Aquitaine",
                     "salary_text": "36 000 € - 42 000 € par an", "url": "https://www.meteojob.com/jobs/51111111"}
    assert mj[1]["company"] == "GAMMA & CO" and mj[1]["title"] == "Ingénieur data SQL (H/F)"
    ap = parse_apec(apec_html())
    assert ap == [{"external_id": "123456789W", "title": "Data Engineer F/H", "company": "DELTA",
                   "contract": "CDI", "location": "Toulouse - 31",
                   "url": "https://www.apec.fr/candidat/recherche-emploi.html/emploi/detail-offre/123456789W"}]
    assert place("Pau (64) - Nouvelle-Aquitaine") == "64 - Pau" and place("Toulouse - 31") == "31 - Toulouse"
    assert place("Wissous, FR") == "Wissous, France" and place("Paris") == "Paris"


def test_mail_alerts_become_offers_read_only_and_merge_with_france_travail():
    """The daily collection reads the alerts of the listed senders only, read-only (EXAMINE + BODY.PEEK, never STORE);
    off-target titles are dropped (Sales Engineer); each offer is an excerpt (description_complete 0) until the same
    job (same company, title, city) comes with its full text from France Travail: then they merge."""
    mails = [("jobalerts-noreply@linkedin.com", message("jobalerts-noreply@linkedin.com", "alert", text=LINKEDIN)),
             ("ne-pas-repondre@meteojob.com", message("ne-pas-repondre@meteojob.com", "alert", text=METEOJOB)),
             ("offres@diffusion.apec.fr", message("offres@diffusion.apec.fr", "reco", html_=apec_html())),
             ("friend@example.org", message("friend@example.org", "Data Engineer (H/F)", text="hello"))]
    fake = FakeIMAP(mails)
    tmp_inst = None
    import tempfile
    tmp = Path(tempfile.mkdtemp())
    tmp_inst = make_instance(tmp)
    tmp_inst["overrides"]["sources"]["mail_alerts"] = {"enabled": True}
    tmp_inst["external_refs"]["mailbox"] = {"kind": "imap", "host": "imap.example.org", "user": "me@example.org",
                                            "password_env": "IMAP_PASSWORD"}
    from app.agent import source_mail_alerts as sm
    orig = sm.connect
    sm.connect = lambda cfg: fake
    try:
        with env_vars(FT_CLIENT_ID="id", FT_CLIENT_SECRET="s", IMAP_PASSWORD="app pass"):
            orch = make_orch(tmp, instance=tmp_inst, transport=FakeWeb(ft=[ft_offer(
                1, title="Data Engineer (H/F)", company="ACME SAS", city="75 - Paris 11e",
                desc="Texte complet de l'offre : C, Linux embarqué, 1 an d'expérience.")]))
            r = orch.run("daily")
    finally:
        sm.connect = orig
    assert r["status"] in ("succeeded", "partial"), r
    c = sqlite3.connect(orch.db_path)
    rows = {a: (s, d, u) for a, s, d, u in c.execute(
        "SELECT a.external_id, a.source_id, o.description_complete, a.url FROM offer_aliases a JOIN offers o USING(offer_id)")}
    assert "linkedin:4000000002" not in rows                                  # Sales Engineer: off-target
    assert rows["meteojob:51111111"][1] == 0 and rows["apec:123456789W"][1] == 0
    assert all("auth=" not in u and "trackingId" not in u for _, _, u in rows.values())
    li, ft = rows["linkedin:4000000001"], [v for k, v in rows.items() if v[0].startswith("france_travail")]
    assert ft and li[1] != 0                     # merged with the France Travail offer, which has the full text
    assert c.execute("SELECT COUNT(*) FROM offers WHERE company='ACME SAS'").fetchone()[0] == 1
    assert c.execute("SELECT location FROM offers WHERE company='BETA INDUSTRIE'").fetchone()[0] == "64 - Pau"
    cmds = {x[1] for x in fake.calls if x[0] == "uid"}
    assert cmds == {"SEARCH", "FETCH"} and ("select", "INBOX", True) in fake.calls
    searched = [x[3] for x in fake.calls if x[:2] == ("uid", "SEARCH")]
    assert not any("friend@example.org" in s for s in searched)               # only the listed senders



def test_the_hourly_alerts_chain_imports_the_alert_offers_without_the_other_sources():
    """CHAIN_SOURCES (user 2026-12-18): the 'alerts' chain (every hour online) turns the mail alerts into offers, then
    filters and scores them, without calling France Travail or any other source of the morning run."""
    import tempfile
    fake = FakeIMAP([("jobalerts-noreply@linkedin.com", message("jobalerts-noreply@linkedin.com", "alert", text=LINKEDIN))])
    tmp = Path(tempfile.mkdtemp())
    inst = make_instance(tmp)
    inst["overrides"]["sources"]["mail_alerts"] = {"enabled": True}
    inst["external_refs"]["mailbox"] = {"kind": "imap", "host": "imap.example.org", "user": "me@example.org",
                                        "password_env": "IMAP_PASSWORD"}
    from app.agent import source_mail_alerts as sm
    orig = sm.connect
    sm.connect = lambda cfg: fake
    web = FakeWeb(ft=[ft_offer(1)])
    try:
        with env_vars(FT_CLIENT_ID="id", FT_CLIENT_SECRET="s", IMAP_PASSWORD="app pass"):
            orch = make_orch(tmp, instance=inst, transport=web)
            r = orch.run("alerts")
    finally:
        sm.connect = orig
    assert r["status"] in ("succeeded", "partial"), r
    c = sqlite3.connect(orch.db_path)
    ids = {a for (a,) in c.execute("SELECT external_id FROM offer_aliases")}
    assert "linkedin:4000000001" in ids and not any(i.startswith("france_travail") for i in ids)
    assert not any("offresdemploi" in u or "access_token" in u for _, u in web.calls)   # no other source called
    sources = {s for (s,) in c.execute("SELECT source_id FROM source_runs WHERE run_id=?", (r["run_id"],))}
    assert sources == {"mail_alerts"}
    tasks = {a: s for a, s in c.execute("SELECT agent_id, status FROM sup_tasks WHERE run_id=?", (r["run_id"],))}
    assert set(tasks) == {"agent001", "agent002", "agent003", "agent004"}


def test_tests_never_reach_the_network_nor_use_real_keys():
    """TESTS_NO_NETWORK / TESTS_NO_REAL_KEYS (real case 2026-12-01: a daily-chain test called the real DeepSeek API
    with the key of .env, 26 s instead of 0.5 s): connections and name lookups outside this machine fail at once, and
    the secret keys read from .env are blank inside the tests."""
    import os
    import socket
    for k in ("DEEPSEEK_API_KEY", "IMAP_PASSWORD", "FT_CLIENT_SECRET"):
        assert os.environ.get(k, "") == ""
    for call in (lambda: socket.getaddrinfo("api.deepseek.com", 443), lambda: socket.create_connection(("1.1.1.1", 443), 2)):
        try:
            call()
        except OSError as exc:
            assert "TESTS_NO_NETWORK" in str(exc)
        else:
            raise AssertionError("network reached from a test")


if __name__ == "__main__":
    run_main(globals())
