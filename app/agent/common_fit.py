"""CV_FIT (request of the user 2026-12-08: "tu es trop optimiste sur les scores, quand je compare avec l'outil de revue
de HelloWork on est loin des mêmes scores"; real case: Epsyl « Ingénieur Électronique Embarquée » 95 here, « Peu
compatible » on HelloWork). The fit of your CV to an offer, read like a recruiter:

- the model reads the WHOLE offer and lists its requirements (missions, techniques, experience, training, languages,
  soft skills), each with the exact words of the offer, and says for each whether a line of your CV shows it (yes /
  partly / no) with the ids of those lines;
- the program checks every quote (in the offer) and every CV id (in your CV), repairs what fails, then COMPUTES the fit:
  mandatory requirements weigh 2, wished ones 1; yes = 1, partly = 0.5, no = 0; a senior or experienced profile asked
  while you count less than settings.scoring.fit.junior_below_years years lowers it. The model never gives a number.

Used by agent004 (reads and stores), common_scoring (score), agent006/agent007/web (project gain)."""
from __future__ import annotations

import re

from app.agent import contains_term, fold
from app.agent.common_profile import experience_text, plain

CATEGORIES = ("technique", "experience", "mission", "formation", "langue", "savoir_etre")
IMPORTANCE = {"obligatoire": 2.0, "souhaite": 1.0}
MATCH = {"oui": 1.0, "partiel": 0.5, "non": 0.0}
SENIORITY = ("debutant", "junior", "confirme", "senior", "non_precise")

FIT_PROMPT = (
    "You are a strict French recruiter comparing ONE candidate CV with ONE job offer, like a CV review tool. "
    "Read the whole offer (missions AND profile). List its requirements: every mission the hire must be able to do, "
    "every technique or tool, every experience (duration, context, industry), training, language and soft skill. "
    "Between 6 and 15 requirements; merge close ones; skip company presentation and benefits. For each requirement "
    "answer: 'quote' = the exact words of the offer (copy, 3 to 20 words, no paraphrase); 'label' = a short French label; "
    "'category' in technique|experience|mission|formation|langue|savoir_etre; 'importance' = obligatoire (asked, "
    "mastered, required, a mission of the job) or souhaite (a plus, appreciated, ideally); 'match' = oui only when a CV "
    "line shows it directly at the level asked; partiel when the CV shows something close, or only in internships or "
    "academic projects while the offer asks for professional, industrial, significant or mastered experience; non when "
    "no CV line shows it; 'cv' = the ids of the CV lines that prove it (empty for non); 'why' = one short French "
    "sentence. Rules: the candidate's professional experience is given in 'experience_professionnelle' (years counted "
    "for this offer, and the kinds: jobs, internships, apprenticeships): a requirement of years or of a significant, "
    "confirmed or senior experience above it is non (partiel only when within one year). A soft skill is at most partiel unless a CV line gives a concrete example. Leading, "
    "coaching or supporting teams is non unless a CV line shows it. Never use knowledge outside the CV. Also give "
    "'seniority' = {'level': debutant|junior|confirme|senior|non_precise, 'quote': exact words of the offer or ''} for "
    "the level the offer asks (an 'ingénieur expérimenté', a 'significant experience' is confirme). Answer JSON only: "
    "{\"seniority\": {...}, \"requirements\": [{\"quote\", \"label\", \"category\", \"importance\", \"match\", \"cv\", "
    "\"why\"}]}.")


def squash(text: str) -> str:
    """Folded, letters and digits only, single spaces: the form a quote is searched in."""
    t = plain(text).replace("œ", "oe").replace("Œ", "Oe").replace("æ", "ae")   # the model writes « cœur » (common_llm)
    return re.sub(r"[^a-z0-9+#]+", " ", fold(t)).strip()


