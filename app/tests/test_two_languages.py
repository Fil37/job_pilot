"""TWO_LANGUAGES (request of the user 2026-12-23): the English profile next to the French one, CV and letter in the language
of the offer, the projects of a portfolio. Example data and fake model only."""
import json
import sqlite3
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from conftest import SCHEMAS, FakeWeb, env_vars, ft_offer, make_orch, run_main  # noqa: E402
from test_first_steps import tiny_pdf  # noqa: E402

from app.agent import common_language as cl  # noqa: E402
from app.agent.agent006_application_builder import engine  # noqa: E402
from app.agent.supervision import ClosingConnection  # noqa: E402

LEX = SCHEMAS["words"]["skill_lexicon"]
FR = {"identity": {"full_name": "Camille Martin", "city": "Paris", "country": "France", "mobility": "Mobilité France, dont Lyon",
                   "headline_variants": ["Ingénieure data junior"], "tagline_variants": ["Python · SQL"]},
      "summary_variants": ["Ingénieure diplômée en données, je conçois des pipelines avec Python et SQL pour les équipes."],
      "experiences": [{"id": "exp_1", "kind": "internship", "role": "Stagiaire data", "company": "Acme", "city": "Paris",
                       "start": "2025-03", "end": "2025-08", "bullets": [
                           {"id": "exp_1_b1", "variants": ["Pipeline **Python** traitant 2 500 000 lignes par jour, latence de 0,9 s."],
                            "skills": ["python"], "figures": ["2500000", "0,9"]}]}],
      "projects": [{"id": "prj_1", "name": "Tableau de bord SQL", "tags": "SQL", "bullets": [
          {"id": "prj_1_b1", "variants": ["Tableau de bord des ventes en SQL."], "skills": ["sql"], "figures": []}]}],
      "skills": [{"name": "python", "level": "core"}, {"name": "sql", "level": "working"}],
      "skill_groups": [{"label": "Données", "text": "Python, SQL."}],
      "education": [{"id": "edu_1", "degree": "Diplôme d'ingénieur", "school": "Polytech", "start": "2022", "end": "2025", "bullets": []}],
      "languages": [{"name": "Français", "level": "natif"}]}
EN = {"Ingénieure data junior": "Junior data engineer", "Mobilité France, dont Lyon": "Mobile across France, including Lyon",
      FR["summary_variants"][0]: "Data engineering graduate, I design pipelines with Python and SQL for the teams.",
      "Stagiaire data": "Data engineering intern", "Français": "French", "natif": "native",
      "Données": "Data", "Diplôme d'ingénieur": "Engineering degree",
      "Pipeline **Python** traitant 2 500 000 lignes par jour, latence de 0,9 s.":
          "**Python** pipeline processing 2 500 000 rows per day, latency of 0,9 s.",
      "Tableau de bord SQL": "SQL dashboard", "Tableau de bord des ventes en SQL.": "Sales dashboard in SQL."}


class Model:
    """The fake model behind every context: `answer(payload, n)`; the payloads are kept."""

    def __init__(self, answer):
        self.answer, self.sent = answer, []

    def __enter__(self):
        from app.agent import agent000_job_pilot as a0
        self.cls, self.original = a0.Orchestrator, a0.Orchestrator._ctx

        def ctx_with_model(orch, *a, **k):
            ctx = self.original(orch, *a, **k)

            def transport(url, headers, body, timeout):
                self.sent.append(body["messages"])
                ans = self.answer(json.loads(body["messages"][1]["content"]), len(self.sent))
                return 200, {"choices": [{"message": {"content": json.dumps(ans)}}], "usage": {"prompt_tokens": 9, "completion_tokens": 9}}
            ctx.llm_transport = transport
            return ctx
        self.cls._ctx = ctx_with_model
        self.env = env_vars(DEEPSEEK_API_KEY="test-key-long")
        self.env.__enter__()
        return self

    def __exit__(self, *exc):
        self.cls._ctx = self.original
        self.env.__exit__(*exc)


def translator(payload, _n):
    return {"texts": {k: EN.get(t, t) for k, t in payload["texts"].items()}}


