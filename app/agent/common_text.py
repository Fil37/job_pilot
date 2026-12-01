"""Text helpers on job titles and company names (shared by agent002, agent005, agent006; moved out of agent002 on
2026-11-23)."""
from __future__ import annotations

import re
import unicodedata

from app.agent import fold


LEGAL = r"\b(sas|sasu|sa|sarl|eurl|sca|gmbh|ltd|inc|group|groupe|france)\b"


GENDER = r"\(?\b[hf]\s*/\s*[fh]\b\)?|\(?\bf\s*/\s*h\b\)?|\(?\bm\s*/\s*f\b\)?|\(?\bw\s*/\s*m\b\)?|\bh/f/x\b"


GENERIC_TITLE_WORDS = {"ingenieur", "engineer", "developpeur", "developer", "concepteur", "conception", "test", "tests",
                       "et", "de", "des", "en", "logiciel", "software", "systeme", "systemes", "system", "design",
                       "developpement", "validation", "essais", "h/f", "f/h", "senior", "junior", "lead",
                       # TITLE_DOMAIN_TOKENS (real case 2026-11-23, Arbeitnow: "Digital Designer" and "digital marketing"
                       # kept through 'digital design engineer'): words that also name marketing / IT transformation jobs
                       "digital", "numerique"}


def domain_tokens(titles: list[str]) -> set[str]:
    """Distinctive words of your titles: 'electronique', 'embarque', 'fpga', 'firmware', 'hardware'..."""
    words = {w.rstrip("s") for t in titles for w in re.split(r"[^a-z0-9+#]+", fold(t)) if len(w) >= 4}
    return words - {g.rstrip("s") for g in GENERIC_TITLE_WORDS}


DOWNLOAD_KINDS = {"cv.pdf": "CV", "letter.pdf": "Lettre", "letter.txt": "Lettre", "cv.tex": "CV"}


def _file_part(text: str, limit: int) -> str:
    """ASCII words joined by '-' (accents removed, case kept), cut at a word boundary."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    words = re.findall(r"[A-Za-z0-9+#]+", text)
    out = ""
    for w in words:
        nxt = f"{out}-{w}" if out else w
        if len(nxt) > limit:
            break
        out = nxt
    return out or (words[0][:limit] if words else "")


def download_name(stored: str, full_name: str, company: str, title: str) -> str:
    """PACKAGE_FILE_NAME (user request 2026-12-01: the CV downloaded as "cv.pdf" told the recruiter nothing): the name
    given to a downloaded package file, "CV_<Nom>_<Entreprise>_<Poste>.pdf". The stored file keeps its name (cv.pdf):
    only the download is named. Gender marks (H/F) and legal forms (SAS...) are left out; an empty part is skipped."""
    kind = DOWNLOAD_KINDS.get(stored)
    if not kind:
        return stored
    company = re.sub(LEGAL, " ", company or "", flags=re.I)
    title = re.sub(GENDER, " ", title or "", flags=re.I)
    parts = [kind, _file_part(full_name, 40), _file_part(company, 30), _file_part(title, 50)]
    return "_".join(p for p in parts if p) + "." + stored.rsplit(".", 1)[1]


# =========================================================================== application texts (agent006)
WORD = re.compile(r"[\w+#/.-]+")


def _words(text: str) -> list[str]:
    from app.agent import fold
    return [w.strip(".-/") for w in WORD.findall(fold(text)) if w.strip(".-/")]


def copied_phrases(text: str, source: str, n: int) -> list[str]:
    """NO_COPY: the passages of `text` written in `source` word for word over at least `n` consecutive words (case,
    accents and punctuation ignored), longest first, as they read in `text` (folded)."""
    a, b = _words(text), _words(source)
    grams = {tuple(b[i:i + n]) for i in range(len(b) - n + 1)}
    out, i = [], 0
    while i <= len(a) - n:
        if tuple(a[i:i + n]) in grams:
            j = i + n
            while j < len(a) and tuple(a[j - n + 1:j + 1]) in grams:
                j += 1
            out.append(" ".join(a[i:j]))
            i = j
        else:
            i += 1
    return sorted(set(out), key=len, reverse=True)


def sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]


def _fold_keep_length(text: str) -> str:
    """Folded copy of `text` with the SAME length (index i of the copy is character i of the text)."""
    out = []
    for ch in text:
        f = "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c)).lower()
        out.append(f if len(f) == 1 else ch.lower()[:1] or ch)
    return "".join(out)


def find_term(text: str, term: str) -> tuple[int, int] | None:
    """(start, end) of the first whole-word occurrence of a folded `term` in `text` (accents and case ignored)."""
    m = re.search(rf"(?<![\w]){re.escape(term)}(?![\w])", _fold_keep_length(text))
    return (m.start(), m.end()) if m else None


def cv_wording(skill: str, cv_text: str, terms: list[str]) -> str:
    """The way your CV writes a skill: the first of its terms found in the CV text, as written there ('essais sur cible'
    for the lexicon key 'tests on target'); '' when the CV never writes it."""
    for t in terms:
        span = find_term(cv_text, t)
        if span:
            return cv_text[span[0]:span[1]]
    return ""


def bold_term(text: str, term: str) -> str:
    """REQUIREMENT_BOLD: **term** at its first occurrence outside an existing **bold** part; unchanged otherwise."""
    span = find_term(text, term)
    if not span:
        return text
    before = text[:span[0]]
    if before.count("**") % 2:                       # already inside a bold part
        return text
    return before + "**" + text[span[0]:span[1]] + "**" + text[span[1]:]
