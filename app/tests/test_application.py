"""agent006 — no invented content, correction loop of the model, LaTeX escaping, ATS check, full package (fake model,
real Tectonic when installed), web actions (nothing is sent)."""
import json
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from conftest import EXAMPLE_PROFILE, SCHEMAS, FakeWeb, env_vars, ft_offer, make_orch, run_main  # noqa: E402

from app.agent.agent001_profile_builder import load_profile  # noqa: E402
from app.agent.agent006_application_builder import (ats_problems, ask_with_corrections, cv_offer_match, engine,  # noqa: E402
                                                     fact_problems, novel_words, profile_corpus, tex)

LEX = SCHEMAS["words"]["skill_lexicon"]
CORPUS = profile_corpus(load_profile(EXAMPLE_PROFILE))


def test_invented_figure_or_technology_is_detected():
    """Case CV_FACTS_FROM_PROFILE: '45 %' and 'Kubernetes' are not in the example profile; '30 %' and Airflow are."""
    assert fact_problems("Réduction de 30 % avec Airflow et Python.", CORPUS, LEX) == []
    probs = " | ".join(fact_problems("Réduction de 45 % du coût sur Kubernetes.", CORPUS, LEX))
    assert "['45']" in probs and "kubernetes" in probs


def test_claims_absent_from_the_profile_are_detected():
    """Incident 2026-11-21 (CV for a real offer, check SUMMARY_WORDS_FROM_PROFILE): 'avec un souci de robustesse et de
    maintenabilité' was added by the model."""
    assert novel_words("Pipeline d'ingestion quotidien en Python", CORPUS) == []
    assert novel_words("avec un souci de robustesse et de maintenabilité", CORPUS) == ["maintenabilite", "robustesse"]


def test_model_text_is_escaped_never_executed():
    """Case: a model answer containing LaTeX commands stays text (\\input, \\write18 are escaped); **bold** works."""
    out = tex(r"Projet \input{/etc/passwd} \write18{ls} 100% & **FPGA** #1 _x_")
    assert r"\input" not in out and r"\write18" not in out and r"\textbackslash{}input" in out
    assert r"100\%" in out and r"\&" in out and r"\textbf{FPGA}" in out and r"\#1" in out


class FakeClient:
    def __init__(self, answers):
        self.answers, self.messages = list(answers), []

    def chat_json(self, messages, **kw):
        self.messages.append(list(messages))
        return self.answers.pop(0)


def test_correction_loop_names_the_defect_and_stops_after_three():
    """Case (skill rule): at most 3 re-sends, each one naming the defect; then None (the program uses your wording)."""
    class Ctx:
        run_id = task_id = "t"
    bad = {"x": 1}
    client = FakeClient([bad] * 4)
    ans, probs, n = ask_with_corrections(client, "sys", {}, lambda a: ["figures not in the profile: ['45']"],
                                         purpose="t", ctx=Ctx, max_corrections=3)
    assert ans is None and n == 3 and len(client.messages) == 4
    assert "figures not in the profile: ['45']" in client.messages[-1][-1]["content"]
    client = FakeClient([bad, {"x": 2}])
    ans, probs, n = ask_with_corrections(client, "sys", {}, lambda a: [] if a["x"] == 2 else ["defect"],
                                         purpose="t", ctx=Ctx, max_corrections=3)
    assert ans == {"x": 2} and n == 1


def test_ats_check_ignores_accents_and_hyphenation_but_finds_missing_bullets():
    """Case CV_ATS_TEXT: 'Dévelop-\\npement' in the PDF text matches the bullet; a missing bullet is reported."""
    text = "Prénom Nom\nDévelop-\npement d'un firmware bare-metal en C\n"
    assert ats_problems(text, ["Développement d'un **firmware bare-metal en C**"]) == []
    assert ats_problems(text, ["Accéléromètre MEMS capacitif"])


def fake_model(answer_for):
    def transport(url, headers, body, timeout):
        content = answer_for(body)
        return 200, {"choices": [{"message": {"content": json.dumps(content)}}],
                     "usage": {"prompt_tokens": 100, "completion_tokens": 50}}
    return transport