def with_profiles(orch, english=True):
    orch.act("agent001", "save_profile", yaml_text=yaml.safe_dump(FR, allow_unicode=True))
    if english:
        with Model(translator):
            r = orch.act("agent001", "translate_profile", to="en")
        orch.act("agent001", "save_profile", yaml_text=r["yaml"], lang="en")
        return r


def refused(fn, *a, **k) -> str:
    try:
        fn(*a, **k)
    except ValueError as exc:
        return str(exc)
    raise AssertionError("accepted")


def test_the_language_of_an_offer_is_a_fixed_rule():
    assert cl.offer_language({"title": "Embedded Software Engineer F/H", "description": "You will design the drivers of our boards and work with the team."}) == "en"
    assert cl.offer_language({"title": "Embedded Software Engineer", "description": "Vous concevez les pilotes de nos cartes avec l'équipe et vous êtes curieux."}) == "fr"
    assert cl.offer_language({"title": "Ingenieur", "description": "Wir suchen einen Ingenieur und bieten dir die Arbeit mit der Hardware."}) == "en"
    assert cl.offer_language({"title": "FPGA", "description": ""}) == "fr"


def test_a_translation_may_not_change_a_fact():
    def hard(s, t):
        return cl.translation_problems(s, t, "fr", "en", LEX)[0]
    assert hard("Réduction de 4 885 à 735, 123,69 MHz", "Reduced from 4,885 to 735, 123.69 MHz") == []
    assert "figures" in hard("Réduction de 30 %", "Reduction of 40%")[0]
    assert "figures" in hard("Comparaison de sept architectures", "Comparison of 7 architectures")[0]
    assert "bold" in hard("Une **carte** testée", "A tested board")[0]
    assert "English" in hard("Conception de la carte pour les essais et la mesure", "Conception de la carte pour les essais et la mesure")[0]
    assert cl.translation_problems("Projet en Python", "Python and Kubernetes project", "fr", "en", LEX)[1]
    assert cl.english_typo("1 632 W ; 0,9 V ; 4 % and 4,885") == "1,632 W; 0.9 V; 4% and 4,885"


def test_translation_validation_and_update():
    orch = make_orch()
    refused(orch.act, "agent001", "translate_profile", to="en")                         # the example is not your profile
    r = with_profiles(orch)
    en = cl.own_profile(orch.instance, "en")
    bullet = en["experiences"][0]["bullets"][0]
    assert bullet["variants"] == ["**Python** pipeline processing 2,500,000 rows per day, latency of 0.9 s."]
    assert en["experiences"][0]["dates_text"] == "March to August 2025" and en["skills"] == FR["skills"]
    assert r["differences"] == [] and not (orch.instance_dir / "profile.en.draft.yaml").exists()
    # your correction of a translation stays; only a changed text is translated again
    en["projects"][0]["name"] = "Sales dashboard"
    en["identity"]["links"] = {"portfolio": "https://camille.github.io/en/"}
    orch.act("agent001", "save_profile", yaml_text=yaml.safe_dump(en), lang="en")
    fr = json.loads(json.dumps(FR))
    fr["summary_variants"] = ["Ingénieure diplômée, je conçois des pipelines avec Python pour les équipes de la santé."]
    orch.act("agent001", "save_profile", yaml_text=yaml.safe_dump(fr, allow_unicode=True))
    assert cl.pair_state(orch.instance)["en_behind"]
    with Model(lambda p, n: {"texts": {k: "Graduate engineer, I design pipelines with Python for the health teams." for k in p["texts"]}}) as m:
        r = orch.act("agent001", "translate_profile", to="en")
    assert r["translated"] == 1 and list(json.loads(m.sent[0][1]["content"])["texts"]) == ["summary_variants/0"]
    new = yaml.safe_load(r["yaml"])
    assert new["identity"]["links"]["portfolio"].endswith("/en/")            # your English link stays
    assert new["projects"][0]["name"] == "Sales dashboard" and "health" in new["summary_variants"][0]
    orch.act("agent001", "save_profile", yaml_text=r["yaml"], lang="en")
    assert not cl.pair_state(orch.instance)["en_behind"]
    assert "anglais" in refused(orch.act, "agent001", "save_profile", yaml_text=yaml.safe_dump(fr, allow_unicode=True), lang="en")


