"""Scoring of an offer against your profile, either-or skills, and the gain of a project (the computation of
agent004, shared with agent006, agent007 and the web pages; moved out of agent004 on 2026-11-23)."""
from __future__ import annotations

import json
import sqlite3
import re

from app.agent import contains_term, fold
from app.agent.common_fit import estimate_value, fit_label, fit_value


LEVEL_WEIGHT = {"core": 1.0, "working": 0.8, "notions": 0.5}


REMOTE = re.compile(r"full remote|100 ?% (?:remote|teletravail)|teletravail (?:complet|total|integral)|fully remote|remote first")


def offer_skills(text: str, lexicon: dict, profile_skills: dict, aliases: dict) -> set[str]:
    found = set()
    for skill, terms in lexicon.items():
        if any(contains_term(text, t) for t in terms):
            found.add(skill)
    for skill in profile_skills:
        if skill not in lexicon and any(contains_term(text, t) for t in [skill] + aliases.get(skill, [])):
            found.add(skill)
    return found


ALT_JOIN = r"\s*(?:\(?\s*et\s*/?\s*ou\s*\)?|ou bien|ou|or|and/or|/)\s*(?:en\s+|le\s+|la\s+)?"


LIST_OR = re.compile(r"(?:[^,.;:()\n]{1,30},\s*){1,6}[^,.;:()\n]{1,30}?\s(?:et\s*/?\s*ou|ou|or|and/or)\s+[^,.;:()\n]{1,30}")


def skill_alternatives(text: str, skills: set[str], lexicon: dict, groups: list[list[str]] | None = None) -> dict[str, list[str]]:
    """SKILL_ALTERNATIVES (real case 2026-11-23: 14 offers say « VHDL et/ou Verilog »): {skill: [skills the offer accepts
    instead]} for the asked skills written side by side as « X ou Y », « X et/ou Y », « X/Y », « X or Y ».
    'text' is folded."""
    out: dict[str, set[str]] = {}
    names = {s: sorted({fold(t) for t in [s, *lexicon.get(s, [])]}, key=len, reverse=True) for s in skills}
    for a in skills:
        for b in skills:
            if a >= b or (groups is not None and not any(a in g and b in g for g in groups)):
                continue                       # only interchangeable tools (same group of words.json) replace each other
            for ta in names[a]:
                hit = False
                for tb in names[b]:
                    rx = (rf"(?<![a-z0-9]){re.escape(ta)}(?![a-z0-9]){ALT_JOIN}{re.escape(tb)}(?![a-z0-9])|"
                          rf"(?<![a-z0-9]){re.escape(tb)}(?![a-z0-9]){ALT_JOIN}{re.escape(ta)}(?![a-z0-9])")
                    if re.search(rx, text):
                        out.setdefault(a, set()).add(b)
                        out.setdefault(b, set()).add(a)
                        hit = True
                        break
                if hit:
                    break
    # SKILL_LIST_OR (real case 2026-12-27, EDF: « expérience avec PyTorch, TensorFlow ou ONNX » counted TensorFlow
    # missing although PyTorch is enough): a list that ends with « ou » is a choice too
    for m in LIST_OR.finditer(text):
        here = [a for a in skills if any(contains_term(m.group(0), t) for t in names[a])]
        for a in here:
            for b in here:
                if a != b and (groups is None or any(a in g and b in g for g in groups)):
                    out.setdefault(a, set()).add(b)
    return {k: sorted(v) for k, v in out.items()}


def accepted_instead(text: str, req: set[str], have, words: dict) -> dict[str, str]:
    """{asked skill you do not have: the skill you have that the offer accepts instead}. 'text' is folded."""
    groups = (words.get("skill_alternative_groups") or {}).get("groups", [])
    alts = skill_alternatives(text, req, words["skill_lexicon"], groups) if groups else {}
    return {s: next(a for a in alts[s] if a in have) for s in req if s not in have and any(a in have for a in alts.get(s, []))}


