"""agent004 — score as a weighted sum, met / missing skills, eliminations with their reasons."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from conftest import EXAMPLE_INSTANCE, SCHEMAS, run_main  # noqa: E402

from app.agent import contains_term, fold  # noqa: E402
from app.agent.agent004_offer_scorer import score_offer  # noqa: E402
from app.agent.supervision import ClosingConnection  # noqa: E402

W = SCHEMAS["words"]
SCORING = SCHEMAS["settings"]["defaults"]["scoring"]
W1 = {**SCORING, "weights_version": "w1",            # the weights before CV_FIT (2026-12-08), for the component tests
      "weights": {"skills": 0.4, "level": 0.2, "title": 0.15, "location": 0.1, "salary": 0.1, "sector": 0.05}}
CRIT = EXAMPLE_INSTANCE["criteria"]
PROFILE = {"skills": {"python": "core", "sql": "core", "airflow": "working", "docker": "working", "spark": "notions"},
           "aliases": {}}
TERMS = {"title": ["data engineer", "analytics engineer"], "keyword": [], "core_skill": ["python", "sql"],
         "exclusion": ["sector:defense:armement", "keyword:commercial terrain", "contract:stage"]}


def offer(**kw):
    o = {"title": "Data Engineer", "description": "Python, SQL, Airflow et Kubernetes.", "location": "Paris 11e",
         "contract": "CDI", "salary_min": 42000.0, "salary_max": 48000.0}
    o.update(kw)
    return o


def test_score_is_the_weighted_sum_of_the_components():
    """Case: 3 of 4 skills met (python core 1 + sql core 1 + airflow working 0.8 = 2.8/4 = 0.7), keep, role title,
    Paris, salary ok, no sector → 100 x (0.4x0.7 + 0.2 + 0.15 + 0.1 + 0.1 + 0.05) = 88.0."""
    s = score_offer(offer(), "keep", TERMS, PROFILE, CRIT, W, W1)
    assert s["components"]["values"]["skills"] == 0.7
    assert s["score"] == 88.0 and not s["eliminated"]
    assert [m["skill"] for m in s["matched"]] == ["airflow", "python", "sql"] and s["missing"] == ["kubernetes"]


def test_unknown_salary_and_location_are_neutral_not_guessed():
    """Case: no salary, location 'France': both 0.5 (settings.scoring.unknown_salary_value)."""
    s = score_offer(offer(salary_min=None, salary_max=None, location="France"), "keep", TERMS, PROFILE, CRIT, W, SCORING)
    assert s["components"]["values"]["salary"] == 0.5 and s["components"]["values"]["location"] == 0.5
    assert not s["eliminated"]


def test_known_salary_without_your_minimum_is_shown_not_called_unknown():
    """Real case 2026-12-01 (SALARY_KNOWN_NO_MINIMUM): Epsyl offered 35 000 to 50 000 € and the package said
    « Salaire non communiqué » because no minimum is set. Now the salary is shown and counts as suitable."""
    crit = {k: v for k, v in CRIT.items() if k != "salary_min_eur"}
    s = score_offer(offer(salary_min=35000.0, salary_max=50000.0), "keep", TERMS, PROFILE, crit, W, SCORING)
    assert s["components"]["notes"]["salary"] == "35 000 à 50 000 € par an"
    assert s["components"]["values"]["salary"] == 1.0


def test_eliminations_keep_their_reasons():
    """Case: salary 30k < 38k min; Lyon outside the areas; 'armement' (avoided sector); internship contract;
    'commercial terrain'; experience rejected — each one named."""
    s = score_offer(offer(salary_max=30000.0, salary_min=28000.0, location="Lyon", contract="STAGE",
                          description="Python pour l'armement, avec du commercial terrain."),
                    "reject", TERMS, PROFILE, CRIT, W, SCORING)
    assert set(s["elimination_reasons"]) == {"SALARY_BELOW_MIN", "LOCATION_OUTSIDE", "AVOIDED_SECTOR",
                                             "CONTRACT_EXCLUDED", "EXCLUDED_KEYWORD", "EXPERIENCE_REJECTED"}
    assert s["components"]["values"]["sector"] == 0.0


def test_full_remote_counts_as_in_zone():
    """Case: 'Full remote' offer based in Lyon, remote_ok true → location 1, not eliminated."""
    s = score_offer(offer(location="Lyon", description="Python, SQL. Poste en full remote."), "keep", TERMS, PROFILE,
                    CRIT, W, SCORING)
    assert s["components"]["values"]["location"] == 1.0 and not s["eliminated"]


def test_short_skill_names_do_not_match_inside_words():
    """Case: 'c' must not match 'c'est' or 'c++'; 'r' not 'r&d'; 'git' matches 'git'."""
    t = fold("C'est un poste C++ en R&D, Git obligatoire.")
    assert contains_term(t, "c++") and contains_term(t, "git")
    assert not contains_term(t, "c") and not contains_term(t, "langage c") and not contains_term(t, "go")