def test_a_translation_that_changes_a_figure_is_never_kept():
    orch = make_orch()
    with_profiles(orch, english=False)
    bad = FR["experiences"][0]["bullets"][0]["variants"][0]
    with Model(lambda p, n: {"texts": {k: "Python pipeline for 9 rows" if t == bad else EN.get(t, t) for k, t in p["texts"].items()}}):
        r = orch.act("agent001", "translate_profile", to="en")
    assert yaml.safe_load(r["yaml"])["experiences"][0]["bullets"][0]["variants"] == [bad]
    assert any("à écrire toi-même" in x for x in r["to_check"])


def test_your_own_english_cv_keeps_its_words_and_differences_are_reported():
    orch = make_orch()
    with_profiles(orch, english=False)
    lines = ["Camille Martin", "Junior data engineer", "Experience", "Data intern at Acme, March 2025 to September 2025",
             "I built the Python ingestion of 2,500,000 rows for the sales team", "This is the work that you can read on my page"]
    ans = {"identity": {"full_name": "Camille Martin", "headline_variants": ["Junior data engineer"]},
           "experiences": [{"kind": "internship", "role": "Data intern", "company": "Acme", "city": "Paris", "start": "2025-03",
                            "end": "2025-09", "bullets": [{"text": lines[4], "skills": ["python"]}]}],
           "skills": [{"name": "Python", "level": "working"}]}
    with Model(lambda p, n: ans):
        r = orch.act("agent001", "import_cv", pdf=tiny_pdf(lines))
    assert r["lang"] == "en" and (orch.instance_dir / "profile.en.draft.yaml").is_file()
    assert not (orch.instance_dir / "profile.draft.yaml").exists()
    said = " ".join(r["differences"])
    assert "Tableau de bord SQL" in said and "2025-08" in said and "2025-09" in said and "0.9" in said
    orch.act("agent001", "save_profile", yaml_text=r["yaml"], lang="en")
    with Model(translator) as m:                          # the missing project is proposed, your own lines are not touched
        r = orch.act("agent001", "translate_profile", to="en")
    asked = json.loads(m.sent[0][1]["content"])["texts"].values()
    assert "Tableau de bord SQL" in asked and "Stagiaire data" not in asked
    new = yaml.safe_load(r["yaml"])
    assert new["experiences"][0]["bullets"][0]["variants"] == [lines[4]] and new["projects"][0]["name"] == "SQL dashboard"
    assert new["experiences"][0]["id"] == "exp_1" and new["skills"][0]["name"] == "python"


OFFER_EN = ("You will build the data pipelines of our teams with Python and SQL, and you will work with the analysts. "
            "This is a role for a junior engineer who likes to learn. A cover letter is welcome.")


def application(orch, answer=lambda p, n: {}, **params):
    oid = sqlite3.connect(orch.db_path).execute("SELECT offer_id FROM offers").fetchone()[0]
    with Model(answer) as m:
        r = orch.run("application", params={"agent006": {"offer_id": oid, **params}})
    assert r["status"] != "failed" or not engine(type("C", (), {"config": orch.config})()), r["tasks_failed"]
    if not engine(type("C", (), {"config": orch.config})()):
        return None
    folder = orch.runs_dir / r["run_id"] / f"application_{oid}"
    return folder, m


