"""agent012 — contrôle des analyses (2026-12-08, option 3 choisie par l'utilisateur): HelloWork reviews you paste,
second reader, stability, bias tests on a fictitious profile, calibration, signals."""
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from conftest import SCHEMAS, env_vars, make_orch, run_main  # noqa: E402

from app.agent import upsert  # noqa: E402
from app.agent.common_audit import calibration, compare_reference, parse_hellowork  # noqa: E402

CAL = SCHEMAS["settings"]["defaults"]["fit_audit"]["calibration"]
LABELS = SCHEMAS["settings"]["defaults"]["scoring"]["fit"]["labels"]

# A HelloWork review shaped like the real one pasted on 2026-12-08 (Epsyl), shortened and made anonymous (public repo)
REVIEW = """ Ingénieur Électronique Embarquée H/F chez Entreprise
Peu compatible
Êtes-vous sûr que cette offre est faite pour vous ?
Récap

Votre parcours en conception FPGA/VHDL répond partiellement à l'exigence de maîtrise des environnements embarqués.
Éléments manquants
Compétences techniques manquantes

    L'offre demande explicitement la réalisation d'études de faisabilité et la définition des architectures électroniques.
    L'accompagnement des équipes et le partage des bonnes pratiques sont des attentes du poste, sans exemple dans le CV.

Expérience professionnelle

    L'offre requiert une expérience significative d'au moins 3 ans en conception de systèmes électroniques.

Voir moins
Points forts
Compétences techniques

    Vous maîtrisez le développement FPGA avec VHDL, ainsi que les environnements embarqués en C/C++.
"""


def test_a_pasted_hellowork_review_is_parsed_by_the_program():
    r = parse_hellowork(REVIEW, CAL["label_scores"])
    assert r["label"] == "peu compatible" and r["score"] == 45.0 and not r["score_given"]
    assert len(r["missing"]) == 3 and len(r["strengths"]) == 1
    assert any("faisabilit" in m for m in r["missing"])
    try:
        parse_hellowork("du texte sans verdict", CAL["label_scores"])
        raise AssertionError("a text without verdict was accepted")
    except ValueError:
        pass


def test_comparison_names_the_gaps_we_see_as_met():
    """A HelloWork gap (études de faisabilité) that our reading marks « oui » is a divergence; the experience gap we
    also see as « non » is agreed."""
    ref = parse_hellowork(REVIEW, CAL["label_scores"])
    reqs = [{"label": "Études de faisabilité et choix techniques", "quote": "Réaliser les études de faisabilité",
             "match": "oui"},
            {"label": "Expérience significative en conception de systèmes électroniques",
             "quote": "expérience significative en conception de systèmes électroniques", "match": "non"}]
    c = compare_reference(ref, 48.6, "Peu compatible", reqs)
    assert c["same_verdict"] is True and c["offset"] == 3.6
    assert [d["ours"] for d in c["divergences"]] == ["Études de faisabilité et choix techniques"]
    assert c["agreed"] == 1 and len(c["unseen"]) == 1          # the coaching gap: no requirement of ours names it


def test_calibration_proposes_thresholds_only_for_a_systematic_offset():
    assert calibration([12, 10, 11, 9], LABELS, CAL)["proposal"] == [[86, "Très compatible"], [66, "Compatible"],
                                                                     [46, "Peu compatible"], [0, "Pas compatible"]]
    assert calibration([12, -10, 3, -4], LABELS, CAL)["proposal"] is None      # no systematic offset
    assert calibration([12, 10, 11], LABELS, CAL)["proposal"] is None          # too few references