def test_mobility_france_accepts_france_and_refuses_abroad():
    """Case: a CV saying 'Mobilité France' and the rule 2026-11-23 'mobile dans toute la France' (check
    MOBILITY_FRANCE): Toulouse 1.0 like Paris (zone), 'New York, USA' eliminated."""
    crit = dict(CRIT, mobility_france=True)
    assert score_offer(offer(location="31 - Toulouse"), "keep", TERMS, PROFILE, crit, W, SCORING)["components"]["values"]["location"] == 1.0
    assert score_offer(offer(location="Paris 11e"), "keep", TERMS, PROFILE, crit, W, SCORING)["components"]["values"]["location"] == 1.0
    s = score_offer(offer(location="New York, USA"), "keep", TERMS, PROFILE, crit, W, SCORING)
    assert "LOCATION_OUTSIDE" in s["elimination_reasons"]


def test_a_technology_written_in_the_profile_is_known():
    """Incident 2026-11-21 (check SKILL_FROM_PROFILE_TEXT): 'linux' counted missing although the CV says 'Linux
    embarqué'; agent001 now lists the lexicon technologies written in the profile."""
    prof = dict(PROFILE, skills_written=["linux"])
    s = score_offer(offer(description="Python, SQL sous Linux."), "keep", TERMS, prof, CRIT, W, SCORING)
    assert "linux" not in s["missing"] and {"skill": "linux", "level": "working"} in s["matched"]


def test_a_place_counts_as_france_only_when_recognised():
    """Real case 2026-11-23 (check FRANCE_POSITIVE): an Arbeitnow offer in 'Hamburg' scored 1.0 'France' because only
    foreign places were listed. Now: unknown place outside a French-only source → outside; France Travail places,
    département numbers and known French cities → France."""
    crit = dict(CRIT, mobility_france=True)
    loc = lambda **k: score_offer(offer(**k), "keep", TERMS, PROFILE, crit, W, SCORING)
    assert "LOCATION_OUTSIDE" in loc(location="Hamburg", source_id="arbeitnow")["elimination_reasons"]
    assert loc(location="Aubervilliers", source_id="france_travail_web")["components"]["values"]["location"] == 1.0
    assert loc(location="Bordeaux, France", source_id="arbeitnow")["components"]["values"]["location"] == 1.0
    assert loc(location="Grenoble", source_id="lever")["components"]["values"]["location"] == 1.0


def test_a_skill_accepted_instead_of_yours_is_not_missing():
    """Real case 2026-11-23 (check SKILL_ALTERNATIVES): « VHDL et/ou Verilog » with VHDL in your profile: Verilog is
    not missing and the note says why; « VHDL, Verilog » (both asked) keeps Verilog missing."""
    words = dict(W, skill_lexicon={**W["skill_lexicon"], "vhdl": ["vhdl"], "verilog": ["verilog"]},
                 skill_alternative_groups={"groups": [["vhdl", "verilog"]]})
    prof = dict(PROFILE, skills={**PROFILE["skills"], "vhdl": "core"})
    s = score_offer(offer(description="Conception en VHDL et/ou Verilog."), "keep", TERMS, prof, CRIT, words, SCORING)
    assert "verilog" not in s["missing"] and "vhdl accepté à la place de verilog" in s["components"]["notes"]["skills"]
    s = score_offer(offer(description="Conception en VHDL, Verilog."), "keep", TERMS, prof, CRIT, words, SCORING)
    assert "verilog" in s["missing"]