def test_an_english_offer_gets_an_english_cv_and_letter():
    with env_vars(FT_CLIENT_ID="id", FT_CLIENT_SECRET="s"):
        orch = make_orch(transport=FakeWeb(ft=[ft_offer(1, desc=OFFER_EN)]))
        orch.run("daily")
    got = application(orch)                              # no English profile yet: French CV, and it is said
    if got is None:
        return
    assert "profil anglais n'est pas encore validé" in (got[0] / "package.md").read_text(encoding="utf-8") and "Langues :" in (got[0] / "cv.txt").read_text(encoding="utf-8")
    with_profiles(orch)
    words = ("I would like to join your team as a data engineer because the pipelines you describe are the work I know. " * 4,
             "During my internship I built a Python pipeline processing 2,500,000 rows per day with a latency of 0.9 s, and a "
             "sales dashboard in SQL. " * 5, "I live in Paris and I am available to meet you for an interview at any time you like. " * 3)
    folder, m = application(orch, lambda p, n: {"paragraphs": list(words)} if "offer_location" in p else {})
    cv, tex = (folder / "cv.txt").read_text(encoding="utf-8"), (folder / "letter.tex").read_text(encoding="utf-8")
    for x in ("Technical skills", "Professional experience", "Projects", "Education", "Languages:", "French (native)",
              "March to August 2025", "2022 to 2025", "Junior data engineer"):
        assert x in cv, x
    assert "Compétences" not in cv and "Expériences" not in cv
    assert "Dear Hiring Manager" in tex and "application for the position of" in tex and "Madame" not in tex
    assert "French" not in m.sent[0][0]["content"] and "English" in m.sent[0][0]["content"]
    checks = json.loads((folder / "checks.json").read_text(encoding="utf-8"))
    assert checks["language"] == "en" and "Langue du CV et de la lettre : anglais" in (folder / "package.md").read_text(encoding="utf-8")
    from app.agent.agent010_followup_coach import application_language
    assert application_language(folder) == "en"
    # the reading of the offer cites the lines of the French profile: found again in the English CV
    from app.agent.common_audit import package_review
    reqs = [{"label": "Python", "quote": "Python", "match": "oui", "importance": "obligatoire", "cv": ["E1.1"]}]
    assert package_review(folder, reqs, FR, cl.own_profile(orch.instance, "en"))["review"]["shown_share"] == 100
    folder, _m = application(orch, language="fr")       # your choice wins
    assert "Langues :" in (folder / "cv.txt").read_text(encoding="utf-8")


PAGE = ("<html><head><title>Camille</title></head><body><h1>Mes projets</h1><p>" + "Je présente ici les projets que je réalise. " * 12 +
        "</p><h2>Robot suiveur</h2><p>Robot piloté en Python avec une précision de 3 cm.</p><h2>Tableau de bord SQL</h2>"
        "<p>Tableau de bord des ventes en SQL.</p><a href='en.html'>English</a><a href='detail.html'>Détail</a></body></html>")
DETAIL = "<html><body><h1>Drone</h1><p>" + "Le drone est décrit dans cette page pour les curieux. " * 12 + "Drone stabilisé par un filtre.</p></body></html>"
ENGLISH = "<html><body><h1>Line robot</h1><p>" + "This is the page of the projects that I build for you. " * 12 + "</p></body></html>"


def portfolio(payload, _n):
    t, out = payload["portfolio_text"], []
    for name, text, skills in (("Robot suiveur", "Robot piloté en Python avec une précision de 3 cm.", ["python", "précision"]),
                               ("Tableau de bord SQL", "Tableau de bord des ventes en SQL.", ["sql"]),
                               ("Drone", "Drone stabilisé par un filtre.", [])):
        if text in t:
            out.append({"name": name, "kind": "personal", "start": "", "bullets": [{"text": text, "skills": skills},
                                                                                 {"text": "Phrase inventée", "skills": []}]})
    return {"projects": out}