def cv_lines(profile: dict) -> dict[str, str]:
    """{id: text} of every CV line the model may cite (identity, contact and links are never sent)."""
    out: dict[str, str] = {}
    for i, s in enumerate(profile.get("summary_variants") or [], 1):
        out[f"S{i}"] = f"Résumé : {plain(s)}"
        break
    for i, e in enumerate(profile.get("education") or [], 1):
        out[f"F{i}"] = f"Formation : {plain(e.get('degree'))}, {plain(e.get('school'))} ({e.get('start')} à {e.get('end')})"
        for j, b in enumerate(e.get("bullets") or [], 1):
            out[f"F{i}.{j}"] = plain((b.get("variants") or [""])[0])
    kinds = {"internship": "Stage", "apprenticeship": "Alternance", "job": "Emploi", "freelance": "Indépendant"}
    for i, e in enumerate(profile.get("experiences") or [], 1):
        kind = kinds.get(e.get("kind"), "Expérience")
        out[f"E{i}"] = (f"{kind} : {plain(e.get('role'))} chez {plain(e.get('company'))}, "
                        f"{plain(e.get('dates_text') or str(e.get('start')) + ' à ' + str(e.get('end')))}")
        for j, b in enumerate(e.get("bullets") or [], 1):
            out[f"E{i}.{j}"] = plain((b.get("variants") or [""])[0])
    for i, p in enumerate(profile.get("projects") or [], 1):
        kind = "Projet personnel" if p.get("kind") == "personal" else "Projet académique"
        out[f"P{i}"] = f"{kind} : {plain(p.get('name'))} ({plain(p.get('tags'))})"
        for j, b in enumerate(p.get("bullets") or [], 1):
            out[f"P{i}.{j}"] = plain((b.get("variants") or [""])[0])
    for i, g in enumerate(profile.get("skill_groups") or [], 1):
        out[f"C{i}"] = f"Compétences, {plain(g.get('label'))} : {plain(g.get('text'))}"
    for i, lang in enumerate(profile.get("languages") or [], 1):
        out[f"L{i}"] = f"Langue : {plain(lang.get('name'))}, {plain(lang.get('level'))}"
    for i, z in enumerate(profile.get("certifications") or [], 1):
        out[f"Z{i}"] = f"Certification : {plain(z)}"
    return out


def fit_payload(offer: dict, profile: dict, candidate_years: float, max_chars: int) -> dict:
    return {"offer": {"title": offer.get("title"), "company": offer.get("company"),
                      "text": (offer.get("description") or "")[:max_chars]},
            "cv": cv_lines(profile),
            # EXPERIENCE_FROM_PROFILE (audit 2026-12-08): the kinds come from YOUR profile, never assumed
            "experience_professionnelle": f"{candidate_years:g} an(s) comptés pour cette offre ; détail : ".replace(".", ",")
                                          + experience_text(profile)}


def fit_problems(ans, offer: dict, lines: dict) -> list[str]:
    """Defects of a model answer (each named for the correction re-send)."""
    if not isinstance(ans, dict) or not isinstance(ans.get("requirements"), list):
        return ["the answer must be a JSON object with a 'requirements' list"]
    probs = []
    reqs = ans["requirements"]
    if not 4 <= len(reqs) <= 20:
        probs.append(f"{len(reqs)} requirements, expected 6 to 15")
    text = squash(f"{offer.get('title')}\n{offer.get('description')}")
    for k, r in enumerate(reqs):
        if not isinstance(r, dict):
            probs.append(f"requirement {k} is not an object")
            continue
        q = squash(r.get("quote") or "")
        if not q or q not in text:
            probs.append(f"requirement {k}: quote « {r.get('quote')} » is not copied word for word from the offer")
        if r.get("category") not in CATEGORIES:
            probs.append(f"requirement {k}: category must be one of {', '.join(CATEGORIES)}")
        if r.get("importance") not in IMPORTANCE:
            probs.append(f"requirement {k}: importance must be obligatoire or souhaite")
        if r.get("match") not in MATCH:
            probs.append(f"requirement {k}: match must be oui, partiel or non")
        refs = r.get("cv") if isinstance(r.get("cv"), list) else []
        bad = [x for x in refs if x not in lines]
        if bad:
            probs.append(f"requirement {k}: unknown CV ids {bad}")
        if r.get("match") in ("oui", "partiel") and not [x for x in refs if x in lines]:
            probs.append(f"requirement {k}: match {r.get('match')} needs the ids of the CV lines that prove it")
    sen = ans.get("seniority")
    if not isinstance(sen, dict) or sen.get("level") not in SENIORITY:
        probs.append("seniority.level must be one of " + ", ".join(SENIORITY))
    return probs