# =========================================================================== CV_FIT (2026-12-08)
# Real case: Epsyl « Ingénieur Électronique Embarquée » scored 95 here, « Peu compatible » on HelloWork's CV review.
EPSYL = {"offer_id": "o_epsyl", "title": "Ingénieur Électronique Embarquée H/F", "company": "Epsyl",
         "location": "64 - Pau", "contract": "CDI", "salary_min": 35000.0, "salary_max": 50000.0,
         "description": ("Nous recherchons un(e) Ingénieur(e) expérimenté(e) en Électronique et Systèmes Embarqués capable "
                         "d'apporter son expertise technique et d'accompagner les équipes sur des projets complexes.\n"
                         "- Analyser les besoins et définir les architectures électroniques et embarquées adaptées.\n"
                         "- Réaliser les études de faisabilité et les choix techniques.\n"
                         "- Définir les stratégies de test, d'intégration et de qualification.\n"
                         "- Accompagner les équipes, partager les bonnes pratiques et contribuer à l'amélioration continue.\n"
                         "PROFIL : vous justifiez d'une expérience significative en conception de systèmes électroniques.\n"
                         "Vous maîtrisez la conception électronique numérique, le développement FPGA (VHDL) et les "
                         "environnements embarqués (C/C++).\nVous avez une bonne connaissance des architectures SoC et des "
                         "systèmes vidéo embarqué.\nVous êtes aussi à l'aise en autonomie qu'avec une équipe.\n"
                         "Expérience demandée : 1 An(s)")}
FPGA_PROFILE = {"skills": {"fpga": "core", "vhdl": "core", "c": "core", "c++": "core", "soc": "working",
                           "embedded video": "working"}, "aliases": {}}
LINES = {"E1": "Stage", "E1.1": "vidéo", "E1.3": "C/C++", "P1": "FPGA", "P1.1": "VHDL Nios II Avalon", "C1": "VHDL"}


def req(quote, match, importance="obligatoire", cv=("P1",), category="technique"):
    return {"quote": quote, "label": quote[:30], "category": category, "importance": importance, "match": match,
            "cv": list(cv) if match != "non" else [], "why": "."}


EPSYL_FIT = {"candidate_years": 0.8, "seniority": {"level": "confirme", "quote": "Ingénieur(e) expérimenté(e)"},
             "requirements": [
                 req("le développement FPGA (VHDL)", "oui"),
                 req("environnements embarqués (C/C++)", "oui", cv=("E1.3",)),
                 req("bonne connaissance des architectures SoC", "oui"),
                 req("systèmes vidéo embarqué", "partiel", cv=("E1.1",)),
                 req("la conception électronique numérique", "partiel"),
                 req("expérience significative en conception de systèmes électroniques", "non", category="experience"),
                 req("définir les architectures électroniques et embarquées adaptées", "non", category="mission"),
                 req("Réaliser les études de faisabilité", "non", category="mission"),
                 req("Définir les stratégies de test, d'intégration et de qualification", "partiel", cv=("E1",),
                     category="mission"),
                 req("Accompagner les équipes, partager les bonnes pratiques", "non", category="mission"),
                 req("à l'aise en autonomie qu'avec une équipe", "partiel", "souhaite", cv=("E1",),
                     category="savoir_etre")]}


def test_real_case_epsyl_is_no_longer_95():
    """CV_FIT: the same offer, read requirement by requirement: 3 met, 4 partly, 4 missing, a confirmed profile asked
    while you count 0.8 year → well under 55, label « Peu compatible » like HelloWork. Before (w1): 86.7 to 95."""
    crit = {**CRIT, "mobility_france": True}                 # your rule: mobile in all France
    s = score_offer(EPSYL, "keep", TERMS, FPGA_PROFILE, crit, W, SCORING, fit=EPSYL_FIT)
    assert s["components"]["fit_source"] == "lecture"
    # (3x2 + 0.5x2x3 + 0.5x1) / (10x2 + 1) = 9.5/21 = 0.4524; x 0.85 (confirmed asked) = 0.3845
    assert s["components"]["values"]["fit"] == 0.3845 and s["score"] == 38.5
    assert s["components"]["label"] == "Peu compatible"
    assert "profil confirmé demandé" in s["components"]["notes"]["fit"]
    assert not s["eliminated"]


