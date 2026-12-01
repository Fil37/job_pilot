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