def skill_label(skill: str, alternatives: dict | None) -> str:
    """'verilog ou vhdl' when the offer accepts either (SKILL_ALTERNATIVES), else the skill."""
    alts = (alternatives or {}).get(skill) or []
    return " ou ".join([skill, *alts])


def in_france(offer: dict, loc: str, criteria: dict, words: dict) -> bool:
    """FRANCE_POSITIVE (real case 2026-11-23: Arbeitnow offers in 'Hamburg' or 'Dortmund' would have counted as France
    because only a list of foreign places was checked): a place counts as France when the source only publishes French
    offers, or the place shows a département number, 'France', one of your zones or a known French city."""
    if offer.get("source_id") in words.get("france_only_sources", []):
        return True
    if re.search(r"(^|[\s,(])(\d{2}|2a|2b|97\d)\s*-\s", loc):
        return True
    places = list(words.get("french_places", [])) + [k for z in criteria.get("zones") or [] for k in z.get("keywords", [])
                                                     if not k.isdigit()]
    return any(contains_term(loc, fold(p)) for p in places)


def score_offer(offer: dict, decision: str, terms: dict, profile: dict, criteria: dict, words: dict, scoring: dict,
                fit: dict | None = None, extra_terms: list[list[str]] | None = None) -> dict:
    """`fit`: the offer read against your CV (common_fit, stored by agent004 in offer_fits); None → careful estimate.
    `extra_terms`: project gain, the terms of the project's skills (counted as met in the fit)."""
    text = fold(f"{offer['title']}\n{offer['description']}")
    title = fold(offer["title"])
    skills_p, aliases = dict(profile["skills"]), profile.get("aliases", {})
    for k in profile.get("skills_written", []):            # SKILL_FROM_PROFILE_TEXT (agent001)
        skills_p.setdefault(k, "working")
    req = offer_skills(text, words["skill_lexicon"], skills_p, aliases)
    # SKILL_ALTERNATIVES (real case 2026-11-23: 14 offers say « VHDL et/ou Verilog » and Verilog was counted missing
    # although your VHDL is accepted): a skill the offer accepts INSTEAD of one you have is not a requirement.
    instead = accepted_instead(text, req, skills_p, words)
    req = req - set(instead)
    matched = sorted(s for s in req if s in skills_p)
    missing = sorted(s for s in req if s not in skills_p)
    comp, notes, elim = {}, {}, []
    comp["skills"] = round(sum(LEVEL_WEIGHT[skills_p[s]] for s in matched) / len(req), 4) if req else 0.5
    notes["skills"] = f"{len(matched)} compétence(s) sur {len(req)}" if req else "aucune compétence détectée (neutre)"
    if instead:
        notes["skills"] += " ; " + ", ".join(f"{a} accepté à la place de {s}" for s, a in sorted(instead.items()))
    comp["level"] = {"keep": 1.0, "review": 0.5, "reject": 0.0}[decision]
    notes["level"] = {"keep": "expérience compatible", "review": "expérience à vérifier", "reject": "expérience rejetée"}[decision]
    if decision == "reject":
        elim.append("EXPERIENCE_REJECTED")
    roles = [fold(r) for r in criteria.get("roles") or []]
    if any(contains_term(title, r) for r in roles):
        comp["title"], notes["title"] = 1.0, "un de tes postes visés"
    elif any(contains_term(title, t) for t in terms["title"]):
        comp["title"], notes["title"] = 0.8, "intitulé voisin"
    else:
        comp["title"], notes["title"] = 0.2, "autre intitulé"
    loc = fold(offer.get("location") or "")
    zone = next((z["label"] for z in criteria.get("zones") or []
                 if any(contains_term(loc, k) for k in z.get("keywords", []))), None)
    remote = bool(REMOTE.search(text)) and criteria.get("remote_ok", False)
    foreign = next((f for f in words.get("foreign_locations", []) if contains_term(loc, f)), None)
    if zone:
        comp["location"], notes["location"] = 1.0, zone
    elif remote and scoring.get("remote_counts_as_in_zone", True):
        comp["location"], notes["location"] = 1.0, "télétravail complet"
    elif criteria.get("mobility_france") and loc and not foreign and in_france(offer, loc, criteria, words):
        # MOBILITY_FRANCE (rule of a user 2026-11-23: "mobile dans toute la France, ne restreins pas à ma ville"):
        # anywhere in France scores like your zones; abroad stays out.
        comp["location"], notes["location"] = 1.0, "France (mobile partout)"
    elif not loc or loc in ("france", "fr", "remote"):
        comp["location"], notes["location"] = 0.5, "lieu non précisé"
    else:
        comp["location"], notes["location"] = 0.0, f"hors de tes zones ({offer.get('location')})"
        elim.append("LOCATION_OUTSIDE")
    smin = criteria.get("salary_min_eur")
    top = offer.get("salary_max") or offer.get("salary_min")
    if top is None:
        comp["salary"], notes["salary"] = scoring.get("unknown_salary_value", 0.5), "salaire non communiqué"
    elif not smin:
        # SALARY_KNOWN_NO_MINIMUM (real case 2026-12-01, Epsyl: "35 000 à 50 000 €" shown as "salaire non communiqué"
        # because you set no minimum): the salary is shown, and any salary suits you
        low = offer.get("salary_min")
        span = f"{low:,.0f} à {top:,.0f} €" if low and low != top else f"{top:,.0f} €"
        comp["salary"], notes["salary"] = 1.0, (span + " par an").replace(",", " ")
    elif top >= smin:
        comp["salary"], notes["salary"] = 1.0, f"jusqu'à {top:,.0f} € par an".replace(",", " ")
    else:
        comp["salary"], notes["salary"] = 0.0, f"jusqu'à {top:,.0f} € par an, sous ton minimum de {smin:,.0f} €".replace(",", " ")
        elim.append("SALARY_BELOW_MIN")
    comp["sector"], notes["sector"] = 1.0, "aucun secteur évité"
    for ex in terms["exclusion"]:
        kind, _, rest = ex.partition(":")
        if kind == "sector":
            sector, _, kw = rest.partition(":")
            if contains_term(text, kw):
                comp["sector"], notes["sector"] = 0.0, f"secteur évité : {sector} (« {kw} »)"
                if "AVOIDED_SECTOR" not in elim:
                    elim.append("AVOIDED_SECTOR")
        elif kind == "keyword" and contains_term(text, rest) and "EXCLUDED_KEYWORD" not in elim:
            elim.append("EXCLUDED_KEYWORD")
            notes["excluded_keyword"] = rest
        elif kind == "contract" and (offer.get("contract") or "").lower() == rest and "CONTRACT_EXCLUDED" not in elim:
            elim.append("CONTRACT_EXCLUDED")
            notes["contract"] = offer.get("contract")
    # CV_FIT (user 2026-12-08: scores too optimistic vs HelloWork): the fit of your CV, read requirement by requirement
    fcfg = scoring.get("fit") or {}
    if fit and fit.get("requirements"):
        comp["fit"], notes["fit"] = fit_value(fit, fcfg, extra_terms)
        source = "lecture"
    else:
        mw = sum(LEVEL_WEIGHT[skills_p[s]] for s in matched)
        comp["fit"] = estimate_value(mw, len(req), decision, fcfg)
        notes["fit"] = (f"estimation provisoire : {len(matched)} compétence(s) repérée(s) sur {len(req)}, "
                        "l'offre n'a pas encore été lue en entier")
        source = "estimation"
    weights = scoring["weights"]
    fit_uncapped = comp["fit"]
    if offer.get("description_complete") == 0:
        # A model can read an excerpt accurately while still missing requirements in the unseen part.
        # Keep the score weighted-sum invariant, but prevent a partial posting from looking fully compatible.
        cap = float(fcfg.get("partial_description_cap", 0.54))
        comp["fit"] = min(comp["fit"], cap)
        notes["fit"] += f" ; texte incomplet, score provisoire plafonné à {cap * 100:.0f}/100"
    total = round(100 * sum(weights[k] * comp[k] for k in weights), 1)
    extra = {}
    if "fit" in weights:
        extra = {"fit_source": source, "label": fit_label(total, fcfg)}
        # ASK_FULL_TEXT_PROMISE: agent004 decides whether to bring you a partial offer from its promise BEFORE the
        # incomplete-text cap. That cap pins a partial offer at partial_description_cap (54), just under gaps.min_score
        # (55), so without the uncapped score the "promising but incomplete" alert could never fire (real case: an
        # offer that scores 66.7 complete, capped to 54 once flagged incomplete, never reached you).
        extra["score_uncapped"] = round(100 * sum(weights[k] * (fit_uncapped if k == "fit" else comp[k]) for k in weights), 1)
        if source == "lecture":
            extra["requirements"] = fit["requirements"]
            extra["seniority"] = fit.get("seniority")
    return {"score": total, "components": {"values": comp, "notes": notes, "weights": weights, "decision": decision,
                                           **extra},
            "matched": [{"skill": s, "level": skills_p[s]} for s in matched], "missing": missing,
            "eliminated": bool(elim), "elimination_reasons": elim}