def repair_fit(ans, offer: dict, lines: dict) -> dict | None:
    """REPAIR_BY_PROGRAM: a requirement whose quote is not in the offer is dropped; unknown CV ids are dropped; a
    yes / partly without a valid CV line becomes no; an unknown seniority is 'non_precise'. Never invents."""
    if not isinstance(ans, dict) or not isinstance(ans.get("requirements"), list):
        return None
    text = squash(f"{offer.get('title')}\n{offer.get('description')}")
    keep = []
    for r in ans["requirements"]:
        if not isinstance(r, dict) or not squash(r.get("quote") or "") or squash(r["quote"]) not in text:
            continue
        if r.get("category") not in CATEGORIES or r.get("importance") not in IMPORTANCE or r.get("match") not in MATCH:
            continue
        refs = [x for x in (r.get("cv") if isinstance(r.get("cv"), list) else []) if x in lines]
        r = {**r, "cv": refs}
        if r["match"] != "non" and not refs:
            r = {**r, "match": "non", "why": (r.get("why") or "") + " (aucune ligne du CV citée)"}
        keep.append(r)
    sen = ans.get("seniority") if isinstance(ans.get("seniority"), dict) else {}
    if sen.get("level") not in SENIORITY:
        sen = {"level": "non_precise", "quote": ""}
    return {**ans, "requirements": keep[:20], "seniority": sen}


def fit_value(fit: dict, cfg: dict, extra_terms: list[list[str]] | None = None) -> tuple[float, str]:
    """(value between 0 and 1, French note), computed by the program. extra_terms: for a project gain, the terms of the
    project's skills; a requirement not met whose quote or label names one of them counts as met."""
    num = den = 0.0
    n_ok = n_part = n_no = 0
    for r in fit.get("requirements") or []:
        w = IMPORTANCE.get(r.get("importance"), 1.0)
        m = r.get("match")
        if extra_terms and m != "oui":
            words = fold(f"{r.get('quote')} {r.get('label')}")
            if any(any(contains_term(words, fold(t)) for t in terms) for terms in extra_terms):
                m = "oui"
        v = MATCH.get(m, 0.0)
        num += w * v
        den += w
        n_ok += m == "oui"
        n_part += m == "partiel"
        n_no += m == "non"
    if not den:
        return 0.0, "aucune exigence lue"
    value = num / den
    note = f"{n_ok} exigence(s) remplie(s), {n_part} en partie, {n_no} manquante(s)"
    level = (fit.get("seniority") or {}).get("level")
    factor = (cfg.get("seniority_factor") or {}).get(level)
    if factor and (fit.get("candidate_years") or 0) < cfg.get("junior_below_years", 3):
        value *= factor
        q = (fit.get("seniority") or {}).get("quote")
        note += f" ; profil {'confirmé' if level == 'confirme' else level} demandé" + (f" (« {q} »)" if q else "")
    return round(value, 4), note


def fit_label(score: float, cfg: dict) -> str:
    for low, label in cfg.get("labels") or []:
        if score >= low:
            return label
    return ""


def estimate_value(matched_weight: float, n_detected: int, decision: str, cfg: dict) -> float:
    """FIT_ESTIMATE: before the offer is read, a careful estimate from the lexicon skills: few detected skills say
    little, so the coverage is pulled toward a prior (1 skill of 1 no longer gives 100 %)."""
    prior, k = cfg.get("estimate_prior", 0.4), cfg.get("estimate_strength", 3)
    v = (matched_weight + prior * k) / (n_detected + k)
    return round(v * (cfg.get("estimate_decision_factor") or {}).get(decision, 1.0), 4)


