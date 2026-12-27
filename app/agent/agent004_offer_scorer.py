"""agent004 — offer scorer.

Objective        : score every offer that went through the experience filter, against your profile and criteria,
                   and list the requirements met and the missing ones.
Scope            : skills (lexicon of words.json + your skills), level (experience decision), title, location,
                   salary, sector; eliminatory criteria derived by agent001 (avoided sectors, excluded keywords,
                   contracts) and salary / location outside your criteria.
Out of scope     : NEVER re-decides experience (agent003), never researches the company (agent005), never changes
                   its own weights (a new version comes from agent011 and is applied only after your approval).
Inputs           : offers + experience_decisions of the current profile version, search_terms, criteria,
                   settings.scoring.
Outputs          : scores rows (score, components, matched, missing, eliminated + reasons); envelope data.
Tools            : arithmetic; DeepSeek (settings.llm) only to READ an offer against your CV (CV_FIT, common_fit.py):
                   the model lists the requirements with the exact words of the offer and the CV lines that prove
                   them, the program checks and repairs, then computes the score. The score is never generated.
Data read        : offers, experience_decisions (your override wins), profile_versions, search_terms, scoring_weights,
                   your profile file (CV lines only, never identity or contact), offer_fits.
Data written     : scores, offer_fits, scoring_weights (first version from settings.json only).
Success criteria : 0 <= score <= 100; components between 0 and 1; check SCORE_IS_WEIGHTED_SUM passes.
Cost limits      : at most settings.scoring.fit.reads_per_run readings per run, and never below
                   fit.keep_calls_for_others calls left in the run budget (agent005, agent007 come after); an offer
                   not read yet gets a careful estimate and is read in a later run, best estimates first.
Time limits      : < 1 s per 100 offers.
Error policy     : a missing value (salary, location) is 'unknown' with its neutral value, never guessed.
"""
from __future__ import annotations

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.agent.common_scoring import (LEVEL_WEIGHT, REMOTE, offer_skills, ALT_JOIN, skill_alternatives, skill_label, in_france, score_offer, project_gain, offers_gain, coverage_lines, gain_lines)  # noqa: F401 - shared, see common_scoring.py
from app.agent import BaseAgent, RunContext, envelope, make_llm, upsert, utc_now
from app.agent.common_fit import FIT_PROMPT, cv_lines, fit_payload, fit_problems, repair_fit
from app.agent.common_llm import ask_with_corrections
from app.agent.common_profile import load_profile
from app.agent.common_scoring import load_fit

SKILLS = [
    {"skill_id": "SK_SCORE", "version": "1", "status": "proposed",
     "objective": "Calculer un score à partir des compétences, du niveau, du lieu, du salaire et du secteur.",
     "summary": "Score = 100 x somme pondérée de composantes entre 0 et 1 (poids de settings.json, versionnés). "
                "Éliminations : secteur évité, mot exclu, contrat refusé, salaire sous ton minimum, hors de France, "
                "expérience rejetée, chacune avec sa raison. Une offre prometteuse connue par un extrait t'est "
                "signalée. Contrôle SCORE_IS_WEIGHTED_SUM. Visible sur l'accueil et la page de l'offre."},
    {"skill_id": "SK_CV_FIT", "version": "1", "status": "proposed",
     "objective": "Lire l'offre entière face à ton CV, exigence par exigence, comme un outil de revue de CV.",
     "summary": "Le modèle relève 6 à 15 exigences (missions, techniques, expérience, formation, langues, savoir-être) "
                "avec les mots exacts de l'offre, et dit pour chacune si une ligne de ton CV la montre (oui, en partie, "
                "non). Le programme vérifie chaque citation et chaque ligne citée, puis calcule le score : exigence "
                "obligatoire 2, souhaitée 1 ; oui 1, en partie 0,5, non 0 ; profil confirmé ou senior demandé alors "
                "que tu comptes moins de 3 ans : score abaissé. Demandé le 2026-12-08 (scores trop optimistes face à "
                "HelloWork)."},
    {"skill_id": "SK_GAP_LIST", "version": "1", "status": "proposed",
     "objective": "Lister pour chaque offre les exigences remplies et les manques.",
     "summary": "Compétences repérées dans l'offre (lexique contrôlé), réparties entre remplies (avec ton niveau) et "
                "manquantes. Les manques servent aux projets proposés par agent007."},
]

AGENT_ID = "agent004"


