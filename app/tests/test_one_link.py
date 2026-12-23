"""ONE_LINK (2026-12-23): one offer from a link or a PDF, read step by step, checked by you, added and judged."""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from conftest import run_main  # noqa: E402

from app.agent import db_connect, source_link as link  # noqa: E402
from app.agent.agent000_job_pilot import Orchestrator  # noqa: E402
from app.agent.common_http import SourceError  # noqa: E402

BODY = ("Vos missions : concevoir des cartes électroniques. Votre profil : diplôme d'ingénieur, compétences en VHDL, "
        "première expérience souhaitée. Poste en CDI. ") * 6
LD = {"@type": "JobPosting", "title": "Ingénieur FPGA", "description": f"<p>{BODY}</p>", "employmentType": "FULL_TIME",
      "hiringOrganization": {"name": "Acme"}, "jobLocation": [{"address": {"addressLocality": "Grenoble"}}]}
PAGE = f'<html><title>Ingénieur FPGA | Acme</title><script type="application/ld+json">{json.dumps(LD)}</script></html>'
WALL = "<html><main>LinkedIn: Log In or Sign Up. " + BODY + "</main></html>"


def refused(fn, *a, **k):
    try:
        fn(*a, **k)
    except (ValueError, SourceError) as exc:
        return str(exc)
    raise AssertionError("accepted")


class World:
    """The network replaced: pages by address, the two heavier methods counted."""

    def __init__(self, pages, reach=None, browser=None):
        self.pages, self.calls = pages, []
        self.saved = (link._hop, link._reach_read, link.pages._render_page, link.pages._public_https)
        link._hop = self.hop
        link._reach_read = lambda ctx, args: self.calls.append(args[0]) or (reach or self.none)()
        link.pages._render_page = lambda ctx, url: self.calls.append("browser") or browser
        link.pages._public_https = lambda url: url.startswith("https://") and "internal" not in url
        self.orch = Orchestrator(db_path=(d := Path(tempfile.mkdtemp())) / "t.db", runs_dir=d / "runs", instance={},
                                 transport=lambda *a: (404, ""), backup=False)
        self.orch.startup()

    def none(self):
        raise SourceError("source_unavailable", "page non lue")

    def hop(self, url, headers, timeout):
        self.calls.append(url)
        answer = self.pages.get(url, (404, "", None))
        return answer if isinstance(answer, tuple) else (200, answer, None)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        link._hop, link._reach_read, link.pages._render_page, link.pages._public_https = self.saved

    def read(self, **k):
        return self.orch.act("agent002", "read_offer", **k)["draft"]


def test_links_as_you_copy_them():
    assert link.normal_url("https://fr.linkedin.com/jobs/view/ing%C3%A9nieur-at-x-4183115385?trk=a") == \
        link.normal_url("www.linkedin.com/jobs/search/?currentJobId=4183115385&geo=1") == \
        "https://www.linkedin.com/jobs/view/4183115385"
    assert "offre précise" in refused(link.normal_url, "https://www.linkedin.com/feed/")
    for bad in ("http://127.0.0.1:8791/", "file:///etc/passwd", "https://localhost/x", "ftp://a.b/c"):
        refused(link.normal_url, bad)


def test_the_page_first_then_each_heavier_method():
    with World({"https://a.fr/1": PAGE}) as w:
        d = w.read(url="https://a.fr/1")
        assert d["ok"] and d["method"] == "page publique" and w.calls == ["https://a.fr/1"]
        assert (d["title"], d["company"], d["location"], d["contract"]) == ("Ingénieur FPGA", "Acme", "Grenoble", "CDI")
    with World({"https://a.fr/1": "<html><div id=root></div></html>"}, reach=lambda: {"title": "Poste", "text": BODY}) as w:
        d = w.read(url="https://a.fr/1")
        assert d["ok"] and d["method"] == "lecteur web" and w.calls == ["https://a.fr/1", "web"]
    with World({}, browser=BODY) as w:
        d = w.read(url="https://a.fr/1")
        assert d["ok"] and d["method"] == "navigateur (scraping)" and w.calls[1:] == ["web", "browser"]
    with World({}) as w:
        d = w.read(url="https://a.fr/1")
        assert not d["ok"] and len(d["steps"]) == 3 and d["text"] == ""


def test_a_linkedin_login_page_is_not_the_offer():
    """Real case 2026-12-23: the LinkedIn reader answered « ok » with the login page."""
    url = "https://www.linkedin.com/jobs/view/4504085286"
    with World({url: WALL}, reach=lambda: {"title": "x", "text": "LinkedIn: Log In or Sign Up " + BODY}) as w:
        d = w.read(url=url)
        assert not d["ok"] and w.calls == [url, "linkedin", "web", "browser"]
        assert "connexion" in d["steps"][0]["result"] and "connexion" in d["steps"][1]["result"]
    page = (f'<main>Identifiez-vous <div class="x show-more-less-html__markup y">{BODY}</div>'
            f'Offres similaires : 10 ans d\'expérience {BODY}</main>')
    with World({url: page}) as w:                         # only this offer, never the other ones listed under it
        assert "10 ans" not in w.read(url=url)["text"]