def test_before_reading_one_skill_of_one_is_not_a_perfect_score():
    """FIT_ESTIMATE: real case 2026-12-08, « Ingénieur Systèmes Embarqués » scored 95 because only « C » was detected
    (1 of 1). Before the offer is read, few detected skills say little: (1 + 0.4x3) / (1 + 3) = 0.55."""
    o = offer(title="Ingénieur Systèmes Embarqués", description="Développement en langage C sur cible.")
    s = score_offer(o, "keep", TERMS, {"skills": {"c": "core"}, "aliases": {}}, CRIT, W, SCORING)
    assert s["components"]["fit_source"] == "estimation" and s["score"] == 55.0
    # nothing detected: the prior, never a free 50 + location + sector
    s0 = score_offer(offer(description="Rien de technique."), "review", TERMS, PROFILE, CRIT, W, SCORING)
    assert s0["score"] == 34.0           # 0.4 x 0.85 (experience to check)


def test_preferences_stay_eliminatory_but_add_no_points():
    """w2: location, salary, sector add nothing; they still eliminate with their reason."""
    s = score_offer(offer(location="Lyon"), "keep", TERMS, PROFILE, CRIT, W, SCORING, fit=EPSYL_FIT)
    assert s["eliminated"] and "LOCATION_OUTSIDE" in s["elimination_reasons"]
    a = score_offer(offer(salary_min=None, salary_max=None), "keep", TERMS, PROFILE, CRIT, W, SCORING, fit=EPSYL_FIT)
    b = score_offer(offer(), "keep", TERMS, PROFILE, CRIT, W, SCORING, fit=EPSYL_FIT)
    assert a["score"] == b["score"]


def test_a_reading_is_checked_and_repaired_by_the_program():
    """The model's quotes must be in the offer, its CV ids in the CV; yes without a CV line becomes no."""
    from app.agent.common_fit import fit_problems, repair_fit
    ans = {"seniority": {"level": "confirme", "quote": ""}, "requirements": [
        req("le développement FPGA (VHDL)", "oui"),
        req("maîtrise de Kubernetes", "non"),                        # not in the offer
        req("Réaliser les études de faisabilité", "oui", cv=()),      # yes without proof
        req("environnements embarqués (C/C++)", "oui", cv=("X9",)),   # unknown CV line
        req("systèmes vidéo embarqué", "partiel", cv=("E1.1",))]}
    probs = fit_problems(ans, EPSYL, LINES)
    assert any("Kubernetes" in p for p in probs) and any("X9" in p for p in probs)
    assert any("needs the ids" in p for p in probs)
    fixed = repair_fit(ans, EPSYL, LINES)
    by = {r["quote"]: r for r in fixed["requirements"]}
    assert "maîtrise de Kubernetes" not in by
    assert by["Réaliser les études de faisabilité"]["match"] == "non"
    assert by["environnements embarqués (C/C++)"]["match"] == "non" and by["environnements embarqués (C/C++)"]["cv"] == []
    assert by["le développement FPGA (VHDL)"]["match"] == "oui"


def test_a_quote_with_the_oe_ligature_is_found():
    """The model's text goes through french_typo (« coeur » → « cœur »): the quote must still match the offer."""
    from app.agent.common_fit import squash
    assert squash("au cœur des enjeux") in squash("Nos équipes interviennent au coeur des enjeux de performance.")


def test_project_gain_counts_the_requirements_a_project_names():
    """PROJECT_GAIN with a reading: a project in « VHDL vidéo » does not change much; one that names a missing
    requirement (études de faisabilité) turns it to met."""
    s0 = score_offer(EPSYL, "keep", TERMS, FPGA_PROFILE, CRIT, W, SCORING, fit=EPSYL_FIT)
    s1 = score_offer(EPSYL, "keep", TERMS, FPGA_PROFILE, CRIT, W, SCORING, fit=EPSYL_FIT,
                     extra_terms=[["etudes de faisabilite"]])
    assert s1["score"] > s0["score"]