def test_full_package_with_a_model_that_invents_then_corrects():
    """Case: the model first adds '45 %' to the summary, is corrected once, the CV compiles on one page, the package
    and the 'ready' row exist, the calls are filed with their cost. Needs Tectonic (installed in ~/.local/bin)."""
    calls = []
    # SUMMARY_NO_REPEAT (2026-12-01): the summary introduces the CV lines, it does not copy them word for word
    summary_ok = ("Ingénieur diplômé spécialisé en données, à l'aise sur Python et SQL, cherchant un premier poste en "
                  "CDI. Pipeline d'ingestion Python / Airflow pour 2 millions de lignes par jour, puis 30 % de temps de "
                  "calcul en moins sur un rapport, en optimisant les requêtes SQL de ce rapport pour un premier poste.")

    def answer(body):
        calls.append(body)
        ids = re.findall(r'"id": "(prj_[a-z_]+)"', body["messages"][1]["content"])
        summary = summary_ok if len(calls) > 1 else summary_ok.replace("30 %", "45 %")
        return {"headline": "Ingénieur data junior", "tagline": "Python · SQL · Airflow", "summary": summary,
                "project_order": ids}

    with env_vars(FT_CLIENT_ID="id", FT_CLIENT_SECRET="s", DEEPSEEK_API_KEY="test-key"):
        desc = ("Vous construirez des pipelines Python, SQL et Airflow, calculés avec Spark, déployés sur Kubernetes. "
                "Une première expérience de 1 an est appréciée.")
        orch = make_orch(transport=FakeWeb(ft=[ft_offer(1, desc=desc)]))
        orch.run("daily")
        oid = sqlite3.connect(orch.db_path).execute("SELECT offer_id FROM offers").fetchone()[0]
        orch_ctx_transport = fake_model(answer)
        from app.agent import agent000_job_pilot as a0
        original = a0.Orchestrator._ctx

        def ctx_with_model(self, *a, **k):
            c = original(self, *a, **k)
            c.llm_transport = orch_ctx_transport
            return c
        a0.Orchestrator._ctx = ctx_with_model
        try:
            r = orch.run("application", params={"agent006": {"offer_id": oid}})
        finally:
            a0.Orchestrator._ctx = original
    if not engine(type("C", (), {"config": orch.config})()):
        assert r["status"] == "failed"          # no Tectonic: the failure is reported, never hidden
        return
    assert r["status"] == "succeeded", r["tasks_failed"]
    assert len(calls) == 2 and "45" in calls[1]["messages"][-1]["content"]
    folder = orch.runs_dir / r["run_id"] / f"application_{oid}"
    assert (folder / "cv.pdf").is_file() and (folder / "package.md").is_file()
    assert "45 %" not in (folder / "cv.txt").read_text(encoding="utf-8") and "30 %" in (folder / "cv.txt").read_text(encoding="utf-8").replace(" ", " ")
    # CV_OFFER_MATCH (request of the user 2026-11-23): 'spark' is in the profile but in no CV text → added by the
    # program in "Également"; 'kubernetes' is not in the profile → never added, only reported
    match = json.loads((folder / "checks.json").read_text(encoding="utf-8"))["offer_match"]
    assert match["added"] == ["spark"] and match["lacking"] == ["kubernetes"] and not match["omitted"], match
    assert {"python", "sql", "airflow", "spark"} <= set(match["present"]) and "Également" in (folder / "cv.txt").read_text(encoding="utf-8")
    assert match["coverage"] == 80 and "Kubernetes" not in (folder / "cv.txt").read_text(encoding="utf-8")
    assert "Correspondance du CV avec l'offre" in (folder / "package.md").read_text(encoding="utf-8")
    c = sqlite3.connect(orch.db_path)
    assert c.execute("SELECT status, cv_version FROM applications").fetchone() == ("ready", r["run_id"])
    calls.clear()
    a0.Orchestrator._ctx = ctx_with_model
    try:
        with env_vars(DEEPSEEK_API_KEY="test-key"):
            r2 = orch.run("application", params={"agent006": {"offer_id": oid}})
    finally:
        a0.Orchestrator._ctx = original
    # ONE_READY_PACKAGE_PER_OFFER: the second preparation replaces the first one still 'ready'
    assert c.execute("SELECT COUNT(*), MAX(cv_version) FROM applications").fetchone() == (1, r2["run_id"])
    assert c.execute("SELECT COUNT(*), SUM(estimated_cost IS NULL) FROM llm_calls WHERE run_id=?", (r["run_id"],)).fetchone()[0] == 2
    assert "test-key" not in str(c.execute("SELECT * FROM llm_calls").fetchall())