def cv_line_forms(profile: dict) -> dict[str, list[str]]:
    """{id: [texts]} of the same ids as cv_lines, with every wording a generated CV may print for that line (every
    variant of a bullet; for a heading, the names a CV shows: degree and school, role and company, project name)."""
    out: dict[str, list[str]] = {}
    if profile.get("summary_variants"):
        out["S1"] = [plain(x) for x in profile["summary_variants"]]
    for i, e in enumerate(profile.get("education") or [], 1):
        out[f"F{i}"] = [plain(e.get("degree")), plain(e.get("school"))]
        for j, b in enumerate(e.get("bullets") or [], 1):
            out[f"F{i}.{j}"] = [plain(v) for v in b.get("variants") or []]
    for i, e in enumerate(profile.get("experiences") or [], 1):
        out[f"E{i}"] = [plain(e.get("role")), plain(e.get("company"))]
        for j, b in enumerate(e.get("bullets") or [], 1):
            out[f"E{i}.{j}"] = [plain(v) for v in b.get("variants") or []]
    for i, p in enumerate(profile.get("projects") or [], 1):
        out[f"P{i}"] = [plain(p.get("name"))]
        for j, b in enumerate(p.get("bullets") or [], 1):
            out[f"P{i}.{j}"] = [plain(v) for v in b.get("variants") or []]
    for i, g in enumerate(profile.get("skill_groups") or [], 1):
        out[f"C{i}"] = [x.strip() for x in re.split(r"[,;·]", plain(g.get("text"))) if x.strip()]
    for i, lang in enumerate(profile.get("languages") or [], 1):
        out[f"L{i}"] = [plain(lang.get("name"))]
    for i, z in enumerate(profile.get("certifications") or [], 1):
        out[f"Z{i}"] = [plain(z)]
    return out


def proving_lines(ids: list[str]) -> list[str]:
    """The lines that really prove a requirement: the bullets and detail lines cited; a heading (E1, F1, P1: role,
    school, project name, always printed) proves it only when nothing more precise is cited."""
    precise = [x for x in ids if not re.fullmatch(r"[EFP]\d+", x)]
    return precise or ids


def line_in_cv(forms: list[str], cv: str, line_id: str = "") -> bool:
    """A CV line is in the generated CV when one of its wordings is there word for word, or most of its significant
    words are (the CV may cut a bullet). A heading: one of its names; a skill group: half of its items."""
    words_cv = set(cv.split())
    if line_id.startswith("C"):
        items = [squash(f) for f in forms if squash(f)]
        return bool(items) and sum(f" {i} " in f" {cv} " for i in items) >= len(items) / 2
    for f in forms:
        s = squash(f)
        if not s:
            continue
        if f" {s} " in f" {cv} ":
            return True
        sig = {w for w in s.split() if len(w) >= 5}
        if len(sig) >= 3 and len(sig & words_cv) >= 0.7 * len(sig):
            return True
    return False


def cv_review(cv_text: str, requirements: list[dict], profile: dict) -> dict:
    """CV_REVIEW (proposal of the user 2026-12-08: « afficher automatiquement une revue Job Pilot du CV généré »): the
    requirements of the reading of the offer against the FINAL CV (PDF text), by the program, no model.
    shown = met (oui / partiel) and a line that proves it is in this CV; not_shown = your profile proves it but this
    CV left the proving lines out; missing = no line of your profile shows it."""
    cv = squash(cv_text)
    forms = cv_line_forms(profile)
    out = {"shown": [], "not_shown": [], "missing": []}
    for r in requirements or []:
        item = {"label": r.get("label"), "quote": r.get("quote"), "match": r.get("match"),
                "importance": r.get("importance")}
        if r.get("match") not in ("oui", "partiel"):
            out["missing"].append(item)
        elif any(line_in_cv(forms.get(x, []), cv, x) for x in proving_lines(r.get("cv") or [])):
            out["shown"].append(item)
        else:
            out["not_shown"].append({**item, "lines": [x for x in r.get("cv") or []]})
    met = len(out["shown"]) + len(out["not_shown"])
    out["shown_share"] = round(100 * len(out["shown"]) / met) if met else None
    return out