class Agent(BaseAgent):
    AGENT_ID = AGENT_ID
    SKILLS = SKILLS

    def _profile(self, ctx):
        h = (ctx.previous.get("agent001") or {}).get("data", {}).get("profile_hash")
        with ctx.connect() as c:
            return (c.execute("SELECT * FROM profile_versions WHERE profile_hash=?", (h,)).fetchone() if h else
                    c.execute("SELECT * FROM profile_versions ORDER BY created_at DESC LIMIT 1").fetchone())

    def validate_input(self, ctx):
        return [] if self._profile(ctx) else ["no profile version: run agent001 first"]

    def plan(self, ctx):
        prof = self._profile(ctx)
        wv = ctx.config["scoring"]["weights_version"]
        with ctx.connect() as c:
            ids = [r[0] for r in c.execute(
                # not scored yet, or scored with another experience decision than the current one (your override)
                "SELECT d.offer_id FROM experience_decisions d JOIN offers o USING(offer_id) WHERE d.profile_hash=? "
                "AND o.status IN ('new','applied') AND NOT EXISTS (SELECT 1 FROM scores s WHERE s.offer_id=d.offer_id AND "
                "s.profile_hash=d.profile_hash AND s.weights_version=? AND json_extract(s.components, '$.decision') "
                "= COALESCE(d.user_override, d.decision) AND s.scored_at >= d.decided_at) "
                # FIT_UPGRADE: a score still estimated (offer not read yet) is taken again until the offer is read
                "UNION SELECT s.offer_id FROM scores s JOIN offers o USING(offer_id) WHERE s.profile_hash=? AND "
                "s.weights_version=? AND o.status IN ('new','applied') AND NOT s.eliminated AND "
                "json_extract(s.components, '$.fit_source')='estimation' "
                # FULL_TEXT_IS_READ_AGAIN: a reading older than the offer's text (you pasted it) is taken again; an
                # offer you applied to too (APPLIED_OFFERS_TOO: its page and package use the reading)
                "UNION SELECT f.offer_id FROM offer_fits f JOIN offers o USING(offer_id) WHERE f.profile_hash=? AND "
                "o.status IN ('new','applied') AND o.text_updated_at IS NOT NULL AND f.read_at < o.text_updated_at "
                "AND EXISTS (SELECT 1 FROM experience_decisions d WHERE d.offer_id=f.offer_id AND d.profile_hash=f.profile_hash)",
                (prof["profile_hash"], wv, prof["profile_hash"], wv, prof["profile_hash"]))]
        return [{"objective": f"score {len(ids[i:i + 100])} offers", "offer_ids": ids[i:i + 100]}
                for i in range(0, len(ids), 100)] or [{"objective": "nothing new to score", "offer_ids": []}]

    def work(self, ctx: RunContext, subtasks):
        ctx.store.register_check("SCORE_IS_WEIGHTED_SUM", AGENT_ID, "score = 100 x somme pondérée des composantes",
                                 "rule of the method: every displayed figure is computed by the program")
        ctx.store.register_check("FRANCE_POSITIVE", AGENT_ID, "un lieu compte comme la France seulement s'il est reconnu (source uniquement française, numéro "
     "de département, « France », tes zones, grande ville française)",
                                 "2026-11-23: Arbeitnow offers in Hamburg or Dortmund would have scored 'France'")
        prof = self._profile(ctx)
        profile = json.loads(prof["summary"])
        scoring = ctx.config["scoring"]
        with ctx.connect() as c:
            if not c.execute("SELECT 1 FROM scoring_weights WHERE version=?", (scoring["weights_version"],)).fetchone():
                upsert(c, ctx.rows, "scoring_weights", {"version": scoring["weights_version"], "weights": scoring["weights"],
                                                        "origin": "settings.json", "created_at": utc_now()})
            stored = json.loads(c.execute("SELECT weights FROM scoring_weights WHERE version=?",
                                          (scoring["weights_version"],)).fetchone()[0])
            if stored != scoring["weights"]:
                return envelope(ctx, AGENT_ID, "failed", errors=[{"category": "misconfiguration", "message":
                                "weights changed without a new weights_version (settings.scoring)"}])
            terms = {k: [] for k in ctx.words["term_kinds"]}
            for r in c.execute("SELECT kind, value FROM search_terms WHERE profile_hash=?", (prof["profile_hash"],)):
                terms[r["kind"]].append(r["value"])
            counts = {"scored": 0, "eliminated": 0, "read": 0, "read_failed": 0, "estimated": 0}
            outcomes, alerts, warnings = [], [], []
            scored = {}
            for sub in subtasks:
                for oid in sub["offer_ids"]:
                    o = dict(c.execute("SELECT * FROM offers WHERE offer_id=?", (oid,)).fetchone())
                    d = c.execute("SELECT COALESCE(user_override, decision), candidate_years FROM experience_decisions "
                                  "WHERE offer_id=? AND profile_hash=?", (oid, prof["profile_hash"])).fetchone()
                    fit = load_fit(c, oid, prof["profile_hash"])
                    s = score_offer(o, d[0], terms, profile, ctx.instance["criteria"], ctx.words, scoring, fit=fit)
                    scored[oid] = {"offer": o, "decision": d[0], "years": d[1] or 0.0, "score": s}
            # CV_FIT: the offers not read yet, best estimates first, within the run budget
            # TITLE_ONLY_NOT_READ (real case 2026-12-08: 34 of the 35 offers never read were mail-alert offers known by
            # one sentence of ~300 characters; with nothing to read the model copied lines of your CV as requirements
            # and every reading failed, run after run): an offer known by an excerpt shorter than min_text_chars is not
            # read until its full text is there (pasted, or found by a source); its estimate stays
            fit_cfg = scoring.get("fit") or {}
            first = set(ctx.params.get("first_offers") or [])
            def too_short(o):
                return o.get("description_complete") == 0 and len(o.get("description") or "") < fit_cfg.get(
                    "min_text_chars", 600)
            counts["title_only"] = sum(1 for x in scored.values() if not x["score"]["eliminated"]
                                       and x["score"]["components"].get("fit_source") == "estimation"
                                       and too_short(x["offer"]))
            todo = sorted((x for x in scored.values() if not x["score"]["eliminated"]
                           and x["score"]["components"].get("fit_source") == "estimation"
                           and not too_short(x["offer"])),
                          # a text you pasted (or completed since) is read first: FULL_TEXT_IS_READ_AGAIN
                          # REREAD_IN_BACKGROUND: the offer you just pasted (params first_offers) before anything else
                          key=lambda x: (x["offer"]["offer_id"] not in first, not x["offer"].get("text_updated_at"),
                                         -x["score"]["score"]))
            if todo:
                read, failed, problems = self._read_offers(ctx, c, prof, todo)
                counts["read"], counts["read_failed"] = len(read), failed
                warnings += problems
                for oid in read:
                    x = scored[oid]
                    x["score"] = score_offer(x["offer"], x["decision"], terms, profile, ctx.instance["criteria"],
                                             ctx.words, scoring, fit=load_fit(c, oid, prof["profile_hash"]))
            for oid, x in scored.items():
                o, decision, s = x["offer"], x["decision"], x["score"]
                vals, w = s["components"]["values"], s["components"]["weights"]
                ok = 0 <= s["score"] <= 100 and abs(s["score"] - round(100 * sum(w[k] * vals[k] for k in w), 1)) < 1e-9
                outcomes.append({"check": "SCORE_IS_WEIGHTED_SUM", "outcome": "pass" if ok else "kept_despite", "item": oid})
                upsert(c, ctx.rows, "scores", {"offer_id": oid, "profile_hash": prof["profile_hash"],
                       "weights_version": scoring["weights_version"], "run_id": ctx.run_id, "scored_at": utc_now(), **s})
                # ONE_SCORE_PER_OFFER (CV_FIT 2026-12-08): the score of older weights (w1 gave the optimistic 95) is
                # replaced, so no page, maximum or ranking shows it again. Recomputable, never your data.
                # also the scores of an earlier version of your profile (real case 2026-12-08: a w1 score of 92 from
                # an older profile stayed and showed as the maximum in the offer list)
                c.execute("DELETE FROM scores WHERE offer_id=? AND NOT (profile_hash=? AND weights_version=?)",
                          (oid, prof["profile_hash"], scoring["weights_version"]))
                counts["scored"] += 1
                counts["eliminated"] += int(s["eliminated"])
                counts["estimated"] += int(s["components"].get("fit_source") == "estimation" and not s["eliminated"])
                # ASK_FULL_TEXT (your rule 2026-11-23: "si il y a une offre partielle j'irai moi-même chercher les
                # détails ... donc venir me voir"): a promising offer known by an excerpt only is brought to you once.
                promise = s["components"].get("score_uncapped", s["score"])     # promesse avant plafond « texte incomplet »
                if (o.get("description_complete") == 0 and not s["eliminated"] and decision in ("keep", "review")
                        and promise >= ctx.config["gaps"]["min_score"] and not c.execute(
                            "SELECT 1 FROM alerts WHERE category='full_text' AND ref=?", (oid,)).fetchone()):
                    alerts.append({"kind": "immediate", "category": "full_text", "ref": oid,
                                   "message": f"Offre prometteuse ({promise:.0f}/100) mais incomplète : « {o['title'][:70]} »"
                                              f"{' chez ' + o['company'] if o.get('company') else ''}. Colle son texte "
                                              "complet sur sa page."})
        ctx.store.record_outcomes(ctx.run_id, outcomes)
        counts["ask_full_text"] = len(alerts)
        return envelope(ctx, AGENT_ID, "succeeded", data={**counts, "alerts": alerts}, metrics=counts,
                        warnings=warnings[:10])

    def _read_offers(self, ctx: RunContext, c, prof, todo: list[dict]) -> tuple[list[str], int, list[str]]:
        """CV_FIT: reads the offers of `todo` in order with the model, while the run budget allows; stores each checked
        reading in offer_fits. Returns (offer ids read, number of readings failed, French problems)."""
        cfg = ctx.config["scoring"].get("fit") or {}
        cfg = {**cfg, **(cfg.get("chains") or {}).get(ctx.params.get("fit_chain") or "", {})}   # RELECTURE
        if not os.environ.get(ctx.config["llm"]["api_key_env"]):
            return [], 0, ["lecture des offres impossible : clé du modèle absente, scores estimés"]
        try:
            profile_file = load_profile(Path(ctx.instance["profile_path"]))
        except (KeyError, ValueError) as exc:
            return [], 0, [f"lecture des offres impossible : profil illisible ({exc})"]
        lines = cv_lines(profile_file)
        max_corr = min(1, ctx.config["retries"]["llm_correction_max"])
        workers = max(1, int(cfg.get("workers", 1)))

        def read_one(x):
            o = x["offer"]
            client = make_llm(ctx, AGENT_ID)             # one client per reading: its calls are recorded by agent000
            payload = fit_payload(o, profile_file, x["years"], cfg.get("offer_chars", 6000))
            try:
                return x, *ask_with_corrections(
                    client, FIT_PROMPT, payload, lambda a: fit_problems(a, o, lines), purpose="cv_fit", ctx=ctx,
                    max_corrections=max_corr, repair=lambda a: repair_fit(a, o, lines))
            except Exception as exc:  # noqa: BLE001 - ONE_READING_FAILS_ALONE: never the readings already done
                return x, None, [f"erreur inattendue ({type(exc).__name__})"], 0

        read, problems, failed, stop = [], [], 0, False
        # TOKENS_KEPT_TOO (audit 2026-12-27: 35 readings used the 200 000 tokens of the daily run, agent007 proposed nothing
        # from 2026-12-23 on, although calls were kept for it)
        keep_tokens = (cfg.get("keep_tokens_for_others") or {}).get(getattr(ctx, "chain", None) or "", 0)
        todo = todo[:cfg.get("reads_per_run", 40)]
        # PARALLEL_READING (RELECTURE: ~800 offers in one GitHub Actions job): `workers` readings at a time; the budget
        # is checked before each batch and every database write stays in this thread
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for i in range(0, len(todo), workers):
                left = ctx.budget.remaining() if ctx.budget is not None else None
                if left and (left["llm_calls"] <= cfg.get("keep_calls_for_others", 20) + (max_corr + 1) * workers - 1
                             or (keep_tokens and left["llm_tokens"] <= keep_tokens)):
                    problems.append(f"lecture arrêtée pour garder le budget du run : {len(todo) - i} offre(s) lue(s) plus tard")
                    break
                for x, ans, probs, _ in pool.map(read_one, todo[i:i + workers]):
                    o = x["offer"]
                    if ans is None:
                        problems.append(f"« {o['title'][:60]} » non lue : {'; '.join(probs)[:200]}")
                        failed += 1
                        stop = stop or any(p.startswith("model unavailable") for p in probs)
                        continue
                    upsert(c, ctx.rows, "offer_fits", {"offer_id": o["offer_id"], "profile_hash": prof["profile_hash"],
                           "fit": {**ans, "candidate_years": x["years"]}, "model": ctx.config["llm"]["model"],
                           "run_id": ctx.run_id, "repaired": probs or None, "read_at": utc_now()})
                    read.append(o["offer_id"])
                if stop:
                    break
        return read, failed, problems


if __name__ == "__main__":
    from app.agent.agent000_job_pilot import run_standalone
    sys.exit(run_standalone(AGENT_ID))