def test_web_application_file_route_is_confined_and_mark_sent_needs_csrf():
    """Case: only the package files of a recorded application are served; 'mark as sent' needs the token and changes
    the offer to 'applied' (nothing is sent by the program)."""
    from app.web.app import create_app
    with env_vars(FT_CLIENT_ID="id", FT_CLIENT_SECRET="s"):
        orch = make_orch(transport=FakeWeb(ft=[ft_offer(1)]))
        orch.run("daily")
    c = sqlite3.connect(orch.db_path)
    oid = c.execute("SELECT offer_id FROM offers").fetchone()[0]
    pkg = orch.runs_dir / "r1" / f"application_{oid}"
    pkg.mkdir(parents=True)
    (pkg / "package.md").write_text("# test", encoding="utf-8")
    (pkg / "cv.pdf").write_bytes(b"%PDF fake")
    with c:
        c.execute("INSERT INTO applications VALUES ('a_1', ?, 'ready', 'r1', 'x', 'france_travail', ?, 'r1', 'now', NULL)",
                  (oid, f"r1/application_{oid}"))
    app = create_app(orch, start=False)
    cl = app.test_client()
    assert cl.get("/applications/a_1/package.md").data == b"# test"
    # PACKAGE_FILE_NAME (user request 2026-12-01): the CV is saved under the candidate, company and job, not "cv.pdf"
    company, title = c.execute("SELECT company, title FROM offers").fetchone()
    from app.agent.common_text import download_name
    disp = cl.get("/applications/a_1/cv.pdf").headers["Content-Disposition"]
    assert disp.startswith("inline") and "cv.pdf" not in disp and download_name("cv.pdf", "", company, title) != "cv.pdf"
    assert cl.get("/applications/a_1/..%2F..%2Fjob_pilot.json").status_code == 404
    assert cl.get("/applications/a_2/package.md").status_code == 404
    assert cl.post("/applications/a_1/sent").status_code == 400
    tok = re.search(r'name="csrf" value="([^"]+)"', cl.get("/").data.decode()).group(1)
    cl.post("/applications/a_1/sent", data={"csrf": tok})
    assert c.execute("SELECT status FROM applications").fetchone()[0] == "sent"
    assert c.execute("SELECT status FROM offers WHERE offer_id=?", (oid,)).fetchone()[0] == "applied"


def test_downloaded_files_are_named_after_candidate_company_and_job():
    """User request 2026-12-01 (PACKAGE_FILE_NAME): "pourquoi le nom du fichier .pdf c'est cv et pas le formatage avec
    l'entreprise et le poste". Accents, H/F marks and legal forms are left out; the stored file keeps its name."""
    from app.agent.common_text import download_name
    assert download_name("cv.pdf", "Élise Durand", "ACME SAS", "Ingénieur Électronique Embarquée (H/F)") == \
        "CV_Elise-Durand_ACME_Ingenieur-Electronique-Embarquee.pdf"
    assert download_name("letter.pdf", "Élise Durand", "Thales", "FPGA / VHDL Engineer F/H") == \
        "Lettre_Elise-Durand_Thales_FPGA-VHDL-Engineer.pdf"
    assert download_name("cv.pdf", "", "", "") == "CV.pdf"
    assert download_name("package.md", "x", "y", "z") == "package.md"