def _seed_and_run(chain=None, only=None, offers=2, tweak=None):
    """Seeds `offers` Data Engineer offers, runs with a fake model; returns (orch, payloads asked)."""
    import json
    import sqlite3
    import tempfile
    from conftest import env_vars, make_orch
    from app.agent import upsert
    from app.agent import agent000_job_pilot as a0
    orch = make_orch(Path(tempfile.mkdtemp()))
    if tweak:
        tweak(orch)
    now = "2099-01-01T00:00:00+00:00"
    descs = ["Python, SQL et Airflow pour nos pipelines. Vous maîtrisez Python.",
             "Un peu de Python, surtout du Kubernetes et du Terraform."] + [
             f"Offre {i} : Python et SQL pour nos pipelines. Vous maîtrisez Python. SQL et Airflow." for i in range(offers)]
    with sqlite3.connect(orch.db_path, factory=ClosingConnection) as c:
        for i in range(offers):
            upsert(c, orch.schemas["rows"], "offers", {
                "offer_id": f"o{i}", "dedup_key": f"o{i}", "title": "Data Engineer", "company": "ACME",
                "location": "75 - Paris 11e", "description": descs[i] if i < 2 else descs[i + 2] + " pour nos pipelines",
                "url": f"https://x/o{i}", "source_id": "manual", "external_id": f"o{i}", "status": "new",
                "first_seen_run": "r0", "first_seen_at": now, "last_seen_at": now})
    asked = []
    original = a0.Orchestrator._ctx

    def ctx_with_model(self, *a, **k):
        ctx = original(self, *a, **k)

        def transport(url, headers, body, timeout):
            payload = json.loads(body["messages"][1]["content"])      # [-1] is a correction after a defect
            asked.append(payload)
            cv = sorted(payload["cv"])[0]
            ans = {"seniority": {"level": "non_precise", "quote": ""}, "requirements": [
                {"quote": "Python", "label": "Python", "category": "technique", "importance": "obligatoire",
                 "match": "oui", "cv": [cv], "why": "."},
                {"quote": "pour nos pipelines", "label": "Pipelines", "category": "mission", "importance": "obligatoire",
                 "match": "non", "cv": [], "why": "."},
                {"quote": "Data Engineer", "label": "Poste", "category": "experience", "importance": "souhaite",
                 "match": "non", "cv": [], "why": "."},
                {"quote": "Data Engineer", "label": "Poste bis", "category": "mission", "importance": "souhaite",
                 "match": "non", "cv": [], "why": "."}]}
            return 200, {"choices": [{"message": {"content": json.dumps(ans)}}],
                         "usage": {"prompt_tokens": 100, "completion_tokens": 50}}
        ctx.llm_transport = transport
        return ctx
    a0.Orchestrator._ctx = ctx_with_model
    try:
        with env_vars(DEEPSEEK_API_KEY="test-key-long"):
            orch.run(chain, only=only or [])
    finally:
        a0.Orchestrator._ctx = original
    return orch, asked


def test_one_reading_that_crashes_does_not_lose_the_others():
    """ONE_READING_FAILS_ALONE: an unexpected error in one reading leaves the other readings stored."""
    import sqlite3
    from app.agent import supervision as sv
    original = sv.LLMClient.chat_json
    seen = []

    def flaky(self, messages, **k):
        seen.append(1)
        if len(seen) == 1:
            raise RuntimeError("boom")
        return original(self, messages, **k)
    sv.LLMClient.chat_json = flaky
    try:
        orch, _ = _seed_and_run("relecture", offers=3)
    finally:
        sv.LLMClient.chat_json = original
    with sqlite3.connect(orch.db_path, factory=ClosingConnection) as c:
        assert c.execute("SELECT count(*) FROM offer_fits").fetchone()[0] >= 1


def test_relecture_reads_every_offer_in_one_pass_with_its_own_budget():
    """RELECTURE (user 2026-12-08: « fais l'ajout »): the one-off chain has its own budget (budgets.chains.relecture)
    and reads all the offers not read yet, several at a time; the daily budget (60 calls) would stop at 40."""
    import sqlite3

    def small(orch):                                   # 7 offers, the normal run would read 2 only
        orch.config["budgets"]["llm_calls_per_run"] = 23
    orch, asked = _seed_and_run("relecture", offers=7, tweak=small)
    assert len({a["offer"]["text"] for a in asked}) == 7
    with sqlite3.connect(orch.db_path, factory=ClosingConnection) as c:
        # o1 has no « pour nos pipelines »: once repaired only 3 requirements stay (< 4), it stays to be read again
        assert [r[0] for r in c.execute("SELECT offer_id FROM offer_fits ORDER BY offer_id")] == [
            "o0", "o2", "o3", "o4", "o5", "o6"]