def load_fit(conn, offer_id: str, profile_hash: str) -> dict | None:
    """The stored reading of an offer against this CV version (offer_fits, written by agent004), or None.
    FULL_TEXT_IS_READ_AGAIN (question of the user 2026-12-08: « quand je colle l'offre, qu'est-ce qui change
    réellement ? »; the reading of the excerpt was kept and the pasted text never read): a reading older than the
    offer's text (text_updated_at, stamped by agent002 when the text is pasted or completed) no longer counts, so the
    offer goes back to the estimate and agent004 reads it again, first among the offers to read."""
    try:
        r = conn.execute("SELECT f.fit FROM offer_fits f JOIN offers o ON o.offer_id=f.offer_id WHERE f.offer_id=? "
                         "AND f.profile_hash=? AND (o.text_updated_at IS NULL OR f.read_at >= o.text_updated_at)",
                         (offer_id, profile_hash)).fetchone()
    except sqlite3.OperationalError:       # table not created yet (an old database before CV_FIT)
        return None
    return json.loads(r[0]) if r and r[0] else None


def project_gain(conn, offer_id: str, extra_skills: list[str], *, criteria: dict, words: dict, scoring: dict,
                 level: str = "working", upgrade: bool = False) -> dict | None:
    """PROJECT_GAIN (request of the user 2026-11-23: "le gain de % entre la version de CV optimale sans le projet et avec
    lui"): the same computation as the score, twice. 'Now' = your current profile, i.e. the best CV possible today (the
    CV check adds any profile skill the CV forgot); 'with' = your profile plus the project's skills at the 'working'
    level, as once the project is done and added to your profile. Estimation, computed by the program."""
    import copy
    prof = conn.execute("SELECT * FROM profile_versions ORDER BY created_at DESC LIMIT 1").fetchone()
    o = conn.execute("SELECT * FROM offers WHERE offer_id=?", (offer_id,)).fetchone()
    if not prof or not o:
        return None
    d = conn.execute("SELECT COALESCE(user_override, decision) FROM experience_decisions WHERE offer_id=? "
                     "ORDER BY profile_hash=? DESC, decided_at DESC LIMIT 1", (offer_id, prof["profile_hash"])).fetchone()
    decision = d[0] if d else "review"
    terms = {k: [] for k in words["term_kinds"]}
    for r in conn.execute("SELECT kind, value FROM search_terms WHERE profile_hash=?", (prof["profile_hash"],)):
        terms[r[0]].append(r[1])
    profile = json.loads(prof["summary"])
    fit = load_fit(conn, offer_id, prof["profile_hash"])
    now = score_offer(dict(o), decision, terms, profile, criteria, words, scoring, fit=fit)
    with_p = copy.deepcopy(profile)
    cur = with_p.get("skills", {})
    # a new skill at `level`; with upgrade=True (a reinforcement project) a skill you have is raised to `level`
    with_p["skills"] = {**cur, **{fold(x): level for x in extra_skills
                                  if fold(x) not in cur or (upgrade and LEVEL_WEIGHT[level] > LEVEL_WEIGHT[cur[fold(x)]])}}
    extra_terms = [[fold(x), *words["skill_lexicon"].get(fold(x), []), *profile.get("aliases", {}).get(fold(x), [])]
                   for x in extra_skills]
    later = score_offer(dict(o), decision, terms, with_p, criteria, words, scoring, fit=fit, extra_terms=extra_terms)

    def cov(sc):
        n = len(sc["matched"]) + len(sc["missing"])
        return round(100 * len(sc["matched"]) / n) if n else 100
    return {"skills": list(extra_skills), "coverage_now": cov(now), "coverage_with": cov(later),
            "coverage_gain": cov(later) - cov(now), "score_now": now["score"], "score_with": later["score"],
            "score_gain": round(later["score"] - now["score"], 1), "still_missing": later["missing"],
            "eliminated": bool(later["eliminated"])}