def test_real_case_epsyl_every_defect_is_corrected_even_if_the_model_insists():
    """Real case 2026-12-01 (audit of the Epsyl package, user: « je ne veux plus que ça arrive »): a model that keeps
    copying the ad, claiming expertise, repeating a CV line in the summary, writing an English tagline item and
    forgetting the offer's city. After 3 re-sends the program corrects it itself (REPAIR_BY_PROGRAM): NO_OFFER_COPY,
    NO_OVERCLAIM, SUMMARY_NO_REPEAT, TAGLINE_CV_WORDS, CV_LOCATION_FOR_OFFER, LETTER_CONCRETE, LETTER_LOCATION; the
    subject line has no long dash; the CV text has no ligature; « coeur » is written « cœur »."""
    import tempfile
    from conftest import make_instance
    from app.agent.common_text import copied_phrases
    tmp = Path(tempfile.mkdtemp())
    inst = make_instance(tmp)
    prof = Path(inst["profile_path"])
    prof.write_text(prof.read_text(encoding="utf-8").replace('  city: "Paris"\n  email', '  city: "Paris"\n  mobility: "Mobilité France, '
                                             'dont Mulhouse"\n  email', 1), encoding="utf-8")
    ad = ("Nos équipes interviennent sur des projets à forte technicité, au coeur des enjeux de performance, de fiabilité "
          "et d'innovation. Vous construirez des pipelines Python, SQL et Airflow pour nos clients. Merci de joindre une "
          "lettre de motivation.")
    filler = ("Je souhaite rejoindre une équipe exigeante où je pourrai apprendre vite et livrer un travail soigné, "
              "documenté et testé. ")
    calls = []

    def answer(body):
        calls.append(body["messages"][0]["content"][:12])
        if body["messages"][0]["content"].startswith("You tailor"):
            ids = re.findall(r'"id": "(prj_[a-z_]+)"', body["messages"][1]["content"])
            return {"headline": "Ingénieur data junior", "tagline": "Python · Data pipelines · SQL", "project_order": ids,
                    "summary": "Ingénieur diplômé spécialisé en données, à l'aise sur Python et SQL, cherchant un premier "
                               "poste en CDI, avec Airflow. Conception d'un pipeline d'ingestion Python / Airflow traitant 2 "
                               "millions de lignes par jour. Cherchant un premier poste en CDI sur Python et SQL."}
        return {"paragraphs": [
            "Vos projets à forte technicité, au coeur des enjeux de performance, de fiabilité et d'innovation, me "
            "motivent. Je veux mettre mon expertise technique à votre service. " + filler * 4,
            "J'ai construit des pipelines en Python, SQL et Airflow pendant mon stage. " + filler * 4,
            "Je suis disponible rapidement pour un entretien. " + filler * 3]}
    with env_vars(FT_CLIENT_ID="id", FT_CLIENT_SECRET="secret-long-enough", DEEPSEEK_API_KEY="test-key-long"):
        orch = make_orch(tmp, transport=FakeWeb(ft=[ft_offer(1, city="64 - Pau", desc=ad)]), instance=inst)
        orch.run("daily")
        oid = sqlite3.connect(orch.db_path).execute("SELECT offer_id FROM offers").fetchone()[0]
        from app.agent import agent000_job_pilot as a0
        original = a0.Orchestrator._ctx

        def ctx_with_model(self, *a, **k):
            c = original(self, *a, **k)
            c.llm_transport = fake_model(answer)
            return c
        a0.Orchestrator._ctx = ctx_with_model
        try:
            r = orch.run("application", params={"agent006": {"offer_id": oid}})
        finally:
            a0.Orchestrator._ctx = original
    if not engine(type("C", (), {"config": orch.config})()):
        return
    folder = orch.runs_dir / r["run_id"] / f"application_{oid}"
    assert calls.count("You tailor t") == 4 and calls.count("You write th") == 4     # 1 call + 3 re-sends each
    cv = (folder / "cv.txt").read_text(encoding="utf-8")
    letter = (folder / "letter.txt").read_text(encoding="utf-8")
    assert "Mulhouse" not in cv and "Mobilité France" in cv                     # CV_LOCATION_FOR_OFFER
    assert "Data pipelines" not in cv                                          # TAGLINE_CV_WORDS
    assert not copied_phrases(letter, ad, 6) and "expertise" not in letter      # NO_OFFER_COPY, NO_OVERCLAIM
    assert "Pau" in letter and ("2 millions" in letter or "30 %" in letter)    # LETTER_LOCATION, LETTER_CONCRETE
    assert "coeur" not in letter
    assert cv.count("pipeline d'ingestion Python / Airflow traitant 2 millions") <= 1   # SUMMARY_NO_REPEAT
    assert not any("\ufb00" <= ch <= "\ufb06" for ch in cv)                     # ATS_NO_LIGATURE
    tex_src = (folder / "letter.tex").read_text(encoding="utf-8")
    assert "candidature au poste" in tex_src and "H/F" not in tex_src and "—" not in tex_src.split("\\begin{document}")[1]
    assert "Pau" in tex_src.split("\\begin{document}")[1].split("Objet")[0]      # the company's city in the address
    checks = {o["check"] for o in json.loads((folder / "checks.json").read_text(encoding="utf-8"))["outcomes"] if o["outcome"] == "corrected"}
    assert {"CV_LOCATION_FOR_OFFER", "LETTER_CONCRETE"} <= checks, checks


def test_text_helpers_of_the_epsyl_audit():
    """Unit cases of the 2026-12-01 audit: copy detection, œ, city of an offer, mobility, salary known without minimum."""
    from app.agent.common_text import copied_phrases, bold_term, cv_wording
    from app.agent.common_llm import french_typo
    from app.agent.agent006_application_builder import offer_city, mobility_for_offer
    assert copied_phrases("Vos projets sont au coeur des enjeux techniques", "au coeur des enjeux de performance", 6) == []
    assert copied_phrases("au coeur des enjeux de performance de fiabilite", "au coeur des enjeux de performance, de "
                          "fiabilité", 6) == ["au coeur des enjeux de performance de fiabilite"]
    assert french_typo("Au coeur du noeud, Coeur") == "Au cœur du nœud, Cœur" and french_typo("poete") == "poete"
    assert offer_city("64 - Pau") == "Pau" and offer_city("Toulouse, Occitanie") == "Toulouse"
    assert mobility_for_offer("Mobilité France, dont Mulhouse", "Pau") == ("Mobilité France", True)
    assert mobility_for_offer("Mobilité France, dont Mulhouse", "Mulhouse") == ("Mobilité France, dont Mulhouse", False)
    assert cv_wording("tests on target", "Essais sur cible, analyse", ["tests on target", "essais sur cible"]) == "Essais sur cible"
    assert bold_term("Intégration des chaînes vidéo", "chaines video") == "Intégration des **chaînes vidéo**"


