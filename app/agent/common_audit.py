"""FIT_AUDIT (user decision 2026-12-08, option 3): what checks our readings of the offers.

- parse_hellowork: a HelloWork CV review that YOU paste on the offer page (HelloWork forbids automated use: job_pilot
  never opens it) → verdict, missing items, strong points;
- compare_reference: that review against our reading, by the program: score offset, same verdict or not, each
  HelloWork gap matched to our requirements (divergence when we say « oui » where HelloWork says missing);
- calibration: the offset over all your references, and the label thresholds that would remove it.
Used by agent012 (owner of fit_references, fit_checks, fit_audits) and by the web pages (read-only)."""
from __future__ import annotations

import re

from app.agent import fold

VERDICT = re.compile(r"\b(tres compatible|moyennement compatible|peu compatible|pas compatible|incompatible|compatible)\b")
PERCENT = re.compile(r"(?<![\d,.])(\d{1,3}) ?%")
STOP = set("avec dans pour vous votre votres offre poste cette sont plus moins etre avoir leur leurs entre "
           "experience professionnelle demande demandee requise mentionne mentionnee explicitement egalement "
           "notamment ainsi comme mais aussi tres bien".split())


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9+#]{5,}", fold(text or "")) if w not in STOP}


def parse_hellowork(text: str, label_scores: dict) -> dict:
    """The verdict (first compatibility wording), a percentage when the review gives one, and the sentences under
    « Éléments manquants » and « Points forts » (headings and short lines left out). Raises ValueError without verdict."""
    t = text or ""
    ft = fold(t)
    m = VERDICT.search(ft)
    if not m:
        raise ValueError("Aucun verdict de compatibilité trouvé dans le texte collé (« Peu compatible », "
                         "« Compatible »...). Colle la revue HelloWork complète.")
    label = m.group(1).replace("tres", "très")
    pct = PERCENT.search(t)
    score = float(pct.group(1)) if pct and 0 <= int(pct.group(1)) <= 100 else float(label_scores.get(label, 50))
    missing, strong, part = [], [], None
    for line in t.splitlines():
        s = line.strip(" \t-•*·")
        fs = fold(s)
        if fs.startswith("elements manquants"):
            part = missing
            continue
        if fs.startswith("points forts"):
            part = strong
            continue
        if fs.startswith(("voir moins", "voir plus")):
            continue
        if part is not None and len(s) >= 40:
            part.append(s)
    return {"label": label, "score": score, "score_given": bool(pct), "missing": missing, "strengths": strong}


def best_requirement(sentence: str, requirements: list[dict]) -> tuple[dict | None, int]:
    """Our requirement that shares the most significant words with a HelloWork sentence (at least 2)."""
    ws = _words(sentence)
    best, n = None, 0
    for r in requirements:
        k = len(ws & _words(f"{r.get('label')} {r.get('quote')}"))
        if k > n:
            best, n = r, k
    return (best, n) if n >= 2 else (None, n)


def compare_reference(ref: dict, our_score: float | None, our_label: str | None, requirements: list[dict]) -> dict:
    """Program comparison of one HelloWork review with our reading."""
    out = {"hellowork_label": ref["label"], "hellowork_score": ref["score"], "our_score": our_score,
           "our_label": (our_label or "").lower() or None,
           "offset": round(our_score - ref["score"], 1) if our_score is not None else None,
           "same_verdict": (our_label or "").lower() == ref["label"] if our_label else None,
           "divergences": [], "unseen": [], "agreed": 0}
    for s in ref.get("missing") or []:
        r, _ = best_requirement(s, requirements)
        if r is None:
            out["unseen"].append(s)
        elif r.get("match") == "oui":
            out["divergences"].append({"hellowork": s, "ours": r.get("label"), "match": "oui"})
        else:
            out["agreed"] += 1
    return out


def calibration(offsets: list[float], labels: list, cfg: dict) -> dict:
    """Mean offset (ours minus HelloWork) and, when it is systematic, the label thresholds that would remove it."""
    n = len(offsets)
    if not n:
        return {"references": 0, "mean_offset": None, "proposal": None}
    mean = round(sum(offsets) / n, 1)
    proposal = None
    if n >= cfg.get("min_references", 4) and abs(mean) > cfg.get("max_offset_points", 8):
        proposal = [[0 if low == 0 else max(1, min(99, round(low + mean))), label] for low, label in labels]
    return {"references": n, "mean_offset": mean, "proposal": proposal}


def package_review(folder, requirements: list[dict] | None, profile: dict | None, english: dict | None = None) -> dict | None:
    """CV_REVIEW of one application package, for the « Contrôle du CV personnalisé » panel (proposal of the user
    2026-12-08): the skill coverage agent006 measured on the final PDF text (checks.json, offer_match) and the
    requirements of the reading of the offer against that same text (common_fit.cv_review). None without a CV text."""
    import json
    from pathlib import Path

    from app.agent.common_fit import cv_review
    folder = Path(folder)
    if not (folder / "cv.txt").is_file():
        return None
    out = {"match": None, "review": None, "language": "fr"}
    try:
        checks = json.loads((folder / "checks.json").read_text(encoding="utf-8"))
        out |= {"match": checks.get("offer_match"), "language": checks.get("language") or "fr"}
    except (OSError, ValueError):
        pass
    if out["language"] == "en" and profile and english:      # the reading cites the lines of the French profile
        from app.agent.common_language import in_order_of
        profile = in_order_of(profile, english)
    if requirements and profile:
        out["review"] = cv_review((folder / "cv.txt").read_text(encoding="utf-8"), requirements, profile)
    return out