def fake_model(asked):
    """DeepSeek and Haiku answers built from the payload; Haiku (second reader) sees nothing met → a large gap."""
    def transport(url, headers, body, timeout):
        payload = json.loads(body["messages"][1]["content"])
        asked.append((body["model"], payload))
        text = payload["offer"]["text"]
        lines = [ln.strip("- ").strip() for ln in text.splitlines() if len(ln.strip("- ").strip().split()) >= 4][:5]
        cv = sorted(payload["cv"])[0]
        jobs = "emploi" in payload["experience_professionnelle"]
        reqs = []
        for i, ln in enumerate(lines):
            q = " ".join(ln.split()[:4])
            met = (i < 2 or (jobs and "expérience" in ln)) and "haiku" not in body["model"]
            reqs.append({"quote": q, "label": q, "category": "experience" if "expérience" in ln else "technique",
                         "importance": "obligatoire", "match": "oui" if met else "non", "cv": [cv] if met else [],
                         "why": "."})
        while len(reqs) < 4:
            reqs.append(dict(reqs[-1], label=reqs[-1]["label"] + " bis"))
        ans = {"seniority": {"level": "non_precise", "quote": ""}, "requirements": reqs}
        return 200, {"choices": [{"message": {"content": json.dumps(ans)}}],
                     "usage": {"prompt_tokens": 100, "completion_tokens": 50}}
    return transport


def seed(orch, n=4):
    now = "2099-01-01T00:00:00+00:00"
    with sqlite3.connect(orch.db_path) as c:
        for i in range(n):
            upsert(c, orch.schemas["rows"], "offers", {
                "offer_id": f"o{i}", "dedup_key": f"o{i}", "title": f"Data Engineer {i}", "company": "ACME",
                "location": "75 - Paris 11e", "description": (
                    "Vous construirez des pipelines Python et SQL.\nVous maîtrisez Airflow et Docker en production.\n"
                    "Vous justifiez de 3 ans d'expérience en données.\nAnglais courant et goût du travail en équipe."),
                "url": f"https://x/o{i}", "source_id": "manual", "external_id": f"o{i}", "status": "new",
                "first_seen_run": "r0", "first_seen_at": now, "last_seen_at": now})


def run_with_model(orch, chain, asked):
    from app.agent import agent000_job_pilot as a0
    original = a0.Orchestrator._ctx

    def ctx_with_model(self, *a, **k):
        ctx = original(self, *a, **k)
        ctx.llm_transport = fake_model(asked)
        return ctx
    a0.Orchestrator._ctx = ctx_with_model
    try:
        with env_vars(DEEPSEEK_API_KEY="test-key-long", ANTHROPIC_API_KEY="test-key-long"):
            return orch.run(chain)
    finally:
        a0.Orchestrator._ctx = original


def test_weekly_control_second_reader_stability_bias_and_alerts():
    """relecture reads the 4 offers; the weekly control then: Haiku reads the best ones (big gap → alert), DeepSeek
    reads others again (same answer → gap 0), the bias variants behave (school / internships abroad: same score; jobs:
    higher), your identity is never in what is sent, the report and the checks are stored."""
    orch = make_orch(Path(tempfile.mkdtemp()))
    seed(orch)
    asked = []
    run_with_model(orch, "relecture", asked)
    asked.clear()
    r = run_with_model(orch, "weekly", asked)
    assert r["status"] == "succeeded"
    with sqlite3.connect(orch.db_path) as c:
        rep = json.loads(c.execute("SELECT report FROM fit_audits WHERE run_id=?", (r["run_id"],)).fetchone()[0])
        kinds = [k for (k,) in c.execute("SELECT kind FROM fit_checks ORDER BY kind")]
        alerts = [m for (m,) in c.execute("SELECT message FROM alerts WHERE category='fit_audit'")]
    assert rep["weekly"] and rep["quality"]["read"] == 4 and rep["quality"]["not_read"] == 0
    sr = rep["second_reader"]
    assert sr["status"] == "fait" and len(sr["offers"]) == 4 and sr["over_limit"] == 4     # Haiku saw nothing met
    assert rep["stability"]["status"] == "fait"                    # every offer already taken by the second reader
    b = rep["bias"]
    assert b["identity_never_sent"] is True and b["status"] == "fait"
    assert {c["variant"]: c["ok"] for c in b["checks"]} == {"ecole_etrangere": True, "stages_etranger": True,
                                                              "emplois": True}
    assert kinds.count("second") == 4
    assert any("Claude Haiku" in m for m in alerts) and not any("biais" in m for m in alerts)
    assert all("Personne Fictive" not in json.dumps(p) and "fictive@example.org" not in json.dumps(p)
               for _, p in asked)
    assert {m for m, _ in asked} == {"claude-haiku-5-5", SCHEMAS["settings"]["defaults"]["llm"]["model"]}
    # the same alert is not given twice in a week
    run_with_model(orch, "weekly", asked)
    with sqlite3.connect(orch.db_path) as c:
        assert c.execute("SELECT count(*) FROM alerts WHERE category='fit_audit'").fetchone()[0] == len(alerts)