def test_the_readings_leave_tokens_for_the_projects():
    """Real case 2026-12-23 to 26: the readings used the whole token budget of the daily run and no project was proposed. They stop
    while the share of agent007 is still there; a run without agent007 keeps nothing."""
    import json
    from conftest import EXAMPLE_PROFILE as EXAMPLE, env_vars, make_orch
    from app.agent import supervision as sv
    from app.agent import agent004_offer_scorer as a4
    orch = make_orch()
    keep = orch.config["scoring"]["fit"]["keep_tokens_for_others"]
    chains = json.loads((Path(a4.__file__).parents[1] / "schemas" / "routes.json").read_text(encoding="utf-8"))["chains"]
    assert set(keep) == {c for c, members in chains.items() if "agent007" in members and "agent004" in members}
    total = orch.config["budgets"]["llm_tokens_per_run"]
    original, original_make, original_file = a4.ask_with_corrections, a4.make_llm, a4.load_profile
    try:
        a4.make_llm, a4.load_profile = (lambda *a, **k: None), (lambda _p: original_file(EXAMPLE))
        for chain, left_at_least in (("daily", keep["daily"] - 6000), ("alerts", 0)):
            budget = sv.Budget(orch.config["budgets"])

            def reading(*a, **k):
                budget.charge([{"tokens_in": 5000, "tokens_out": 1000, "estimated_cost": 0.0}])
                return None, ["refused"], 0
            a4.ask_with_corrections = reading
            ctx = type("C", (), {"config": orch.config, "instance": orch.instance, "params": {}, "budget": budget, "chain": chain,
                                 "run_id": "r", "task_id": "t"})()
            todo = [{"offer": {"offer_id": str(i), "title": "t", "description": "d"}, "years": 0} for i in range(40)]
            with env_vars(DEEPSEEK_API_KEY="test-key"):
                a4.Agent()._read_offers(ctx, None, {"profile_hash": "h"}, todo)
            left = budget.remaining()["llm_tokens"]
            assert left >= left_at_least and left < total and (chain != "alerts" or left < keep["daily"]), (chain, left)
    finally:
        a4.ask_with_corrections, a4.make_llm, a4.load_profile = original, original_make, original_file


def test_agent004_reads_the_best_offers_first_within_the_budget():
    """agent004 run with a fake model: the offers not read get an estimate; the best estimate is read first; the reading
    is checked, stored in offer_fits and gives the score; the run budget keeps calls for agent005 and agent007."""
    import json
    import sqlite3
    import tempfile
    from conftest import env_vars, make_orch
    from app.agent import upsert
    from app.agent import agent000_job_pilot as a0
    tmp = Path(tempfile.mkdtemp())
    orch = make_orch(tmp)
    orch.config["scoring"]["fit"]["keep_calls_for_others"] = orch.config["budgets"]["llm_calls_per_run"] - 2
    now = "2099-01-01T00:00:00+00:00"
    with sqlite3.connect(orch.db_path, factory=ClosingConnection) as c:
        for oid, desc in (("o_best", "Python, SQL et Airflow pour nos pipelines. Vous maîtrisez Python."),
                          ("o_less", "Un peu de Python, surtout du Kubernetes et du Terraform.")):
            upsert(c, orch.schemas["rows"], "offers", {
                "offer_id": oid, "dedup_key": oid, "title": "Data Engineer", "company": "ACME", "location": "75 - Paris 11e",
                "description": desc, "url": f"https://x/{oid}", "source_id": "manual", "external_id": oid, "status": "new",
                "first_seen_run": "r0", "first_seen_at": now, "last_seen_at": now})
    asked = []
    original = a0.Orchestrator._ctx

    def ctx_with_model(self, *a, **k):
        ctx = original(self, *a, **k)

        def transport(url, headers, body, timeout):
            payload = json.loads(body["messages"][-1]["content"])
            asked.append(payload)
            cv = sorted(payload["cv"])[0]
            ans = {"seniority": {"level": "non_precise", "quote": ""}, "requirements": [
                {"quote": "Vous maîtrisez Python", "label": "Python", "category": "technique", "importance": "obligatoire",
                 "match": "oui", "cv": [cv], "why": "."},
                {"quote": "SQL et Airflow", "label": "SQL, Airflow", "category": "technique", "importance": "obligatoire",
                 "match": "partiel", "cv": [cv], "why": "."},
                {"quote": "pour nos pipelines", "label": "Pipelines", "category": "mission", "importance": "obligatoire",
                 "match": "non", "cv": [], "why": "."},
                {"quote": "Data Engineer", "label": "Poste", "category": "experience", "importance": "souhaite",
                 "match": "non", "cv": [], "why": "."}]}
            return 200, {"choices": [{"message": {"content": json.dumps(ans)}}],
                         "usage": {"prompt_tokens": 100, "completion_tokens": 50}}
        ctx.llm_transport = transport
        return ctx
    a0.Orchestrator._ctx = ctx_with_model
    try:
        with env_vars(DEEPSEEK_API_KEY="test-key-long"):
            orch.run(None, only=["agent001", "agent003", "agent004"])
    finally:
        a0.Orchestrator._ctx = original
    assert len(asked) == 1 and "Airflow" in asked[0]["offer"]["text"]          # the best estimate, only one call
    assert "identity" not in json.dumps(asked[0]) and "@" not in json.dumps(asked[0]["cv"])   # never your contact
    with sqlite3.connect(orch.db_path, factory=ClosingConnection) as c:
        fits = [r[0] for r in c.execute("SELECT offer_id FROM offer_fits")]
        rows = {r[0]: (r[1], json.loads(r[2])) for r in c.execute(
            "SELECT offer_id, score, components FROM scores WHERE weights_version=?", (SCORING["weights_version"],))}
    assert fits == ["o_best"]
    assert rows["o_best"][1]["fit_source"] == "lecture"
    assert rows["o_best"][0] == round(100 * (2 * 1 + 2 * 0.5) / 7, 1)          # 42.9, computed by the program
    assert rows["o_less"][1]["fit_source"] == "estimation"