def test_portfolio_projects_from_a_link_then_a_pdf():
    from test_one_link import World
    base = "https://camille.github.io/"
    with World({base: PAGE, base + "detail.html": DETAIL, base + "en.html": ENGLISH}) as w:
        orch = w.orch
        orch.instance["profile_path"] = str(orch.instance_dir / "profile.yaml")
        with_profiles(orch, english=False)
        with Model(portfolio) as m:
            r = orch.act("agent001", "import_portfolio", url=base)
        assert "Line robot" not in m.sent[0][1]["content"]                       # the English page is another profile's
        assert {p["name"]: p["same_as"] for p in r["projects"]} == {"Robot suiveur": "", "Tableau de bord SQL": "Tableau de bord SQL", "Drone": ""}
        assert all(len(p["bullets"]) == 1 for p in r["projects"]) and r["lang"] == "fr"     # the invented sentence is dropped
        path = cl.profile_file(orch.instance)
        path.write_text("# mon commentaire\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
        orch.act("agent001", "add_projects", projects=[r["projects"][0]], lang="fr")
        draft = (orch.instance_dir / "profile.draft.yaml").read_text(encoding="utf-8")
        data = yaml.safe_load(draft)
        assert "# mon commentaire" in draft and [p["name"] for p in data["projects"]] == ["Tableau de bord SQL", "Robot suiveur"]
        assert data["projects"][1]["bullets"][0]["skills"] == ["python"] and len(data["skills"]) == 2      # « précision » is no skill
        assert len(cl.own_profile(orch.instance, "fr")["projects"]) == 1          # nothing used before you validate
        orch.act("agent001", "save_profile", yaml_text=draft)
        assert len(cl.own_profile(orch.instance, "fr")["projects"]) == 2
        # SAME_PROJECT_SAME_ID: added from both pages, one project in two languages; another project has another id
        with Model(translator):
            r = orch.act("agent001", "translate_profile", to="en")
        orch.act("agent001", "save_profile", yaml_text=yaml.safe_dump({**yaml.safe_load(r["yaml"]), "projects": []}), lang="en")
        def item(name, text):
            return {"name": name, "tags": "Python", "kind": "personal", "start": "2025", "bullets": [{"variants": [text], "skills": ["python"]}]}
        orch.act("agent001", "add_projects", lang="en", projects=[item("Drone", "A drone in the air."), item("Line robot", "Robot with 3 cm accuracy.")])
        en = yaml.safe_load((orch.instance_dir / "profile.en.draft.yaml").read_text(encoding="utf-8"))["projects"]
        fr = {p["name"]: p["id"] for p in cl.own_profile(orch.instance, "fr")["projects"]}
        assert {p["name"]: p["id"] for p in en}["Line robot"] == fr["Robot suiveur"] and en[0]["id"] not in fr.values()
        with Model(portfolio):
            r = orch.act("agent001", "import_portfolio", pdf=tiny_pdf(["Mes projets sont dans ce document pour les curieux."] * 6 +
                                                                       ["Robot suiveur", "Robot piloté en Python avec une précision de 3 cm."]))
        assert [p["same_as"] for p in r["projects"]] == ["Robot suiveur"] and r["method"] == "PDF"
        refused(orch.act, "agent001", "import_portfolio")


def card(img, title, text, tags, extra=""):
    return (f'<article class="proj" data-type="perso"><div class="side"><b>x</b> nov. 2025 à févr. 2026</div><img src="a/{img}">'
            f'<h3>{title}</h3><p>{text}</p>{extra}<ul>' + "".join(f"<li>{t}</li>" for t in tags) + "</ul></article>")


def test_the_portfolio_is_followed_without_any_model():
    """PORTFOLIO_FOLLOWED: new, changed, edited, removed cards, in the two languages, during a normal run."""
    from test_one_link import World
    fr, en = "https://camille.github.io/", "https://camille.github.io/en/"
    figures = "<div class='figures'><div><b>4 835 → 733</b><span>éléments</span></div></div>"
    dash = card("dash.svg", "Tableau de bord SQL", "Tableau de bord des ventes de la boutique en SQL.", ["SQL"])
    drone = card("drone.svg", "Drone autonome", "Un drone qui suit une ligne avec une carte et un filtre. Il vole pour les essais.",
                 ["Python", "FreeRTOS", "whisper.cpp"], figures)
    robot = card("robot.svg", "Robot trieur", "Un robot qui trie les pièces de la chaîne avec une caméra.", ["Python"])
    drone_en = card("drone.svg", "Autonomous drone", "A drone that follows a line with a board and a filter for the tests.", ["Python", "FreeRTOS"])
    dash_en = card("dash.svg", "SQL dashboard", "A sales dashboard for the shop in SQL, with the figures of the day.", ["SQL"])
    with World({fr: dash + drone, en: dash_en + drone_en}) as w:
        orch = w.orch
        orch.instance["profile_path"] = str(orch.instance_dir / "profile.yaml")
        orch.instance["criteria"] = {"roles": ["data engineer"]}
        prof = json.loads(json.dumps(FR))
        prof["identity"]["links"] = {"portfolio": fr}
        path = cl.profile_file(orch.instance)
        orch.act("agent001", "save_profile", yaml_text="# mes notes\n" + yaml.safe_dump(prof, allow_unicode=True))
        with Model(translator):
            r = orch.act("agent001", "translate_profile", to="en")
        assert "attend" not in str(r) and orch.act("agent001", "sync_portfolio")["waiting"] == ["en"]      # a draft waits for you
        new = yaml.safe_load(r["yaml"])
        new["identity"]["links"] = {"portfolio": en}
        orch.act("agent001", "save_profile", yaml_text=yaml.safe_dump(new), lang="en")

        def names(lang):
            return {p["name"]: p for p in cl.own_profile(orch.instance, lang)["projects"]}
        told = orch.act("agent001", "sync_portfolio")["told"]
        assert len(told) == 2 and all("Drone autonome" in x or "Autonomous drone" in x for x in told), told
        d = names("fr")["Drone autonome"]
        assert (d["start"], d["end"], d["kind"]) == ("2025-11", "2026-02", "personal") and "# mes notes" in path.read_text(encoding="utf-8")
        assert d["bullets"][1]["variants"] == ["**4 835 à 733** éléments."] and d["bullets"][0]["skills"] == ["python", "rtos"]
        assert d["id"] == names("en")["Autonomous drone"]["id"] and names("fr")["Tableau de bord SQL"]["bullets"] == FR["projects"][0]["bullets"]
        assert not cl.pair_state(orch.instance)["en_behind"]
        assert orch.act("agent001", "sync_portfolio")["told"] == []
        # the next run: a changed card is updated, a new one is added, and you are told; the dashboard keeps your words
        w.pages[fr] = dash.replace("boutique", "société") + drone.replace("733", "700") + robot
        rep = orch.run("rescore", only=["agent001"])
        assert rep["status"] in ("succeeded", "partial"), rep["tasks_failed"]
        with sqlite3.connect(orch.db_path, factory=ClosingConnection) as c:
            alerts = " ".join(x[0] for x in c.execute("SELECT message FROM alerts WHERE category='portfolio'"))
        assert "mis à jour : Drone" in alerts and "ajouté : Robot" in alerts and "tes propres mots" in alerts, alerts
        assert "700" in names("fr")["Drone autonome"]["bullets"][1]["variants"][0] and "Robot trieur" in names("fr")
        assert names("fr")["Tableau de bord SQL"]["bullets"] == FR["projects"][0]["bullets"] and cl.pair_state(orch.instance)["en_behind"]
        # you edit one and remove the other: neither is written again; a card taken off the page deletes nothing
        prof = yaml.safe_load(path.read_text(encoding="utf-8"))
        prof["projects"] = [p for p in prof["projects"] if p["name"] != "Robot trieur"]
        next(p for p in prof["projects"] if p["name"] == "Drone autonome")["name"] = "Mon drone"
        orch.act("agent001", "save_profile", yaml_text=yaml.safe_dump(prof, allow_unicode=True))
        w.pages[fr] = dash.replace("boutique", "société") + drone.replace("733", "650") + robot.replace("caméra", "caméra rapide")
        assert "propres mots" in " ".join(orch.act("agent001", "sync_portfolio")["told"])
        assert "Mon drone" in names("fr") and "Robot trieur" not in names("fr")
        w.pages[fr] = dash
        orch.act("agent001", "sync_portfolio")
        assert "Mon drone" in names("fr")
        w.pages.pop(fr)                                 # the site does not answer: said, nothing changes, the run goes on
        before = path.read_text(encoding="utf-8")
        assert orch.act("agent001", "sync_portfolio")["problems"] and path.read_text(encoding="utf-8") == before


if __name__ == "__main__":
    run_main(dict(globals()))