def test_daily_control_calls_no_model():
    orch = make_orch(Path(tempfile.mkdtemp()))
    seed(orch, 2)
    asked = []
    run_with_model(orch, "relecture", asked)
    n = len(asked)
    r = run_with_model(orch, "rescore", asked)
    assert len(asked) == n                                          # rescore: offers already read, agent012 daily
    with sqlite3.connect(orch.db_path) as c:
        rep = json.loads(c.execute("SELECT report FROM fit_audits WHERE run_id=?", (r["run_id"],)).fetchone()[0])
    assert not rep["weekly"] and "second_reader" not in rep and rep["quality"]["read"] == 2


def test_your_hellowork_review_becomes_a_reference_and_the_labels_proposal_needs_your_approval():
    orch = make_orch(Path(tempfile.mkdtemp()))
    seed(orch, 1)
    out = orch.act("agent012", "set_reference", offer_id="o0", text=REVIEW)
    assert out["label"] == "peu compatible" and out["missing"] == 3
    with sqlite3.connect(orch.db_path) as c:
        assert c.execute("SELECT label, ref_score FROM fit_references").fetchone() == ("peu compatible", 45.0)
    try:
        orch.act("agent012", "set_reference", offer_id="o0", text="rien")
        raise AssertionError("a review without verdict was stored")
    except ValueError:
        pass
    from app.agent.agent012_fit_auditor import approve_fit_labels
    new = [[86, "Très compatible"], [66, "Compatible"], [46, "Peu compatible"], [0, "Pas compatible"]]
    approve_fit_labels(orch, "labels_x", {"labels": new})
    assert orch.config["scoring"]["fit"]["labels"] == new and orch.config["scoring"]["fit"]["reads_per_run"] == 40
    try:
        approve_fit_labels(orch, "labels_y", {"labels": [[50, "Autre"], [0, "Pas compatible"]]})
        raise AssertionError("other labels were accepted")
    except ValueError:
        pass


def test_pages_show_the_control_and_the_hellowork_review():
    """Flask: the offer page shows the pasted review and its comparison, Supervision the weekly control; the review
    is posted through agent012 (CSRF checked); Streamlit's panels have the data they read."""
    import re
    from app.web.app import create_app
    orch = make_orch(Path(tempfile.mkdtemp()))
    seed(orch, 2)
    asked = []
    run_with_model(orch, "relecture", asked)
    run_with_model(orch, "weekly", asked)
    app = create_app(orch, start=False)
    app.config["TESTING"] = True
    cl = app.test_client()
    cl.set_cookie("lang", "fr")
    html = cl.get("/offers/o0").data.decode()
    csrf = re.search(r'name="csrf" value="([^"]+)"', html).group(1)
    assert "Revue HelloWork" in html
    r = cl.post("/offers/o0/hellowork", data={"csrf": csrf, "text": REVIEW})
    assert r.status_code == 302
    html = cl.get("/offers/o0").data.decode()
    assert "HelloWork : peu compatible" in html and "absent de notre lecture" in html
    page = cl.get("/standup").data.decode()
    assert "Contrôle des analyses" in page and "Second lecteur" in page and "Biais (profil fictif)" in page
    assert cl.post("/offers/o0/hellowork", data={"text": REVIEW}).status_code in (400, 403)   # no CSRF token


if __name__ == "__main__":
    run_main(globals())