def test_redirects_and_forbidden_sites_are_checked_at_every_step():
    with World({"https://a.fr/1": (302, "", "https://intranet.internal/x"), "https://intranet.internal/x": PAGE}) as w:
        d = w.read(url="https://a.fr/1")
        assert "https://intranet.internal/x" not in w.calls and not d["ok"]
    with World({"https://a.fr/1": (301, "", "/2"), "https://a.fr/2": PAGE}) as w:
        assert w.read(url="https://a.fr/1")["url"] == "https://a.fr/2"
    with World({"https://www.hellowork.com/1": PAGE}, browser=BODY) as w:       # listed in Settings: no method reads it
        d = w.read(url="https://www.hellowork.com/1")
        assert not d["ok"] and w.calls == [] and "à ne pas lire" in d["steps"][0]["result"]


def small_pdf(text: str) -> bytes:
    lines = [text[i:i + 80] for i in range(0, len(text), 80)]
    draw = "BT /F1 10 Tf 40 800 Td 12 TL " + " ".join(f"({x}) Tj T*" for x in lines) + " ET"
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
               f"<< /Length {len(draw)} >>\nstream\n{draw}\nendstream",
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, places = "%PDF-1.4\n", []
    for i, o in enumerate(objects, 1):
        places.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n"
    start = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n" + "".join(f"{p:010d} 00000 n \n" for p in places)
    return (out + f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF").encode("latin-1")


def test_an_offer_in_a_pdf():
    text = "Ingenieur FPGA CDI. Vos missions : concevoir des cartes. Votre profil : experience en VHDL, competence en C. " * 6
    with World({}) as w:
        d = w.read(pdf=small_pdf(text))
        assert d["ok"] and d["method"] == "PDF" and "concevoir des cartes" in d["text"] and w.calls == []
        assert not w.read(pdf=small_pdf("Curriculum vitae"))["ok"]
        refused(w.read, pdf=b"MZ not a pdf")
        refused(w.read)
        r = w.orch.act("agent002", "add_read_offer", title="Ingénieur FPGA", company="Acme", text=d["text"])
        with db_connect(w.orch.db_path) as c:
            assert c.execute("SELECT url FROM offers WHERE offer_id=?", (r["offer_id"],)).fetchone()[0].startswith("pdf:")


def test_the_checked_offer_is_added_once():
    with World({}) as w:
        def add(**k):
            return w.orch.act("agent002", "add_read_offer", **{**dict(title="Ingénieur FPGA", company="Acme",
                              location="Grenoble", text=BODY, url="https://www.linkedin.com/jobs/view/4504085286"), **k})
        first = add()
        assert first["kind"] == "new" and add()["offer_id"] == first["offer_id"]
        other = add(url="https://acme.fr/jobs/1", text=BODY + "Avantages : tickets restaurant.")
        assert (other["kind"], other["offer_id"]) == ("merged", first["offer_id"])           # same job, another site
        with db_connect(w.orch.db_path) as c:
            row = c.execute("SELECT description, description_complete, status, text_updated_at, source_id FROM offers").fetchall()
            assert len(row) == 1 and "tickets restaurant" in row[0][0] and row[0][1] == 1 and row[0][2] == "new" and row[0][3]
            c.execute("UPDATE offers SET status='applied'")
        add()
        with db_connect(w.orch.db_path) as c:
            assert c.execute("SELECT status FROM offers").fetchone()[0] == "applied"          # your application is kept
        refused(add, company=" ")
        refused(add, text="trop court")


def test_a_title_read_in_the_address_when_the_page_gives_none():
    assert link.slug_title("https://a.com/job/ingenieur-c-linux-h-f-in-toulouse-jid-3488") == "Ingenieur c linux h f in toulouse"
    assert link.slug_title("https://a.com/jobs/58674022") == ""


def test_fields_not_written_in_the_offer_are_dropped():
    class Client:
        def chat_json(self, messages, **k):
            return {"title": "Ingénieur FPGA", "company": "Société inventée", "location": "", "contract": "CDI", "salary_text": ""}

    class Ctx:
        run_id = task_id = "x"
    assert link.fields_by_model(Client(), Ctx, "Ingénieur FPGA en CDI chez Acme") == {"title": "Ingénieur FPGA", "contract": "CDI"}


if __name__ == "__main__":
    run_main(globals())