def test_the_experience_given_to_the_model_comes_from_the_profile():
    """EXPERIENCE_FROM_PROFILE (external audit 2026-12-08): the prompts said « en stages uniquement » and « the candidate
    is a young graduate » whatever the profile. Now the kinds and months are computed from the profile."""
    from app.agent.common_profile import experience_text
    from app.agent.common_fit import FIT_PROMPT, fit_payload
    from app.agent import agent006_application_builder as a6
    interns = {"experiences": [{"kind": "internship", "start": "2026-04", "end": "2026-09"},
                               {"kind": "internship", "start": "2025-05", "end": "2025-08"}]}
    assert experience_text(interns) == "10 mois de stage"
    senior = {"experiences": [{"kind": "job", "start": "2018-01", "end": "2023-12"},
                              {"kind": "internship", "start": "2017-03", "end": "2017-08"}]}
    assert experience_text(senior) == "6 an(s) d'emploi, 6 mois de stage"
    assert experience_text({}) == "aucune expérience professionnelle déclarée"
    p = fit_payload(EPSYL, senior, 6.0, 1000)
    assert "6 an(s) d'emploi" in p["experience_professionnelle"] and "stages uniquement" not in p["experience_professionnelle"]
    for text in (FIT_PROMPT, a6.CV_PROMPT, a6.LETTER_PROMPT):
        assert "young graduate" not in text and "internships only" not in text


if __name__ == "__main__":
    run_main(globals())


def test_a_list_that_ends_with_or_is_a_choice():
    """Real case 2026-12-27 (EDF): « PyTorch, TensorFlow ou ONNX » counted TensorFlow missing although PyTorch is enough;
    « et » asks for all of them."""
    from app.agent.common_scoring import accepted_instead
    asked = {"pytorch", "tensorflow", "onnx"}
    assert accepted_instead(fold("Frameworks IA : expérience avec PyTorch, TensorFlow ou ONNX."), asked, {"pytorch"}, W) == \
        {"tensorflow": "pytorch", "onnx": "pytorch"}
    assert accepted_instead(fold("Expérience avec PyTorch, TensorFlow et ONNX."), asked, {"pytorch"}, W) == {}
    s = score_offer(offer(description="Expérience avec PyTorch, TensorFlow ou ONNX."), "keep", TERMS,
                    {"skills": {"pytorch": "working"}, "aliases": {}}, CRIT, W, W1)
    assert s["missing"] == [], s["missing"]