def test_model_texts_have_no_english_long_dash():
    """User request 2026-11-21 (check NO_EM_DASH): 'les tirets anglais là non'. The model answer is cleaned by the
    program in every string of the JSON, lists included."""
    from app.agent.agent006_application_builder import no_em_dash
    ans = no_em_dash({"summary": "Ingénieur FPGA — VHDL et C", "steps": ["J1–J2", "Banc — mesures"]})
    assert ans == {"summary": "Ingénieur FPGA, VHDL et C", "steps": ["J1-J2", "Banc, mesures"]}
    assert "—" not in json.dumps(ans, ensure_ascii=False)


def test_section_is_projets_and_personal_projects_are_labelled():
    """User request 2026-11-22 (check PROJECT_KIND_LABEL): section 'Projets' (not 'Projets académiques
    sélectionnés'); a personal project shows 'Personnel' right after its title, an academic one shows nothing."""
    import tempfile
    from conftest import make_instance
    tmp = Path(tempfile.mkdtemp())
    inst = make_instance(tmp)
    prof = Path(inst["profile_path"])
    prof.write_text(prof.read_text(encoding="utf-8").replace("    name: \"Tableau de bord de qualité de l'air\"",
                                             "    name: \"Tableau de bord de qualité de l'air\"\n    kind: personal"), encoding="utf-8")

    def answer(body):
        ids = re.findall(r'"id": "(prj_[a-z_]+)"', body["messages"][1]["content"])
        return {"headline": "Ingénieur data junior", "tagline": "Python · SQL", "project_order": ids,
                "summary": "Ingénieur diplômé spécialisé en données, à l'aise sur Python et SQL, cherchant un premier "
                           "poste en CDI. Conception d'un pipeline d'ingestion Python / Airflow traitant 2 millions de "
                           "lignes par jour et réduction de 30 % du temps de calcul d'un rapport en optimisant les "
                           "requêtes SQL."}
    with env_vars(FT_CLIENT_ID="id", FT_CLIENT_SECRET="secret-long-enough", DEEPSEEK_API_KEY="test-key-long"):
        orch = make_orch(tmp, transport=FakeWeb(ft=[ft_offer(1)]), instance=inst)
        orch.run("daily")
        oid = sqlite3.connect(orch.db_path).execute("SELECT offer_id FROM offers").fetchone()[0]
        from app.agent import agent000_job_pilot as a0
        original = a0.Orchestrator._ctx

        def ctx_with_model(self, *a, **k):
            c = original(self, *a, **k)
            c.llm_transport = fake_model(answer)
            return c
        a0.Orchestrator._ctx = ctx_with_model
        try:
            r = orch.run("application", params={"agent006": {"offer_id": oid}, "agent005": {"offer_id": oid}})
        finally:
            a0.Orchestrator._ctx = original
    if not engine(type("C", (), {"config": orch.config})()):
        return
    tex_src = (orch.runs_dir / r["run_id"] / f"application_{oid}" / "cv.tex").read_text(encoding="utf-8")
    assert r"\section{Projets}" in tex_src and "académiques" not in tex_src
    assert r"\project{Tableau de bord de qualité de l'air}{}{Personnel}" in tex_src
    text = (orch.runs_dir / r["run_id"] / f"application_{oid}" / "cv.txt").read_text(encoding="utf-8")
    assert re.search(r"Tableau de bord de qualité de l.air\s+Personnel", text)


def test_cv_offer_match_is_computed_on_the_cv_text():
    """Case (check CV_OFFER_MATCH): coverage over the asked skills, omitted = in the profile but not in the CV text,
    lacking = not in the profile; aliases count; the offer title's domain word is looked for in the headline."""
    lexicon = {"python": ["python"], "vhdl": ["vhdl"], "verilog": ["verilog"], "git": ["git"]}
    m = cv_offer_match("Ingénieur FPGA junior\nVHDL, Python", {"python", "vhdl", "verilog", "git"}, {"python", "vhdl", "git"},
                       lexicon, {}, "Ingénieur FPGA (H/F)", "Ingénieur FPGA junior")
    assert (m["present"], m["omitted"], m["lacking"], m["coverage"]) == (["python", "vhdl"], ["git"], ["verilog"], 50)
    assert m["title_in_headline"] == ["fpga"] and m["coverage_reachable"] == 67
    m = cv_offer_match("", set(), set(), {}, {}, "Electronics Integration Engineer", "Ingénieur électronique et systèmes embarqués")
    assert m["title_in_headline"] == ["electronic"] and m["coverage"] == 100


