"""Your profile file: loading, figures, corpus and fact checks, your skills.

Shared by agent001, agent004, agent006, agent007, agent010 (moved out of agent001 and agent006 on 2026-11-23)."""
from __future__ import annotations
import json
import os
import re
from pathlib import Path

import yaml

from app.agent import contains_term, fold
from app.agent.common_untrusted import visible_chars


# PROFILE_FIGURES_STANDALONE (real case 2026-11-21, your CV): numbers glued to a name are not figures
# ("i.MX93", "LPC55S69", "CRC-8", "INT8", "DE0-Nano") and "1 632 W" / "4 885" are ONE number each.
NUMBER = re.compile(r"(?<![A-Za-z0-9.\-])\d{1,3}(?:[ \u202f\u00a0]\d{3})+(?:[.,]\d+)?(?![A-Za-z0-9])"
                    r"|(?<![A-Za-z0-9.\-])\d+(?:[.,]\d+)?(?![A-Za-z0-9])")


def numbers(text: str) -> set[str]:
    return {re.sub(r"[ \u202f\u00a0]", "", n).replace(",", ".") for n in NUMBER.findall(text.replace("**", ""))}


def load_profile(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"profile file unreadable: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("profile file must be a mapping")
    return data


def plain(text: str) -> str:
    return str(text or "").replace("**", "")


def profile_corpus(profile: dict) -> str:
    """Every text of the profile: the only allowed source of figures and technologies."""
    parts = []

    def walk(v):
        if isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
        elif isinstance(v, (str, int, float)):
            parts.append(str(v))
    walk({k: v for k, v in profile.items() if k != "identity"})
    ident = profile.get("identity", {})
    parts += ident.get("headline_variants", []) + ident.get("tagline_variants", [])
    return plain(" \n ".join(parts))


def fact_problems(text: str, corpus: str, lexicon: dict) -> list[str]:
    """CV_FACTS_FROM_PROFILE: numbers and lexicon technologies of `text` that are absent from the profile corpus."""
    problems = []
    extra = sorted(numbers(text) - numbers(corpus))
    if extra:
        problems.append(f"figures not in the profile: {extra}")
    ft, fc = fold(plain(text)), fold(corpus)
    techs = sorted(k for k, terms in lexicon.items()
                   if any(contains_term(ft, t) for t in terms) and not any(contains_term(fc, t) for t in terms + [k]))
    if techs:
        problems.append(f"technologies not in the profile: {techs}")
    return problems


def novel_words(text: str, corpus: str, neutral=()) -> list[str]:
    """SUMMARY_WORDS_FROM_PROFILE (real case 2026-11-21, a real CV: the model added "avec un souci de robustesse
    et de maintenabilité", a claim absent from your profile): every meaningful word (7+ letters) of a model text must
    exist in the profile (singular / plural ignored).
    NEUTRAL_AND_SAME_FAMILY (audit 2026-12-27, 6 CVs lost their adapted summary for « habitude », « comprennent »,
    « accompagne »...): a word that claims nothing (`neutral`, words.json) or of the same family as a word of the profile
    (« intégrer » / « intégration ») is not an invention."""
    def bag(t):
        return {w.rstrip("s") for w in re.findall(r"[a-z]{7,}", fold(plain(t)))}
    known, plain_words = bag(corpus), {fold(w)[:6] for w in neutral}

    def family(w):
        return any(len(os.path.commonprefix([w, k])) >= max(6, min(len(w), len(k)) - 3) for k in known)
    return sorted(w for w in bag(text) - known if w[:6] not in plain_words and not family(w))


def own_skills(profile: dict, lexicon: dict | None = None) -> set[str]:
    """PROFILE_SKILLS_ONE_DEFINITION (2026-11-23: three agents computed it, slightly differently): your skills = the
    'skills' list + every skill proven by a line of an experience, a project or your education (+ the technologies
    written in the profile text, when agent001 computed them). Folded names."""
    own = {fold(s["name"]) for s in profile.get("skills") or []}
    own |= {fold(x) for sec in ("projects", "experiences", "education") for it in profile.get(sec) or []
            for b in it.get("bullets") or [] for x in b.get("skills") or []}
    own |= {fold(x) for x in profile.get("skills_written") or []}
    if lexicon:     # SKILL_FROM_PROFILE_TEXT computed here too (the profile file has no skills_written of its own):
        # real case 2026-12-01, Epsyl: "systèmes vidéo embarqué" asked, "Intégration des chaînes vidéo" in your CV
        text = fold(json.dumps({k: v for k, v in profile.items() if k != "identity"}, ensure_ascii=False))
        own |= {k for k, terms in lexicon.items() if any(contains_term(text, t) for t in terms)}
    return own


EXPERIENCE_KINDS_FR = {"job": ("mois d'emploi", "an(s) d'emploi"), "freelance": ("mois d'indépendant", "an(s) d'indépendant"),
                       "apprenticeship": ("mois d'alternance", "an(s) d'alternance"),
                       "internship": ("mois de stage", "an(s) de stage")}


def experience_text(profile: dict) -> str:
    """EXPERIENCE_FROM_PROFILE (external audit 2026-12-08: the prompts said « en stages uniquement » and « young
    graduate » whatever the profile): the candidate's experience in French, computed from the profile's experiences,
    kind by kind (overlaps inside a kind counted once). Example: « 10 mois de stage »."""
    from app.agent import month_index
    sets: dict[str, set[int]] = {}
    for e in profile.get("experiences") or []:
        try:
            a, b = month_index(str(e["start"])), month_index(str(e.get("end", "present")))
        except (KeyError, ValueError):
            continue
        sets.setdefault(e.get("kind") or "job", set()).update(range(a, b + 1))
    parts = []
    for kind, (m_label, y_label) in EXPERIENCE_KINDS_FR.items():
        n = len(sets.get(kind, ()))
        if n:
            parts.append(f"{n} {m_label}" if n < 24 else f"{n / 12:.1f}".replace(".", ",").replace(",0", "") + f" {y_label}")
    for kind, v in sets.items():
        if kind not in EXPERIENCE_KINDS_FR and v:
            parts.append(f"{len(v)} mois ({kind})")
    return ", ".join(parts) or "aucune expérience professionnelle déclarée"


def candidate_target(profile: dict, criteria: dict) -> dict:
    """PROMPTS_FROM_PROFILE (2026-11-23, for other users: the prompts said "junior embedded / electronics engineer"):
    who the candidate is, from HIS profile and criteria: headline, target roles, months of experience."""
    from app.agent import month_index
    months = 0
    for e in profile.get("experiences") or []:
        try:
            months += max(0, month_index(str(e.get("end", "present"))) - month_index(str(e["start"])) + 1)
        except (KeyError, ValueError):
            pass
    ident = profile.get("identity") or {}
    return {"headline": (ident.get("headline_variants") or [""])[0], "target_roles": list(criteria.get("roles") or []),
            "experience_months": months}


def pdf_bytes_to_text(data: bytes) -> str:
    """Text of a PDF (pdftotext, poppler-utils). Raises RuntimeError when the tool is missing or the file unreadable."""
    import shutil
    import subprocess
    import tempfile
    if not data.startswith(b"%PDF"):
        raise ValueError("This file is not a PDF.")
    if not shutil.which("pdftotext"):            # PDF_WITHOUT_POPPLER (online, apt may fail): pure Python
        import io
        from pypdf import PdfReader
        text = "\n".join(pg.extract_text() or "" for pg in PdfReader(io.BytesIO(data)).pages)
        if not text.strip():
            raise ValueError("No text could be read from this PDF (scanned image?).")
        return visible_chars(text)
    with tempfile.TemporaryDirectory() as folder:          # a closed file: Windows lets nobody else read an open one
        pdf = Path(folder) / "document.pdf"
        pdf.write_bytes(data)
        out = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", str(pdf), "-"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=60)
    if out.returncode != 0 or not out.stdout.strip():
        raise ValueError("No text could be read from this PDF (scanned image?).")
    return visible_chars(out.stdout)


def squash(text: str) -> str:
    """CV_IMPORT_VERBATIM comparison form: accents, case, hyphenation at line ends and spacing ignored."""
    t = re.sub(r"-\s*\n\s*", "", text or "")
    return re.sub(r"[^a-z0-9%+#]+", " ", fold(t)).strip()


def verbatim_in(sentence: str, source_squashed: str) -> bool:
    """True when the sentence is written (word for word, layout aside) in the source text."""
    s = squash(sentence.replace("**", ""))
    return bool(s) and s in source_squashed