def offers_gain(conn, offer_ids: list[str], skills: list[str], *, criteria: dict, words: dict, scoring: dict,
                level: str = "working", upgrade: bool = False) -> dict:
    """PROJECT_GAIN over several offers: how many offers the project improves and by how much (score points)."""
    per = []
    for oid in offer_ids:
        g = project_gain(conn, oid, skills, criteria=criteria, words=words, scoring=scoring, level=level, upgrade=upgrade)
        if g and g["score_gain"] > 0:
            t = conn.execute("SELECT title, company FROM offers WHERE offer_id=?", (oid,)).fetchone()
            per.append({"offer_id": oid, "title": t[0], "company": t[1], "score_now": g["score_now"],
                        "score_with": g["score_with"], "score_gain": g["score_gain"], "coverage_gain": g["coverage_gain"]})
    per.sort(key=lambda x: (-x["score_gain"], -x["score_with"]))
    return {"offers": len(per), "avg_score_gain": round(sum(x["score_gain"] for x in per) / len(per), 1) if per else 0.0,
            "max_score_gain": max((x["score_gain"] for x in per), default=0.0), "top": per[:10]}


def coverage_lines(cov: dict) -> list[str]:
    """French lines: the offers a project improves."""
    if not cov.get("offers"):
        return ["- Aucune autre offre favorable n'en profiterait pour l'instant."]
    out = [f"- Ce projet améliore **{cov['offers']} offre(s) favorable(s)** : +{cov['avg_score_gain']:.1f} points de score "
           f"en moyenne, jusqu'à +{cov['max_score_gain']:.0f}"]
    out += [f"- {x['title'][:70]}" + (f" · {x['company']}" if x.get("company") else "") +
            f" : {x['score_now']:.0f} → {x['score_with']:.0f}" for x in cov["top"]]
    if cov["offers"] > len(cov["top"]):
        out.append(f"- … et {cov['offers'] - len(cov['top'])} autre(s)")
    return out


def gain_lines(g: dict) -> list[str]:
    """French lines of the gain, for the brief, the offer page and the application package."""
    return [f"- Couverture des compétences de l'offre par ton CV optimal : **{g['coverage_now']} %** sans le projet, "
            f"**{g['coverage_with']} %** avec lui (**{g['coverage_gain']:+d} points**)",
            f"- Score de l'offre : {g['score_now']:.0f} sans le projet, {g['score_with']:.0f} avec lui "
            f"({g['score_gain']:+.0f} points)",
            "- Compétences encore manquantes après le projet : " + (", ".join(g["still_missing"]) or "aucune"),
            "- Estimation calculée par le programme : les compétences du projet comptées au niveau « pratique », "
            "une fois le projet réalisé et ajouté à ton profil."]