def test_a_summary_one_word_too_long_never_throws_the_cv_away():
    """Real case 2026-12-27 (EDF, edge AI): 76 words for 75 at most, and the CV went back to the general summary with the
    projects in the wrong order. A long summary is taken; an invented figure takes only its own sentence away."""
    from app.agent import agent000_job_pilot as a0
    long_ok = ("Ingénieur diplômé spécialisé en données, à l'aise sur Python et SQL, cherchant un premier poste en CDI. Pipeline "
               "d'ingestion Python / Airflow pour 2 millions de lignes par jour, puis 30 % de temps de calcul en moins sur un "
               "rapport, en optimisant les requêtes SQL de ce rapport pour un premier poste. ") + \
              "Ingénieur diplômé en données, à l'aise sur Python, SQL et Airflow, cherchant un premier poste en données, en CDI, dans une équipe de données."
    assert 75 < len(long_ok.split()) <= 90
    for summary in (long_ok, long_ok.replace("30 %", "45 %")):
        wanted = []

        def answer(body):
            ids = re.findall(r'"id": "(prj_[a-z_]+)"', body["messages"][1]["content"])
            wanted[:] = ids[::-1]
            return {"headline": "Ingénieur data junior", "tagline": "Python · SQL · Airflow", "summary": summary, "project_order": wanted}
        with env_vars(FT_CLIENT_ID="id", FT_CLIENT_SECRET="s", DEEPSEEK_API_KEY="test-key"):
            tmp = Path(tempfile.mkdtemp())
            (tmp / "profile.yaml").write_text(EXAMPLE_PROFILE.read_text(encoding="utf-8").replace(
                "\nskills:\n", """
  - id: prj_stock
    name: "Suivi des stocks d'un entrepôt"
    start: "2023-01"
    end: "2023-03"
    bullets:
      - id: prj_stock_b1
        variants: ["Import quotidien de fichiers et rapport des écarts"]
        skills: [docker]
        figures: []

skills:
""", 1), encoding="utf-8")
            orch = make_orch(tmp, transport=FakeWeb(ft=[ft_offer(1, desc="Vous construirez des pipelines Python, SQL et Airflow. Une "
                                                                   "première expérience de 1 an est appréciée.")]))
            orch.run("daily")
            oid = sqlite3.connect(orch.db_path).execute("SELECT offer_id FROM offers").fetchone()[0]
            original = a0.Orchestrator._ctx

            def ctx_with_model(self, *a, **k):
                c = original(self, *a, **k)
                c.llm_transport = fake_model(answer)
                return c
            a0.Orchestrator._ctx = ctx_with_model
            try:
                r = orch.run("application", params={"agent006": {"offer_id": oid}})
            finally:
                a0.Orchestrator._ctx = original
        if not engine(type("C", (), {"config": orch.config})()):
            return
        assert r["status"] == "succeeded", r["tasks_failed"]
        folder = orch.runs_dir / r["run_id"] / f"application_{oid}"
        text = re.sub(r"\s+", " ", (folder / "cv.txt").read_text(encoding="utf-8"))
        assert "cherchant un premier poste en données" in text and "45 %" not in text
        names = {p["id"]: p["name"] for p in load_profile(tmp / "profile.yaml")["projects"]}
        shown = [text.find(names[i][:15]) for i in wanted]          # the PDF writes « ’ »
        assert len(wanted) == 2 and -1 not in shown and shown == sorted(shown), (wanted, shown)


def test_one_defect_never_takes_the_whole_adapted_text_away():
    """Audit 2026-12-27: 7 CVs of 26 went back to the general summary for one word. Neutral words and words of the same family
    pass, a claimed quality still does not; one bad sentence leaves alone; the order of projects survives a wrong id."""
    from app.agent import SCHEMAS_DIR
    from app.agent.agent006_application_builder import full_order, rebuilt_summary
    neutral = json.loads((SCHEMAS_DIR / "words.json").read_text(encoding="utf-8"))["neutral_words"]["words"]
    text = "Mes compétences comprennent l'habitude d'accompagner l'intégration"
    assert novel_words(text, "intégrer des cartes", neutral) == []
    assert novel_words("avec un souci de robustesse et de maintenabilité", CORPUS, neutral) == ["maintenabilite", "robustesse"]
    own = "Ingénieur diplômé en électronique embarquée. Mes projets de cartes me permettent de contribuer aux essais de systèmes."
    good = "Mon stage en vision embarquée m'a fait déployer des réseaux de neurones quantifiés sur un NPU, du modèle Python à la carte."
    out, n = rebuilt_summary("Expert reconnu du domaine. " + good, own, lambda x: "Expert" in x)
    assert n == 1 and good in out and "Expert" not in out and out.startswith("Ingénieur diplômé")
    assert "J'ai codé" in rebuilt_summary("Expert reconnu. J'ai aussi codé en C sur une carte de mesure.", own, lambda x: "Expert" in x)[0]
    assert rebuilt_summary("Expert reconnu.", own, lambda x: True) == (own, 0)
    assert rebuilt_summary("mot " * 120, own, lambda x: False) == (own, 0)          # one endless sentence
    assert full_order(["b", "x", "b", 3], ["a", "b", "c"]) == ["b", "a", "c"] and full_order(5, ["a"]) == ["a"]
    assert full_order(["2", 1], [1, 2]) == [2, 1]


def test_a_hopeless_model_answer_still_gives_a_true_cv_and_letter():
    """Same audit, the worst answers a model can give (missing keys, two paragraphs, invented figure and technology, copied
    offer): a CV and a letter come out every time, without anything invented."""
    from app.agent import agent000_job_pilot as a0
    desc = ("Vous construirez des pipelines Python, SQL et Airflow pour toutes les équipes de la société. Une lettre de motivation est "
            "demandée. Une première expérience de 1 an est appréciée.")
    for head, letter in (({"headline": "x"}, {"paragraphs": ["Expert Kubernetes, 77 % de gains."]}),
                         ({"headline": "Expert Kubernetes senior", "tagline": "Kubernetes", "summary": "77 % de gains sur Kubernetes.",
                           "project_order": 5}, {"text": "?"}),
                         ({"headline": "Ingénieur data", "tagline": "Python", "summary": desc, "project_order": {}},
                          {"paragraphs": [desc, "Python " * 5, "77 %", "Bien à vous."]})):
        def answer(body):
            return letter if "cover letter" in body["messages"][0]["content"] else head
        with env_vars(FT_CLIENT_ID="id", FT_CLIENT_SECRET="s", DEEPSEEK_API_KEY="test-key"):
            orch = make_orch(transport=FakeWeb(ft=[ft_offer(1, desc=desc)]))
            orch.run("daily")
            oid = sqlite3.connect(orch.db_path).execute("SELECT offer_id FROM offers").fetchone()[0]
            original = a0.Orchestrator._ctx

            def ctx_with_model(self, *a, **k):
                c = original(self, *a, **k)
                c.llm_transport = fake_model(answer)
                return c
            a0.Orchestrator._ctx = ctx_with_model
            try:
                r = orch.run("application", params={"agent006": {"offer_id": oid}})
            finally:
                a0.Orchestrator._ctx = original
        if not engine(type("C", (), {"config": orch.config})()):
            return
        folder = orch.runs_dir / r["run_id"] / f"application_{oid}"
        assert (folder / "cv.pdf").is_file() and (folder / "letter.pdf").is_file(), (folder / "checks.json").read_text(encoding="utf-8")
        said = (folder / "cv.txt").read_text(encoding="utf-8") + (folder / "letter.txt").read_text(encoding="utf-8")
        assert "77" not in said and "Kubernetes" not in said and "Expert" not in said


def test_a_project_is_never_told_as_an_internship():
    """Real case 2026-12-27 (Montpellier): Cadence and I2C, of school projects, placed in the internships by the summary."""
    from app.agent.agent006_application_builder import moved_facts
    lex = {"cadence": ["cadence"], "uart": ["uart"], "i2c": ["i2c"]}
    exp = [{"role": "Stagiaire", "bullets": [{"variants": ["Réception **UART** en C"], "skills": ["uart"]}]}]
    assert moved_facts("Mes stages m'ont permis d'utiliser UART, I2C et Cadence.", exp, lex) == ["cadence", "i2c"]
    assert moved_facts("En stage, réception UART. Un projet sous Cadence.", exp, lex) == []
    assert moved_facts("Mes stages et mes projets : UART et Cadence.", exp, lex) == []
    # review 2026-12-27: the internship asked for, and the English « stage », are not an internship done
    for ok in ("Je recherche un stage sous Cadence.", "Ma candidature pour le stage Cadence.", "I designed a two-stage I2C pipeline.",
               "Je souhaite, en stage, progresser sous Cadence."):
        assert moved_facts(ok, exp, lex) == [], ok
    assert moved_facts("During my internship I used Cadence.", exp, lex) == ["cadence"]


def test_the_proof_of_a_skill_is_a_work_that_shows_it():
    """Real case 2026-12-27 (letter for a vision offer): C++ « proved » by a firmware written in C."""
    from app.agent.agent006_application_builder import items_of, wrong_proofs
    prof = {"experiences": [{"role": "Intern", "bullets": [{"variants": ["Bare-metal firmware in C on Arduino for a stepper motor"], "skills": ["c"]}]}],
            "projects": [{"name": "Viewer", "bullets": [{"variants": ["Qt server for a USB accelerometer"], "skills": ["c++"]}]}]}
    lex = {"c++": ["c++"], "c": ["c"]}
    from app.agent.agent006_application_builder import wrong_employers
    mine = [{"company": "BNBxTech"}, {"company": "DEIST LAB, Université de Parme"}]
    assert wrong_employers("Lors de mon stage chez NXP, puis de mon stage en vision chez BNBxTech.", mine) == ["NXP"]
    assert wrong_employers("I am applying for the internship at Thales. Candidature au stage proposé chez Thales.", mine) == []
    bad = "For C++, I developed bare-metal firmware on Arduino for a stepper motor."
    assert [k for _x, k, _n in wrong_proofs(bad, items_of(prof), lex)] == ["c++"]
    assert wrong_proofs("For C++, I wrote a Qt server for a USB accelerometer viewer.", items_of(prof), lex) == []


def test_an_internship_offer_gets_its_letter_and_your_own_summary_is_never_judged():
    """Review 2026-12-27: « à la recherche d'un stage » in your own summary refused the repaired header, and a letter ending on
    « disponible pour un stage » was lost once your CV lines were added before it."""
    from app.agent import agent000_job_pilot as a0
    desc = "Stage de six mois : pipelines Python, SQL et Airflow. Une lettre de motivation est demandée."

    def answer(body):
        if "cover letter" in body["messages"][0]["content"]:
            return {"paragraphs": ["Je vous adresse ma candidature pour le stage proposé chez Acme.", "J'ai gagné 77 %.",
                                   "Je suis disponible pour un stage à partir de mars."]}
        return {"headline": "Ingénieur data", "tagline": "Python", "summary": "J'ai gagné 77 %.", "project_order": []}
    with env_vars(FT_CLIENT_ID="id", FT_CLIENT_SECRET="s", DEEPSEEK_API_KEY="test-key"):
        tmp = Path(tempfile.mkdtemp())
        text = EXAMPLE_PROFILE.read_text(encoding="utf-8")
        own = load_profile(EXAMPLE_PROFILE)["summary_variants"][0]
        assert own.split(".")[0] in text
        (tmp / "profile.yaml").write_text(text.replace(own.split(".")[0], "En stage Kubernetes responsable de données", 1), encoding="utf-8")
        orch = make_orch(tmp, transport=FakeWeb(ft=[ft_offer(1, desc=desc)]))
        orch.run("daily")
        oid = sqlite3.connect(orch.db_path).execute("SELECT offer_id FROM offers").fetchone()[0]
        original = a0.Orchestrator._ctx

        def ctx_with_model(self, *a, **k):
            c = original(self, *a, **k)
            c.llm_transport = fake_model(answer)
            return c
        a0.Orchestrator._ctx = ctx_with_model
        try:
            r = orch.run("application", params={"agent006": {"offer_id": oid}})
        finally:
            a0.Orchestrator._ctx = original
    if not engine(type("C", (), {"config": orch.config})()):
        return
    folder = orch.runs_dir / r["run_id"] / f"application_{oid}"
    letter = (folder / "letter.txt").read_text(encoding="utf-8")
    assert "stage proposé chez Acme" in letter and "à partir de mars" in letter and "77" not in letter
    assert "n'a pas répondu" not in (folder / "package.md").read_text(encoding="utf-8")
    assert "Ingénieur data" in (folder / "cv.txt").read_text(encoding="utf-8")


def test_every_sign_of_a_profile_is_drawn_in_the_pdf():
    """Audit 2026-12-27, English CV: « ≈ 200 Hz » was an empty box (the CV font has no ≈)."""
    from app.agent.agent006_application_builder import MATH_SIGNS, compile_tex, pdf_text
    assert tex("**≈ 200 Hz**") == r"\textbf{\ensuremath{\approx} 200 Hz}"
    ctx = type("C", (), {"config": make_orch().config})()
    if not engine(ctx):
        return
    folder = Path(tempfile.mkdtemp())
    head = (Path(__file__).parents[1] / "assets" / "cv_template.tex").read_text(encoding="utf-8")
    font = head[head.index(r"\setmainfont"):head.index(r"\usepackage[\VAR{L.babel}]")]
    (folder / "x.tex").write_text(r"\documentclass{article}\usepackage{fontspec}" + font + r"\begin{document}" + "\n\n".join(
        f"a{tex(c)}b" for c in [*MATH_SIGNS, "œ", "é", "—", "–", "…", "’", "€", "°", "µ", "×", "±", "²", "·", "•"]) + r"\end{document}", encoding="utf-8")
    ok, log = compile_tex(ctx, folder, "x")
    assert ok, log
    text = pdf_text(folder / "x.pdf")
    assert "\ufffd" not in text and "ab" not in text.replace("\n", " "), text


if __name__ == "__main__":
    run_main(globals())
