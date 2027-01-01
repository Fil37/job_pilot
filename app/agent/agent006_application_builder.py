"""agent006 — application builder.

Objective        : build the application package of ONE offer you retained: a one-page LaTeX CV tailored to the
                   offer (PDF), a cover letter when the offer asks for one, the offer link, the points of attention
                   and the company sheet; record the application as 'ready' in the tracking table.
Scope            : order the bullets and projects by relevance to the offer (computed), let the model propose the
                   headline, the tagline, the profile paragraph and the project order (ids only), check every
                   figure and technology against your profile file, compile, fit on one page, check the extracted
                   text (ATS).
Out of scope     : NEVER sends anything (you read, edit and send yourself), never writes a figure, technology or
                   experience that is not in app/instance/profile.yaml, never edits your profile, never scores or
                   filters offers (agents 003/004), never researches the company (agent005).
Inputs           : params.offer_id; profile file; app/assets/cv_template.tex (+ letter_template.tex); offer, score,
                   experience decision.
Outputs          : app/instance/runs/<run_id>/application_<offer_id>/ (cv.tex, cv.pdf, cv.txt, letter.*, package.md,
                   checks.json); applications row (status ready).
Tools            : DeepSeek (settings.llm, JSON only, at most 3 correction re-sends per text); Tectonic --untrusted
                   (no shell escape); pdfinfo / pdftotext.
Data read        : offers, scores, experience_decisions, profile file, templates.
Data written     : applications (owner), the package folder of this run.
Success criteria : CV_FACTS_FROM_PROFILE, CV_ONE_PAGE and CV_ATS_TEXT pass; LETTER_FACTS_FROM_PROFILE when a letter
                   is written.
Cost limits      : the run Budget; 1 call for the CV texts (+ up to 3 corrections), 1 for the letter (+ up to 3).
Time limits      : settings.latex.timeout_s per compilation, settings.latex.max_fit_iterations compilations.
Error policy     : model unavailable or still wrong after 3 corrections → the program uses your own wordings from the
                   profile (logged 'corrected'); compilation failure → failed (software_failure) with the log tail;
                   no page fit → partial with the reason, the PDF is kept for you to decide.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import jinja2

from app.agent.common_llm import (FRENCH_STYLE, no_em_dash, ask_with_corrections)  # noqa: F401 - shared, see common_llm.py
from app.agent.common_profile import (load_profile, own_skills, plain, profile_corpus, fact_problems, novel_words)  # noqa: F401 - shared, see common_profile.py
from app.agent.common_company import (company_lines)  # noqa: F401 - shared, see common_company.py
from app.agent import (NotFound, ROOT, BaseAgent, RunContext, db_connect, contains_term, decode_row, envelope, fold, make_llm, sha, upsert,
                       utc_now)
from app.agent import supervision as sv
from app.agent.common_scoring import accepted_instead, gain_lines, offer_skills, project_gain
from app.agent.common_profile import experience_text, numbers
from app.agent.common_language import (LABELS, NAMES, dates_text, experience_text_en, in_language, letter_date, month_text,
                                       offer_language, own_profile, pair_state, text_language)
from app.agent.common_text import GENDER, bold_term, copied_phrases, cv_wording, find_term, sentences

SKILLS = [
    {"skill_id": "SK_CV_TAILOR", "version": "1", "status": "proposed",
     "objective": "Choisir projets, lignes et compétences, adapter le titre et le paragraphe de profil, compiler le PDF.",
     "summary": "Lignes et projets classés selon les compétences partagées avec l'offre (calculé). DeepSeek propose "
                "le titre, l'accroche, le paragraphe de profil et l'ordre des projets ; le programme les vérifie. "
                "Compilé avec Tectonic --untrusted. Dossier listé sur la page de l'offre."},
    {"skill_id": "SK_CV_FACTCHECK", "version": "1", "status": "proposed",
     "objective": "Vérifier que chaque chiffre et chaque technologie du CV existe dans le fichier profil.",
     "summary": "Contrôle CV_FACTS_FROM_PROFILE : les nombres et les technologies du texte complet du CV doivent "
                "figurer dans profile.yaml. Un texte du modèle en défaut lui est renvoyé avec le défaut et les "
                "valeurs permises (3 fois au plus), puis remplacé par ta propre formulation."},
    {"skill_id": "SK_ATS_CHECK", "version": "2", "status": "proposed",
     "objective": "Vérifier que le CV tient sur une page et que son texte est lisible par les logiciels de tri.",
     "summary": "Contrôles CV_ONE_PAGE (pdfinfo ; espacements resserrés, puis moins de projets) et CV_ATS_TEXT "
                "(pdftotext retrouve ton nom, ton e-mail, chaque section et chaque ligne, sans caractère illisible, sans "
                "ligature ni mot coupé en fin de ligne)."},
    {"skill_id": "SK_CV_OFFER_MATCH", "version": "1", "status": "proposed",
     "objective": "Contrôler la correspondance du CV final avec l'offre, comme un logiciel de tri.",
     "summary": "Sur le texte du PDF : taux de couverture des compétences demandées, compétences de ton profil oubliées "
                "(ajoutées par le programme dans « Également » si le CV tient sur une page), compétences absentes de ton "
                "profil (jamais ajoutées), intitulé de l'offre repris dans ton titre. Contrôle CV_OFFER_MATCH. Section "
                "« Correspondance du CV avec l'offre » du dossier."},
    {"skill_id": "SK_COVER_LETTER", "version": "2", "status": "proposed",
     "objective": "Rédiger la lettre de motivation sur le même principe quand l'offre la demande.",
     "summary": "Écrite seulement si l'offre mentionne une lettre (ou à ta demande) ; 3 paragraphes courts tirés des "
                "faits de ton profil ; contrôles LETTER_FACTS_FROM_PROFILE, NO_OFFER_COPY (jamais 6 mots de l'annonce), "
                "NO_OVERCLAIM, LETTER_CONCRETE (chaque compétence propre à l'offre prouvée, un résultat chiffré), "
                "LETTER_LOCATION ; ce que le modèle ne corrige pas, le programme le corrige. Date, ville de l'entreprise, "
                "objet sans tiret long."},
    {"skill_id": "SK_CV_OFFER_FOCUS", "version": "1", "status": "proposed",
     "objective": "Mettre en avant dans le CV ce que l'offre demande et que ton profil prouve, sans copier ni gonfler.",
     "summary": "Contrôles HEADER_OFFER_REQUIREMENTS (titre, accroche ou résumé citent chaque compétence demandée), "
                "TAGLINE_CV_WORDS (accroche en français, comme dans ton CV), SUMMARY_NO_REPEAT, NO_OFFER_COPY, "
                "NO_OVERCLAIM, REQUIREMENT_BOLD, CV_LOCATION_FOR_OFFER (pas d'autre ville que celle de l'offre). "
                "Audit du 2026-12-01 (Epsyl)."},
]

AGENT_ID = "agent006"
CHECKS = [
    ("CV_FACTS_FROM_PROFILE", "chaque chiffre et chaque technologie du CV figure dans profile.yaml", "rule of the user (no invented content)"),
    ("CV_ONE_PAGE", "le CV tient sur une page", "rule of the user"),
    ("CV_OFFER_MATCH", "le texte final du CV reprend chaque compétence demandée par l'offre que ton profil contient",
     "demande de l'utilisateur 2026-11-23 : « un QA qui examine le score du CV généré avec l'offre »"),
    ("CV_ATS_TEXT", "le texte du PDF est extractible : nom, e-mail, sections, chaque ligne", "rule of the user (ATS)"),
    ("LETTER_FACTS_FROM_PROFILE", "chaque chiffre et chaque technologie de la lettre figure dans profile.yaml", "rule of the user"),
    ("NO_OFFER_COPY", "le résumé du CV et la lettre ne recopient pas l'annonce (6 mots consécutifs = copie)",
     "real case 2026-12-01, letter for Epsyl: « au coeur des enjeux de performance, de fiabilité et d'innovation » copied "
     "from the ad"),
    ("NO_OVERCLAIM", "ni le CV ni la lettre ne revendiquent une expertise ou une expérience que ton profil n'écrit pas",
     "real case 2026-12-01, letter for Epsyl: « mettre mon expertise technique au service » (two internships)"),
    ("SUMMARY_NO_REPEAT", "le résumé du CV ne recopie pas une ligne d'expérience ou de projet (8 mots consécutifs au moins = répétition)",
     "real case 2026-12-01, CV for Epsyl: « essais sur cible, analyse des limites et documentation... » in the summary "
     "AND in the BNBxTech line"),
    ("SUMMARY_FOR_THIS_OFFER", "le résumé est écrit pour l'offre : il ne reprend pas les phrases de ton résumé habituel",
     "audit 2026-12-27: 9 CVs of 12 opened with « Mes projets FPGA/VHDL », the one for an AI offer too"),
    ("ORIGIN_OF_EACH_FACT", "une technologie d'un projet n'est pas présentée comme faite en stage",
     "real case 2026-12-27, CV for a university: « Mes stages m'ont permis de [...] Cadence », a school project"),
    ("NO_BORROWED_SKILL", "la lettre ne t'attribue ni un employeur ni une compétence de l'offre que ton profil n'a pas",
     "real cases 2026-12-27: « mon stage chez NXP », « contribuer au routage PCB »"),
    ("TAGLINE_CV_WORDS", "chaque élément de l'accroche est écrit comme dans ton CV (en français)",
     "real case 2026-12-01, CV for Epsyl: « Tests on target » (key of the vocabulary) instead of « essais sur cible »"),
    ("HEADER_OFFER_REQUIREMENTS", "le titre, l'accroche ou le résumé citent chaque compétence demandée par l'offre que ton "
     "CV prouve", "real case 2026-12-01, Epsyl asks « systèmes vidéo embarqué »: your video chains on i.MX93 were only "
     "in the 3rd line of BNBxTech"),
    ("REQUIREMENT_BOLD", "une compétence demandée par l'offre est en gras à sa première apparition dans tes expériences "
     "et projets", "real case 2026-12-01, Epsyl: « chaînes vidéo » not highlighted"),
    ("CV_LOCATION_FOR_OFFER", "la ligne de mobilité ne nomme pas une autre ville que celle de l'offre",
     "real case 2026-12-01, CV for Pau: « Mobilité France, dont Mulhouse »"),
    ("LETTER_CONCRETE", "la lettre prouve les compétences propres à l'offre par un fait de ton profil, avec au moins un "
     "résultat chiffré", "real case 2026-12-01, letter for Epsyl: no figure, no word on embedded video"),
    ("LETTER_LOCATION", "quand l'offre est dans une autre ville que la tienne, la lettre dit que tu peux t'y installer",
     "real case 2026-12-01, letter for Pau sent from Orsay without a word on mobility"),
    ("SUMMARY_WORDS_FROM_PROFILE", "chaque mot porteur de sens du titre, de l'accroche et du profil proposés par le modèle figure "
     "dans profile.yaml",
     "2026-11-21, CV for a real offer: 'avec un souci de robustesse et de maintenabilité' added by the model"),
]
LABELS_FR = {"headline": "Titre", "tagline": "Accroche", "summary": "Résumé"}
# PROJECT_KIND_LABEL (user request 2026-11-22): section "Projets"; a personal project shows "Personnel" next to its
# title, in the style of its stack; academic projects show nothing (words: common_language.LABELS).
LATEX_SPECIAL = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_", "{": r"\{",
                 "}": r"\}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}
# SIGN_ABSENT_FROM_THE_FONT (audit 2026-12-27, English CV: « ≈ 200 Hz » printed as an empty box): signs the CV font does not
# have, drawn by the mathematics font
MATH_SIGNS = {"≈": r"\approx", "≤": r"\leq", "≥": r"\geq", "≠": r"\neq", "→": r"\rightarrow", "←": r"\leftarrow",
              "↔": r"\leftrightarrow", "⇒": r"\Rightarrow", "∞": r"\infty", "√": r"\surd", "∑": r"\Sigma", "−": "-", "Ω": r"\Omega",
              "Ω": r"\Omega", "Δ": r"\Delta", "π": r"\pi", "μ": r"\mu", "σ": r"\sigma", "λ": r"\lambda", "θ": r"\theta", "α": r"\alpha",
              "β": r"\beta", "φ": r"\varphi", **{c: f"_{i}" for i, c in enumerate("₀₁₂₃₄₅₆₇₈₉")}}
LATEX_SPECIAL.update({k: r"\ensuremath{%s}" % v for k, v in MATH_SIGNS.items()})


# =========================================================================== text helpers
def tex(text: str) -> str:
    """Escape for LaTeX (model and profile texts are data, never commands); **bold** → \\textbf{}."""
    out = "".join(LATEX_SPECIAL.get(ch, ch) for ch in str(text or ""))
    return re.sub(r"\*\*(.+?)\*\*", r"\\textbf{\1}", out)


def relevance(skills: list[str], req: set[str]) -> int:
    return sum(1 for s in skills if s in req)


# =========================================================================== content selection
def select_content(profile: dict, req: set[str], lang: str = "fr") -> dict:
    """Experiences keep their order (most recent first), bullets ordered by relevance; projects by relevance."""
    exps = []
    for e in profile.get("experiences") or []:
        bullets = sorted(e.get("bullets") or [], key=lambda b: -relevance(b.get("skills", []), req))
        exps.append({"id": e["id"], "role": e["role"], "company": e["company"], "city": e.get("city", ""),
                     "dates": e.get("dates_text") or dates_text(e, lang),
                     "bullets": [b["variants"][0] for b in bullets],
                     "score": sum(relevance(b.get("skills", []), req) for b in bullets)})
    projects = []
    for p in profile.get("projects") or []:
        skills = [s for b in p.get("bullets") or [] for s in b.get("skills", [])]
        projects.append({"id": p["id"], "name": p["name"], "tags": p.get("tags", ""),
                         "kind_label": LABELS[lang]["personal"] if p.get("kind") == "personal" else "",
                         "bullets": [b["variants"][0] for b in p.get("bullets") or []], "score": relevance(skills, req),
                         "skills": sorted(set(skills))})
    projects.sort(key=lambda p: -p["score"])
    return {"experiences": exps, "projects": projects}


# =========================================================================== model texts
CV_PROMPT = """You tailor the header of a French engineering CV to a job offer. Answer in JSON only, exactly:
{"headline": "...", "tagline": "...", "summary": "...", "project_order": ["id", ...]}
Rules:
- headline: one line in French, at most 8 words, a natural job title (never a title with a keyword stuck at the end), as
  close to the offer's job title as the candidate's headline variants, experience roles and skills allow: when the offer
  is about one of the candidate's fields (AI, FPGA, firmware, electronics...), the headline names that field. Never a
  title or seniority the candidate does not have.
- tagline: at most 5 items separated by " · ", each written EXACTLY as in the candidate's CV texts (French, e.g.
  "essais sur cible", never an English keyword), favouring offer_requirements_you_have.
- summary: French, 45 to 75 words, written for THIS offer, using ONLY facts present in the candidate data. First sentence:
  who the candidate is (degree, field). Second sentence: the experience or project closest to the MAIN mission of the
  offer, said concretely (what was built, on what). Then the other useful facts, and what the candidate can contribute to
  in this job. What the offer does not ask stays out of the summary (e.g. no FPGA for an AI offer that does not mention
  it). candidate.summary_variants are the usual texts: take their facts, never their sentences. It names every item of
  offer_requirements_you_have. Each fact stays where it was done: never place in an internship what a project shows, never
  join two different facts into one (a motor, a board or a tool goes only with the work it is listed with). No new number,
  no technology that is not in the candidate skills, no company name of the offer.
- Never copy 6 consecutive words of the offer, nor 8 consecutive words of a candidate experience line (the summary
  introduces, the lines prove). Never claim expertise, seniority or "significant experience" beyond
  candidate.experience (computed from the profile); facts speak.
- project_order: ALL the project ids given, most relevant to the offer first.
"""

LETTER_PROMPT = """You write the body of a French cover letter. Answer in JSON only, exactly:
{"paragraphs": ["...", "...", "..."]}
Rules: 3 paragraphs, 220 to 320 words in total, formal French ("vous"). Use ONLY facts present in the candidate data (no
new number, no technology or experience that is not listed).
Paragraph 1: why this offer, in the candidate's own words; never copy or paraphrase the ad's sentences (never 6
consecutive words of the offer text). Paragraph 2: the two or three works of the candidate closest to the offer's main mission, told
concretely, which together show the items of offer_requirements_you_have, with at least one measured result (a number of
the candidate data). "proofs" gives, for each item, the works that really show it: never give another work as its proof;
when its list is empty, name the item simply among the candidate's skills, or leave it out: never comment on a lack of
experience, a gap or a missing project. Not a list of keywords: vary the sentences.
What the offer asks and the candidate does not have is never claimed, not even as "I can contribute to".
Paragraph 3: availability; when offer_location differs from candidate_city, say the candidate can move there
(candidate_mobility); wish for an interview. Never claim expertise, seniority or "significant experience" beyond
candidate.experience (computed from the profile). Each fact stays where it was done: never place in an internship what a
project shows, never join two different facts into one. No greeting, no closing.
"""


# =========================================================================== LaTeX
def jinja_env(folder: Path) -> jinja2.Environment:
    return jinja2.Environment(loader=jinja2.FileSystemLoader(str(folder)), block_start_string=r"\BLOCK{",
                              block_end_string="}", variable_start_string=r"\VAR{", variable_end_string="}",
                              comment_start_string="%#{", comment_end_string="}", autoescape=False,
                              undefined=jinja2.StrictUndefined, keep_trailing_newline=True)


def engine(ctx: RunContext) -> str | None:
    p = os.path.expanduser(ctx.config["latex"]["engine_path"])
    return p if os.access(p, os.X_OK) else shutil.which("tectonic")


def compile_tex(ctx: RunContext, folder: Path, name: str) -> tuple[bool, str]:
    exe = engine(ctx)
    if not exe:
        return False, "tectonic not found"
    try:
        r = subprocess.run([exe, "-X", "compile", "--untrusted", f"{name}.tex"], cwd=folder, capture_output=True,
                           text=True, timeout=ctx.config["latex"]["timeout_s"])
    except subprocess.TimeoutExpired:
        return False, "compilation timeout"
    ok = r.returncode == 0 and (folder / f"{name}.pdf").is_file()
    return ok, sv.redact((r.stderr or "")[-1200:])


def pdf_pages(pdf: Path) -> int:
    if not shutil.which("pdfinfo"):              # PDF_WITHOUT_POPPLER (online, apt may fail): pure Python
        from pypdf import PdfReader
        return len(PdfReader(str(pdf)).pages)
    out = subprocess.run(["pdfinfo", str(pdf)], capture_output=True, text=True, timeout=30).stdout
    m = re.search(r"^Pages:\s+(\d+)", out, re.M)
    return int(m.group(1)) if m else 0


def pdf_text(pdf: Path) -> str:
    if not shutil.which("pdftotext"):            # PDF_WITHOUT_POPPLER
        from pypdf import PdfReader
        return "\n".join(pg.extract_text() or "" for pg in PdfReader(str(pdf)).pages)
    return subprocess.run(["pdftotext", "-enc", "UTF-8", str(pdf), "-"], capture_output=True, text=True,
                          timeout=30).stdout


def ats_problems(text: str, must: list[str]) -> list[str]:
    """CV_ATS_TEXT: every expected piece is found in the extracted text (accents, spaces and hyphenation ignored)."""
    norm = re.sub(r"[^a-z0-9]+", "", fold(text.replace("-\n", "")))
    missing = [m for m in must if re.sub(r"[^a-z0-9]+", "", fold(plain(m)))[:60] not in norm]
    out = [f"not found in the PDF text: {m[:50]!r}" for m in missing]
    if "\ufffd" in text:
        out.append("unreadable characters in the PDF text")
    # ATS_NO_LIGATURE (real case 2026-12-01, CV for Epsyl: "aﬀichage" in the PDF text, not found by a search for
    # "affichage"): the template turns ligatures off; a ligature left in the text is reported
    lig = sorted({ch for ch in text if "\ufb00" <= ch <= "\ufb06"})
    if lig:
        out.append(f"ligature characters in the PDF text {lig}: words not found by a search")
    return out


def cv_offer_match(cv_text: str, req: set[str], have: set[str], lexicon: dict, aliases: dict, offer_title: str,
                   headline: str) -> dict:
    """CV_OFFER_MATCH: what a screening software finds of the offer in the FINAL CV text (the PDF text).
    present = asked skills written in the CV; omitted = asked skills of your profile missing from the CV (fixable);
    lacking = asked skills you do not have (never added: no invented content); title = domain words of the offer title
    found in the CV headline."""
    from app.agent.common_text import domain_tokens
    t = fold(cv_text)

    def found(skill):
        return any(contains_term(t, fold(x)) for x in [skill, *lexicon.get(skill, []), *aliases.get(skill, [])])
    present = sorted(s for s in req if found(s))
    omitted = sorted(s for s in req if s not in present and s in have)
    lacking = sorted(s for s in req if s not in present and s not in have)
    title_words = domain_tokens([offer_title])
    head = {w.rstrip("s") for w in re.split(r"[^a-z0-9+#]+", fold(headline))}
    # CV_OFFER_MATCH (real case 2026-11-23: "electronic" of an English offer was not seen in your French
    # title "électronique"): a word counts when both share their beginning, all but their last 2 letters at most
    # (5 letters at least: "electroni-c" / "electroni-que", "integration" / "intégration")
    def near(a, b):
        common = len(os.path.commonprefix([a, b]))
        return a == b or common >= max(5, min(len(a), len(b)) - 2)
    title_hit = sorted(w for w in title_words if any(near(w, h) for h in head))
    return {"coverage": round(100 * len(present) / len(req)) if req else 100,
            "coverage_reachable": round(100 * len(present) / (len(present) + len(omitted))) if present or omitted else 100,
            "present": present, "omitted": omitted, "lacking": lacking,
            "title_words": sorted(title_words), "title_in_headline": title_hit}


def match_lines(m: dict) -> list[str]:
    """French lines of the CV / offer match for the package."""
    out = [f"- Couverture des compétences demandées : **{m['coverage']} %** ({len(m['present'])} sur "
           f"{len(m['present']) + len(m['omitted']) + len(m['lacking'])})",
           f"- Couverture de ce que ton profil permet : {m['coverage_reachable']} %"]
    if m["present"]:
        out.append(f"- Présentes dans le CV : {', '.join(m['present'])}")
    if m.get("added"):
        out.append(f"- Ajoutées depuis ton profil (elles manquaient au CV) : {', '.join(m['added'])}")
    if m["omitted"]:
        out.append(f"- Dans ton profil mais absentes du CV : {', '.join(m['omitted'])} (à ajouter toi-même si tu le souhaites)")
    if m["lacking"]:
        out.append(f"- Absentes de ton profil, donc non ajoutées : {', '.join(m['lacking'])}")
    if m["title_words"]:
        out.append("- Intitulé de l'offre repris dans ton titre : " + (", ".join(m["title_in_headline"]) if m["title_in_headline"]
                                                                       else f"non (mots de l'offre : {', '.join(m['title_words'])})"))
    return out


# =========================================================================== offer-specific texts (2026-12-01)
OFFER_COPY_WORDS = 6        # NO_OFFER_COPY: 6 consecutive words of the ad = a copied sentence
REPEAT_WORDS = 8            # SUMMARY_NO_REPEAT: 8 consecutive words of a CV line = the same sentence twice
USUAL_WORDS = 7             # SUMMARY_FOR_THIS_OFFER: 7 consecutive words of your usual summary = not written for the offer
MAX_HEADER_REQUIREMENTS = 6
YEAR = re.compile(r"^(19|20)\d\d$")


def overclaims(text: str, profile_folded: str, terms: list[str]) -> list[str]:
    """NO_OVERCLAIM: the seniority words of `text` that your profile does not write itself."""
    t = fold(text)
    return [w for w in terms if contains_term(t, w) and not contains_term(profile_folded, w)]


def offer_city(location: str | None) -> str:
    """'64 - Pau' -> 'Pau'; 'Toulouse, Occitanie' -> 'Toulouse'."""
    loc = re.sub(r"^\s*(\d{2,3}|2[ab])\s*-\s*", "", location or "", flags=re.I).strip()
    return loc.split(",")[0].strip()


def mobility_for_offer(mobility: str, city: str) -> tuple[str, bool]:
    """CV_LOCATION_FOR_OFFER (real case 2026-12-01: « Mobilité France, dont Mulhouse » on a CV for Pau): a place named
    after « dont / notamment / en particulier » is left out when it is not the offer's city. (text, changed)."""
    m = re.search(r",?\s*\b(dont|notamment|en particulier|surtout|including|notably|especially)\b\s+([^·;]+)$", mobility or "", flags=re.I)
    if not m or (city and contains_term(fold(m.group(2)), fold(city))):
        return mobility or "", False
    return (mobility[:m.start()] + mobility[m.end():]).strip(" ,"), True


def keep_sentences(text: str, bad) -> str:
    """The sentences of `text` for which `bad(sentence)` is false (REPAIR_BY_PROGRAM)."""
    return " ".join(x for x in sentences(text) if not bad(x))


def near_same(a: str, b: str) -> bool:
    """Two sentences saying mostly the same thing (half of the meaningful words of the shorter one)."""
    wa, wb = ({w[:7] for w in re.findall(r"[a-z0-9+#]{5,}", fold(plain(x)))} for x in (a, b))
    return bool(wa and wb) and len(wa & wb) >= 0.5 * min(len(wa), len(wb))


# an internship already done (« en stage », « mes stages », « during my internship »), never the one asked for
# (« candidature pour le stage », « je recherche un stage ») nor the English « two-stage pipeline »
AT_WORK = re.compile(r"\b(?:en|mon|mes|lors d.un|pendant un|au cours d.un|deux) stages?\b|\b(?:en|mon|mes) alternances?\b"
                     r"|\b(?:my|during an?|two)\b[^.,]{0,40}\b(?:internships?|apprenticeship)\b|\bas an?\b[^.,]{0,50}\bintern\b")
WISHES = re.compile(r"\b(?:recherch|souhait|candidat|postul|cherch|seek|look|apply|appli|wish|would)")
IN_PROJECT = ("projet", "projets", "project", "projects")


def moved_facts(text: str, experiences: list[dict], lexicon: dict) -> list[str]:
    """ORIGIN_OF_EACH_FACT (real case 2026-12-27, CV for a university: « Mes stages m'ont permis de [...] travailler sur un
    accéléromètre MEMS sous Cadence », a school project): the technologies that a sentence places in your internships
    while no line of your internships writes them."""
    done = fold(" ".join(plain(" ".join([e.get("role", ""), *b["variants"], *b.get("skills", [])]))
                         for e in experiences for b in e.get("bullets") or []))
    return sorted({k for x in sentences(text) if AT_WORK.search(fold(x)) and not WISHES.search(fold(x))
                   and not any(contains_term(fold(x), w) for w in IN_PROJECT)
                   for k, terms in lexicon.items() if any(contains_term(fold(x), t) for t in terms)
                   and not any(contains_term(done, t) for t in [k, *terms])})


def wrong_employers(text: str, experiences: list[dict]) -> list[str]:
    """EMPLOYER_FROM_PROFILE (real case 2026-12-27: « mon stage chez NXP », the maker of the board): the companies a text says
    you worked at that are not those of your experiences."""
    known = fold(" ".join(str(e.get("company") or "") for e in experiences))
    said = re.findall(r"(?:\b(?:mon|mes|my)\s+(?:stages?|alternance|internships?)|\b(?:worked|travaillé))(?:\s+[\w'’-]+){0,4}?\s+(?:chez|at)\s+([A-Z][\w.&-]+)", plain(text))
    return sorted({x for x in said if fold(x).strip(".") not in known})


def items_of(profile: dict) -> list[dict]:
    """Each experience and project: its name, what it says, the skills it shows."""
    return [{"name": e.get("name") or e.get("role") or "", "skills": {fold(x) for b in e.get("bullets") or [] for x in b.get("skills") or []},
             "text": plain(" ".join([e.get("name") or e.get("role") or "", *[b["variants"][0] for b in e.get("bullets") or []]]))}
            for sec in ("experiences", "projects") for e in profile.get(sec) or []]


def shows(item: dict, skill: str, terms: list[str]) -> bool:
    return skill in item["skills"] or any(contains_term(fold(item["text"]), t) for t in [skill, *terms])


def wrong_proofs(text: str, items: list[dict], lexicon: dict) -> list[tuple[str, str, str]]:
    """PROOF_SHOWS_THE_SKILL (real case 2026-12-27, letter: « For C++, I developed bare-metal firmware in C on Arduino »): a
    sentence announcing a skill (« Pour le C++, ... ») and telling a work that does not show it, while another one does.
    (sentence, skill, work told)."""
    out = []
    for x in sentences(text):
        m = re.match(r"(?:(?:enfin|ensuite|finally|then),?\s+)?(?:pour|sur|en|côté|concernant|quant|for|with|on|in|regarding|as for)\s([^,]{2,60}),\s(.+)",
                     x, re.I | re.S)
        if not m:
            continue
        head, told = fold(m.group(1)), set(re.findall(r"[a-z0-9+#.]{4,}", fold(m.group(2))))
        near = max(items, key=lambda i: len(told & set(re.findall(r"[a-z0-9+#.]{4,}", fold(i["text"])))), default=None)
        if not near or len(told & set(re.findall(r"[a-z0-9+#.]{4,}", fold(near["text"])))) < 3:
            continue
        for k, terms in lexicon.items():
            if any(contains_term(head, t) for t in [k, *terms]) and not shows(near, k, terms) \
                    and not any(contains_term(fold(m.group(2)), t) for t in [k, *terms]) and any(shows(i, k, terms) for i in items):
                out.append((x, k, near["name"]))
    return out


def rebuilt_summary(text: str, own: str, bad, least: int = 30, most: int = 90) -> tuple[str, int]:
    """ONE_DEFECT_NOT_THE_WHOLE_TEXT (audit 2026-12-27: 7 CVs of 26 went back to the general summary for ONE word,
    « habitude », « accompagne », or 76 words for 75): only the faulty sentences leave; when too little is left, your
    own summary's sentences complete it. (summary, number of sentences kept from the model)."""
    kept = [x for x in sentences(text) if not bad(x)]
    while len(kept) > 1 and len(" ".join(kept).split()) > most:
        kept.pop()
    if len(" ".join(kept).split()) > most:
        kept = []
    given = sentences(text)
    for i, x in enumerate(kept):                 # « J'ai aussi développé » after a sentence that left: « J'ai développé »
        n = given.index(x)
        if n and given[n - 1] not in kept:
            kept[i] = re.sub(r"^(J['’]ai|Je \w+|I) (?:aussi|également|also) ", r"\1 ", x)
    out, first_lost = list(kept), bool(given) and (not kept or kept[0] != given[0])
    mine = [x for x in sentences(own) if not any(near_same(x, k) for k in kept)]
    if first_lost and mine and mine[0] == sentences(own)[0]:      # the sentence that says who you are comes first
        out.insert(0, mine.pop(0))
    while mine and len(" ".join(out).split()) < least:
        out.append(mine.pop(0))
    while kept and len(out) > 1 and len(" ".join(out).split()) > most:
        out.pop()
    text = " ".join(out)
    return (text, len(kept)) if kept and len(text.split()) >= min(least, len(own.split())) else (own, 0)


def full_order(asked, ids: list[str]) -> list[str]:
    """The model's order of projects, unknown or repeated ids left out, forgotten ones added at the end."""
    known = {str(x): x for x in ids}
    good = [known[x] for x in dict.fromkeys(str(i) for i in (asked if isinstance(asked, list) else [])) if x in known]
    return good + [x for x in ids if x not in good]


# =========================================================================== agent
class Agent(BaseAgent):
    AGENT_ID = AGENT_ID
    SKILLS = SKILLS

    def _profile_path(self, ctx):
        p = Path(ctx.instance["profile_path"])
        return p if p.is_absolute() else ROOT / p

    def _template(self, ctx, key):
        p = Path(ctx.config["cv"][key])
        return p if p.is_absolute() else ROOT / p

    def validate_input(self, ctx):
        oid = ctx.params.get("offer_id")
        if not oid:
            return ["params.offer_id is required (choose an offer on its page)"]
        with ctx.connect() as c:
            if not c.execute("SELECT 1 FROM offers WHERE offer_id=?", (oid,)).fetchone():
                return [f"unknown offer {oid}"]
        if not self._profile_path(ctx).is_file():
            return ["profile file missing"]
        if not self._template(ctx, "template").is_file():
            return ["CV template missing (app/assets/cv_template.tex)"]
        return []

    def plan(self, ctx):
        return [{"objective": o} for o in ("select content", "header texts (model + fact check)", "render and fit on one page",
                                           "ATS check", "cover letter if asked", "package and tracking row")]

    def healthcheck(self, ctx=None):
        if ctx is None:
            return "healthy", "non vérifié"
        if not engine(ctx):
            return "critical", "Tectonic non installé (settings.latex.engine_path)"
        if not shutil.which("pdftotext") or not shutil.which("pdfinfo"):
            return "critical", "poppler-utils (pdftotext, pdfinfo) absent"
        if not os.environ.get(ctx.config["llm"]["api_key_env"]):
            return "degraded", "pas de clé de modèle : tes propres formulations seront utilisées"
        return "healthy", "Tectonic, Poppler et clé du modèle présents"

    def work(self, ctx: RunContext, subtasks):
        for cid, name, origin in CHECKS:
            ctx.store.register_check(cid, AGENT_ID, name, origin)
        oid = ctx.params["offer_id"]
        rows, words = ctx.rows, ctx.words
        profile = load_profile(self._profile_path(ctx))
        lexicon = words["skill_lexicon"]
        with ctx.connect() as c:
            offer = dict(c.execute("SELECT * FROM offers WHERE offer_id=?", (oid,)).fetchone())
            score = c.execute("SELECT * FROM scores WHERE offer_id=? ORDER BY scored_at DESC LIMIT 1", (oid,)).fetchone()
            dec = c.execute("SELECT * FROM experience_decisions WHERE offer_id=? ORDER BY decided_at DESC LIMIT 1",
                            (oid,)).fetchone()
        score = decode_row(rows, "scores", score) if score else None
        dec = decode_row(rows, "experience_decisions", dec) if dec else None
        # LANGUAGE_OF_THE_OFFER (request of the user 2026-12-23): English offer = CV and letter from your English profile
        asked_lang = ctx.params.get("language")
        lang = asked_lang if asked_lang in LABELS else offer_language(offer)
        lang_notes = []
        if lang == "en":
            english = own_profile(ctx.instance, "en")
            if english:
                profile = english
                if pair_state(ctx.instance)["en_behind"]:
                    lang_notes.append("Ton profil français a changé depuis la version anglaise : ce CV peut manquer une "
                                      "nouveauté (Premiers pas, « Mettre à jour la version anglaise »).")
            else:
                lang = "fr"
                lang_notes.append("L'offre est en anglais mais ton profil anglais n'est pas encore validé : le CV est en "
                                  "français (Premiers pas, « Profil en anglais »).")
        elif not asked_lang and text_language(offer["title"] + "\n" + offer["description"]) == "other":
            lang_notes.append("L'offre n'est ni en français ni en anglais.")
        words_l = LABELS[lang]
        corpus = profile_corpus(profile)
        skills_p = {fold(s["name"]): s["level"] for s in profile.get("skills") or []}
        aliases = {fold(s["name"]): [fold(a) for a in s.get("aliases") or []] for s in profile.get("skills") or []}
        req = offer_skills(fold(offer["title"] + "\n" + offer["description"]), lexicon, skills_p, aliases)
        # SKILL_LIST_OR: what the offer accepts instead of a skill you have is not asked of your CV either
        req -= set(accepted_instead(fold(offer["title"] + "\n" + offer["description"]), req, own_skills(profile, lexicon), words))
        sel = select_content(profile, req, lang)
        outcomes, warnings = [], list(lang_notes)
        ident = profile["identity"]
        max_corr = ctx.config["retries"]["llm_correction_max"]
        have = own_skills(profile, lexicon)
        profile_folded = fold(json.dumps(profile, ensure_ascii=False, default=str))
        overclaim_terms = (words.get("overclaim_terms") or {}).get("terms", [])
        # the CV's own texts (what a reader sees), to find how your CV writes each skill
        cv_texts = [*ident["headline_variants"], *ident.get("tagline_variants", []), *profile["summary_variants"],
                    *[g["text"] for g in profile.get("skill_groups") or []],
                    *[plain(b) for e in sel["experiences"] for b in e["bullets"]],
                    *[plain(b) for p in sel["projects"] for b in p["bullets"]], *[p["name"] for p in sel["projects"]]]
        cv_visible = "\n".join(cv_texts)
        neutral = words["neutral_words"]["words"]

        def terms_of(skill):
            return [fold(x) for x in [skill, *lexicon.get(skill, []), *aliases.get(skill, [])]]
        levels = {"core": 0, "working": 1}
        wanted = sorted((x for x in req if x in have), key=lambda x: (levels.get(skills_p.get(x), 2), x))
        wording = {x: cv_wording(x, cv_visible, terms_of(x)) for x in wanted}
        wording = {x: w for x, w in wording.items() if w}
        header_req = list(wording)[:MAX_HEADER_REQUIREMENTS]
        default_head = fold(" ".join([ident["headline_variants"][0], *(ident.get("tagline_variants") or [""])[:1]]))
        distinctive = [x for x in header_req if not any(contains_term(default_head, t) for t in terms_of(x))][:3]
        # REQUIREMENT_BOLD: each skill the offer asks, in bold at its first appearance in experiences and projects
        bolded = []
        for x in distinctive or header_req:
            for group in (*(e["bullets"] for e in sel["experiences"]), *(p["bullets"] for p in sel["projects"])):
                hit = next((i for i, b in enumerate(group) if find_term(plain(b), fold(wording[x]))), None)
                if hit is not None:
                    new = bold_term(group[hit], fold(wording[x]))
                    if new != group[hit]:
                        group[hit] = new
                        bolded.append(wording[x])
                    break
        if bolded:
            outcomes.append({"check": "REQUIREMENT_BOLD", "item": oid, "outcome": "corrected",
                             "detail": "mis en gras : " + ", ".join(bolded)})
        # SKILL_GROUPS_FOR_OFFER (audit 2026-12-27: « Électronique / FPGA » opened the skills of an AI offer): the groups
        # named by the offer's title, then those holding the most asked skills, your own order otherwise; no word changes
        title_f = fold(offer["title"])

        def group_rank(g):
            named = any(contains_term(title_f, w) for w in re.findall(r"[a-z0-9+#]+", fold(g["label"])) if w not in ("et", "and", "de", "of"))
            held = fold(plain(g["label"] + " " + g["text"]))
            return -named, -sum(any(contains_term(held, t) for t in terms_of(x)) for x in wanted)
        skill_groups = sorted(profile.get("skill_groups") or [], key=group_rank)
        city = offer_city(offer.get("location"))
        mobility, moved = mobility_for_offer(ident.get("mobility", ""), city)
        if moved:
            outcomes.append({"check": "CV_LOCATION_FOR_OFFER", "item": oid, "outcome": "corrected",
                             "detail": f"« {ident.get('mobility')} » → « {mobility} » (offre à {city})"})
        all_lines = [plain(b) for e in sel["experiences"] for b in e["bullets"]] + \
                    [plain(b) for p in sel["projects"] for b in p["bullets"]]

        # ---- header texts: model proposal, checked by the program
        header = {"headline": ident["headline_variants"][0], "tagline": ident.get("tagline_variants", [""])[0],
                  "summary": profile["summary_variants"][0]}
        project_ids = [p["id"] for p in sel["projects"]]
        client = make_llm(ctx, AGENT_ID)
        payload = {"offer_title": offer["title"],
                   "offer_text": offer["description"][:ctx.config["cv"]["offer_chars_to_model"]],
                   "offer_requirements_you_have": [wording[x] for x in header_req],
                   "candidate": {"headline_variants": ident["headline_variants"],
                                 "tagline_variants": ident.get("tagline_variants", []),
                                 "summary_variants": profile["summary_variants"], "skills": sorted(skills_p),
                                 "experiences": [{"role": e["role"], "bullets": [plain(b) for b in e["bullets"]]}
                                                 for e in sel["experiences"]],
                                 "projects": [{"id": p["id"], "name": p["name"], "skills": p["skills"], "bullets": [plain(b) for b in p["bullets"]]}
                                              for p in sel["projects"]],
                                 # EXPERIENCE_FROM_PROFILE (audit 2026-12-08): replaces « the candidate is a young graduate »
                                 "experience": experience_text(profile) if lang == "fr" else experience_text_en(profile)}}

        # ONE_DEFECT_NOT_THE_WHOLE_TEXT (real cases 2026-12-08 and 2026-12-27): the model is asked again first; then the
        # program repairs piece by piece (repair_header) and only the rules of truth are still required of the result.
        last_try, order_given = [False], []

        def moved(text):
            exps = profile.get("experiences") or []
            return moved_facts(text, exps, lexicon) + wrong_employers(text, exps)

        def untrue(text):
            """What a CV may never say: a figure, a technology, a claim or a seniority absent from your profile."""
            return [*fact_problems(text, corpus, lexicon), *novel_words(text, corpus, neutral),
                    *overclaims(text, profile_folded, overclaim_terms), *moved(text)]

        def check_header(ans):
            probs = []
            if isinstance(ans, dict) and isinstance(ans.get("project_order"), list) and ans["project_order"]:
                order_given[:] = full_order(ans["project_order"], project_ids)
            if not isinstance(ans, dict) or not all(isinstance(ans.get(k), str) and ans.get(k).strip()
                                                    for k in ("headline", "tagline", "summary")):
                return ["headline, tagline and summary must be non-empty strings"]
            if last_try[0]:
                mine = {*sentences(header["summary"]), header["headline"], header["tagline"]}      # your own words are never judged
                return [f"{k}: {p}" for k in ("headline", "tagline", "summary") for x in sentences(ans[k]) if x not in mine
                        for p in untrue(x)]
            if len(ans["headline"].split()) > 8:
                probs.append(f"headline has {len(ans['headline'].split())} words, at most 8")
            n = len(ans["summary"].split())
            if not 40 <= n <= 85:                   # asked 45 to 75: a few words more are not worth a retry
                probs.append(f"summary has {n} words, expected 45 to 75")
            if fold(offer["company"]) and contains_term(fold(ans["summary"]), fold(offer["company"])):
                probs.append("the summary names the offer's company")
            given = ans.get("project_order")
            if not isinstance(given, list) or sorted(map(str, given)) != sorted(map(str, project_ids)):
                probs.append(f"project_order must contain exactly these ids: {project_ids}")
            for k in ("headline", "tagline", "summary"):
                probs += [f"{k}: {p}" for p in fact_problems(ans[k], corpus, lexicon)]
                extra = novel_words(ans[k], corpus, neutral)
                if extra:
                    probs.append(f"{k}: words absent from the candidate data {extra}: rephrase with the candidate's own words")
            wrong_place = moved(ans["summary"])
            if wrong_place:
                probs.append(f"the summary says {wrong_place} was done in an internship (or names an employer) that the candidate data does "
                             "not show: say it in a sentence about the projects")
            return probs + header_style(ans)

        def header_style(ans):
            """TAGLINE_CV_WORDS, NO_OFFER_COPY, SUMMARY_NO_REPEAT, NO_OVERCLAIM, HEADER_OFFER_REQUIREMENTS."""
            probs = []
            for item in (i.strip() for i in ans["tagline"].split("·")):
                if item and not find_term(cv_visible, fold(item)):
                    hint = next((wording[x] for x in wording if fold(item) in terms_of(x)), None)
                    probs.append(f"tagline item '{item}' is not written that way in the candidate's CV"
                                 + (f": write '{hint}'" if hint else ": use the CV's own wording"))
            copied = copied_phrases(ans["summary"], offer["description"], OFFER_COPY_WORDS)
            if copied:
                probs.append(f"summary copies the offer word for word: {copied[:3]}: say it in the candidate's words")
            rep_ = copied_phrases(ans["summary"], "\n".join(all_lines), REPEAT_WORDS)
            if rep_:
                probs.append(f"summary repeats a CV line word for word: {rep_[:3]}: the lines already say it, introduce instead")
            # SUMMARY_FOR_THIS_OFFER (audit 2026-12-27: « Mes projets FPGA/VHDL et mes expériences en C/C++... » opened the
            # summary of 9 CVs of 12, the one for an AI offer too)
            usual = copied_phrases(ans["summary"], " ".join(sentences(profile["summary_variants"][0])[1:]), USUAL_WORDS)
            if usual:
                probs.append(f"summary repeats the usual text {usual[:2]}: write these sentences for this offer, starting with the "
                             "experience closest to its main mission")
            over = overclaims(" ".join(ans[k] for k in ("headline", "tagline", "summary")), profile_folded, overclaim_terms)
            if over:
                probs.append(f"claims the candidate's profile does not support: {over}: remove them, let the facts speak")
            head = fold(" ".join(ans[k] for k in ("headline", "tagline", "summary")))
            miss = [wording[x] for x in header_req if not any(contains_term(head, t) for t in terms_of(x))]
            if miss:
                probs.append(f"the offer asks for {miss} and the CV proves it: name them in the summary or the tagline")
            return probs

        def with_requirements(h):
            """HEADER_OFFER_REQUIREMENTS repaired by the program: the tagline gets each missing requirement, written as in
            your CV (5 items at most: the last ones that the offer does not ask make room)."""
            items = [i.strip() for i in h["tagline"].split("·") if i.strip() and find_term(cv_visible, fold(i.strip()))]
            head = fold(" ".join([h["headline"], " · ".join(items), h["summary"]]))
            for x in header_req:
                if not any(contains_term(head, t) for t in terms_of(x)):
                    w = wording[x]
                    if len(items) >= 5:
                        drop = next((i for i in reversed(items) if not any(
                            any(contains_term(fold(i), t) for t in terms_of(y)) for y in header_req)), None)
                        if drop is None:
                            break
                        items.remove(drop)
                    items.append(w[:1].upper() + w[1:])
                    head += " " + fold(w)
            return {**h, "tagline": " · ".join(items)}

        kept_sentences = []

        def repair_header(ans):
            """Each piece on its own: a title, an item, a sentence or a project id that is wrong is replaced or left out, the
            rest of the adapted text stays."""
            last_try[0] = True
            head, tag, text = (str(ans.get(k) or "").strip() for k in ("headline", "tagline", "summary"))
            company = fold(offer["company"])
            text, n_kept = rebuilt_summary(text, header["summary"], lambda x: untrue(x) or copied_phrases(
                x, offer["description"], OFFER_COPY_WORDS)       # a CV line said twice is only a matter of style: it stays
                or (company and contains_term(fold(x), company)))
            kept_sentences.append(n_kept)
            items = [i.strip() for i in tag.split("·") if i.strip() and find_term(cv_visible, fold(i.strip())) and not untrue(i)]
            return with_requirements({"headline": head if head and len(head.split()) <= 10 and not untrue(head) else header["headline"],
                                      "tagline": " · ".join(items[:5]) or header["tagline"], "summary": text,
                                      "project_order": full_order(ans.get("project_order"), project_ids)})

        ans, probs, corrections = ask_with_corrections(client, in_language(CV_PROMPT, lang), payload, check_header, purpose="cv_header", lang=lang,
                                                       ctx=ctx, max_corrections=max_corr, repair=repair_header)
        if ans and probs:
            outcomes.append({"check": "HEADER_OFFER_REQUIREMENTS", "item": oid, "outcome": "corrected",
                             "detail": "corrigé par le programme : " + "; ".join(probs)[:300]})
            if kept_sentences and not kept_sentences[-1]:
                lang_notes.append("Le résumé en haut du CV est ton résumé habituel : aucune phrase proposée pour cette offre "
                                  "n'était sûre. Le titre, l'accroche et l'ordre des projets sont bien adaptés.")
        if ans:
            header.update({k: ans[k].strip() for k in ("headline", "tagline", "summary")})
            # TAGLINE_CV_WORDS: « Pytorch · Yolo » of the model written « PyTorch · YOLO », as in your CV
            header["tagline"] = " · ".join(cv_wording(i, cv_visible, [fold(i)]) or i
                                           for i in (x.strip() for x in header["tagline"].split("·")) if i)
            order = {pid: i for i, pid in enumerate(full_order(ans["project_order"], project_ids))}
            sel["projects"].sort(key=lambda p: order[p["id"]])
            outcomes.append({"check": "CV_FACTS_FROM_PROFILE", "item": oid, "outcome": "corrected" if corrections else "pass",
                             "detail": f"header texts by the model after {corrections} correction(s)"})
        else:
            outcomes.append({"check": "CV_FACTS_FROM_PROFILE", "item": oid, "outcome": "corrected",
                             "detail": "your own wordings used: " + "; ".join(probs)[:300]})
            warnings.append("model header refused or unavailable, your own wordings were used: " + "; ".join(probs)[:200])
            lang_notes.append("Le modèle n'a pas répondu : le titre et le résumé sont tes textes habituels, seuls l'accroche, le "
                              "gras et l'ordre des projets suivent l'offre. Prépare la candidature une nouvelle fois.")
            if order_given:
                order = {pid: i for i, pid in enumerate(order_given)}
                sel["projects"].sort(key=lambda p: order[p["id"]])
            fixed = with_requirements(header)
            if fixed["tagline"] != header["tagline"]:
                outcomes.append({"check": "HEADER_OFFER_REQUIREMENTS", "item": oid, "outcome": "corrected",
                                 "detail": f"accroche complétée : {fixed['tagline']}"})
                header = fixed

        # ---- render, compile, fit on one page
        folder = ctx.run_dir / f"application_{oid}"
        folder.mkdir(parents=True, exist_ok=True)
        os.chmod(folder, 0o700)
        env = jinja_env(self._template(ctx, "template").parent)
        links = ident.get("links") or {}
        n_proj = min(ctx.config["cv"]["max_projects"], len(sel["projects"]))
        spacing = ctx.config["cv"]["spacing"]
        attempts, pages, log, ok = [], 0, "", False
        # CV_FIT_FEW_PROJECTS (test case 2026-11-21: a profile with 1 project and min_projects 3 gave no attempt at all)
        min_proj = min(ctx.config["cv"]["min_projects"], n_proj)
        plan_fit = [(s, n) for n in range(n_proj, min_proj - 1, -1) for s in range(len(spacing))]
        def render(s_i, n, extra_groups=()):
            projects = sel["projects"][:n]
            ctx_tex = {"L": words_l,
                "name": tex(ident["full_name"]), "headline": tex(header["headline"]),
                # TAGLINE_CV_WORDS: items as the CV writes them, capital first letter like "FPGA/SoC · VHDL · Microcontrôleurs"
                "tagline": tex(" · ".join(i.strip()[:1].upper() + i.strip()[1:] for i in header["tagline"].split("·") if i.strip())),
                "location_line": tex(" · ".join(x for x in (f"{ident.get('city', '')}, {ident.get('country', '')}".strip(", "),
                                                            mobility, ident.get("availability")) if x)),
                "phone": tex(ident.get("phone", "")), "phone_uri": re.sub(r"[^+0-9]", "", ident.get("phone", "")),
                "email": tex(ident.get("email", "")), "portfolio_url": links.get("portfolio", ""),
                "portfolio_label": tex(re.sub(r"^https?://|/$", "", links.get("portfolio", ""))),
                "github_url": links.get("github", ""), "linkedin_url": links.get("linkedin", ""),
                "summary": tex(header["summary"]),
                "skill_groups": [{"label": tex(g["label"]), "text": tex(g["text"])}
                                 for g in [*skill_groups, *extra_groups]],
                "experiences": [{**e, "role": tex(e["role"]), "company": tex(e["company"]), "city": tex(e["city"]),
                                 "dates": tex(e["dates"]), "bullets": [tex(b) for b in e["bullets"]]} for e in sel["experiences"]],
                "projects": [{"name": tex(p["name"]), "tags": tex(p["tags"]), "kind_label": tex(p["kind_label"]),
                              "bullets": [tex(b) for b in p["bullets"]]}
                             for p in projects],
                "education": [{"degree": tex(d["degree"]), "dates": tex(" ".join((month_text(d.get("start"), lang), words_l["to"], month_text(d.get("end"), lang)))
                                             if d.get("start") and d.get("end") else month_text(d.get("end") or d.get("start"), lang)),
                               "school_line": tex(", ".join(x for x in (d.get("school"), d.get("country")) if x) + ". "
                                                  + " ".join(plain(b["variants"][0]) for b in d.get("bullets") or []))}
                              for d in profile.get("education") or []],
                "languages": tex(" ; ".join(f"{x['name'].lower()} {x['level']}" for x in profile.get("languages") or [])
                                 if lang == "fr" else ", ".join(f"{x['name']} ({x['level']})" for x in profile.get("languages") or [])),
                "certifications": tex((" ; " if lang == "fr" else "; ").join(profile.get("certifications") or [])),
                **spacing[s_i]}
            (folder / "cv.tex").write_text(env.get_template(self._template(ctx, "template").name).render(**ctx_tex),
                                           encoding="utf-8")
            done, out = compile_tex(ctx, folder, "cv")
            return done, out, (pdf_pages(folder / "cv.pdf") if done else 0)

        last = None
        for s_i, n in plan_fit[:ctx.config["latex"]["max_fit_iterations"]]:
            ok, log, pages = render(s_i, n)
            if not ok:
                return envelope(ctx, AGENT_ID, "failed", errors=[{"category": "software_failure",
                                "message": f"échec de compilation du CV : {log[-300:]}"}], artifact_refs=[str(folder / "cv.tex")])
            attempts.append({"projects": n, "spacing": spacing[s_i], "pages": pages})
            last = (s_i, n)
            if pages == 1:
                break
        kept_projects = sel["projects"][:attempts[-1]["projects"]]
        outcomes.append({"check": "CV_ONE_PAGE", "item": oid, "outcome": "pass" if pages == 1 and len(attempts) == 1
                         else ("corrected" if pages == 1 else "kept_despite"), "detail": json.dumps(attempts)})

        # ---- ATS text and final fact check of the whole CV
        text = pdf_text(folder / "cv.pdf")
        (folder / "cv.txt").write_text(text, encoding="utf-8")
        must = [ident["full_name"], ident.get("email", ""), words_l["experience"],
                *(words_l[k] for k, part in (("skills", "skill_groups"), ("projects", "projects"), ("education", "education")) if profile.get(part)),
                *[b for e in sel["experiences"] for b in e["bullets"]], *[b for p in kept_projects for b in p["bullets"]]]
        # ---- QA: what a screening software finds of the offer in the final CV (CV_OFFER_MATCH)
        names = {fold(sk["name"]): sk["name"] for sk in profile.get("skills") or []}
        names.update({x: w for x, w in wording.items()})     # TAGLINE_CV_WORDS: the CV's French wording
        match = cv_offer_match(text, req, have, lexicon, aliases, offer["title"], header["headline"])
        match["added"] = []
        if match["omitted"] and pages == 1:
            # the program adds them itself: they come from your profile (no invented content), if the CV stays on one page
            extra = [{"label": words_l["also"], "text": ", ".join(names.get(x, x) for x in match["omitted"])}]
            # ROOM_FOR_ASKED_SKILLS (audit 2026-12-27: « ci/cd, zephyr » asked, in the profile, left out for one line too
            # many): closer spacing first, then one project fewer
            tries = [last] + [(s_i, n) for n in (last[1], last[1] - 1) if n >= min_proj for s_i in range(len(spacing))
                              if (s_i, n) != last and (n < last[1] or s_i > last[0])]
            for one in tries:
                ok2, _log2, pages2 = render(*one, extra)
                fits = ok2 and pages2 == 1 and set(match["present"]) <= set(cv_offer_match(       # nothing asked is lost
                    pdf_text(folder / "cv.pdf"), req, have, lexicon, aliases, offer["title"], header["headline"])["present"])
                if fits:
                    break
            if fits:
                if one != last:
                    attempts.append({"projects": one[1], "spacing": spacing[one[0]], "pages": 1, "for": match["omitted"]})
                last = one
                kept_projects = sel["projects"][:one[1]]
                must = [m for m in must if m not in {b for p in sel["projects"][one[1]:] for b in p["bullets"]}]
                text = pdf_text(folder / "cv.pdf")
                added = match["omitted"]
                match = cv_offer_match(text, req, have, lexicon, aliases, offer["title"], header["headline"])
                match["added"] = [x for x in added if x in match["present"]]
            else:
                render(*last)                      # back to the version that fits on one page
                text = pdf_text(folder / "cv.pdf")
        (folder / "cv.txt").write_text(text, encoding="utf-8")
        outcomes.append({"check": "CV_OFFER_MATCH", "item": oid,
                         "outcome": "kept_despite" if match["omitted"] else ("corrected" if match["added"] else "pass"),
                         "detail": f"couverture {match['coverage']} % ; ajoutées {match['added']} ; oubliées "
                                   f"{match['omitted']} ; absentes du profil {match['lacking']}"})
        ats = ats_problems(text, must)
        outcomes.append({"check": "CV_ATS_TEXT", "item": oid, "outcome": "pass" if not ats else "kept_despite",
                         "detail": "; ".join(ats)[:300]})
        # whole PDF text vs the WHOLE profile (identity, dates and phone included). Test case 2026-11-21: removing an
        # empty phone with str.replace("", " ") split every number of the CV into single digits.
        full_corpus = corpus + " " + json.dumps(profile, ensure_ascii=False, default=str) + " " + " ".join(
            e["dates"] for e in sel["experiences"])
        facts = fact_problems(text, full_corpus, lexicon)
        outcomes.append({"check": "CV_FACTS_FROM_PROFILE", "item": oid, "outcome": "pass" if not facts else "kept_despite",
                         "detail": "whole PDF text: " + "; ".join(facts)[:300]})

        # ---- cover letter when the offer asks for it (or on request)
        letter_ref, letter_note = None, "non demandée par l'offre"
        asked = ctx.params.get("letter") or any(t in fold(offer["description"]) for t in
                                                 (fold(x) for x in ctx.config["cv"]["letter_triggers"]))
        if asked:
            here = fold(ident.get("city", ""))
            away = bool(city) and not contains_term(here, fold(city)) and fold(city) not in ("france", "")
            letter_payload = {"offer_title": offer["title"], "company": offer["company"],
                              "offer_text": offer["description"][:ctx.config["cv"]["offer_chars_to_model"]],
                              "offer_location": city, "offer_requirements_you_have": [wording[x] for x in header_req],
                              "candidate_city": ident.get("city", ""), "candidate_mobility": mobility,
                              "candidate": payload["candidate"] | {"summary": header["summary"]}}
            # LETTER_CONCRETE: a line of your CV proving each offer-specific requirement, and one with a measured result
            proofs = {x: next((ln for ln in all_lines if find_term(ln, fold(wording[x]))), "") for x in distinctive}
            measured = next((ln for ln in all_lines if any(not YEAR.match(n) for n in numbers(ln))), "")

            items = items_of(profile)
            letter_payload["proofs"] = {wording[x]: [f"{i['name']}: {i['text'][len(i['name']):].strip()[:260]}" for i in items
                                                     if shows(i, x, terms_of(x))][:3] for x in header_req}

            def measured_in(text):
                return [n for n in numbers(text) if not YEAR.match(n)]

            corpus_letter = corpus + " " + offer["description"]          # the offer may be quoted, nothing else
            last_letter = [False]

            def check_letter(a):
                ps = a.get("paragraphs") if isinstance(a, dict) else None
                if not isinstance(ps, list) or len(ps) != 3 or not all(isinstance(p, str) and p.strip() for p in ps):
                    return ["paragraphs must be a list of 3 non-empty strings"]
                n = sum(len(p.split()) for p in ps)
                probs = [] if 220 <= n <= 360 else [f"{n} words, expected 220 to 320"]
                body = " ".join(ps)
                if last_letter[0]:            # ONE_DEFECT_NOT_THE_WHOLE_TEXT: after the repair, only the rules of truth
                    return [*fact_problems(body, corpus_letter, lexicon), *fact_problems(ps[1], corpus, lexicon),
                            *overclaims(body, profile_folded, overclaim_terms)]      # moved(): already done, sentence by sentence
                for _x, skill, name in wrong_proofs(body, items, lexicon):
                    probs.append(f"'{skill}' is announced but the work told ({name}) does not show it: take a work of proofs")
                if moved(body):
                    probs.append(f"the letter says {moved(body)} was done in an internship (or names an employer) that the candidate data "
                                 "does not show: say it in a sentence about the project that shows it")
                probs += fact_problems(body, corpus_letter, lexicon)
                # NO_BORROWED_SKILL (real case 2026-12-27: « je peux ainsi contribuer au routage PCB », asked by the offer,
                # absent from the profile): the paragraph of proofs speaks of you only
                probs += [f"paragraph 2: {x}" for x in fact_problems(ps[1], corpus, lexicon)]
                copied = copied_phrases(body, offer["description"], OFFER_COPY_WORDS)
                if copied:
                    probs.append(f"copies the offer word for word: {copied[:3]}: write it in the candidate's own words")
                over = overclaims(body, profile_folded, overclaim_terms)
                if over:
                    probs.append(f"claims the candidate's profile does not support: {over}: remove them, let the facts speak")
                miss = [wording[x] for x in distinctive if not any(contains_term(fold(body), t) for t in terms_of(x))]
                if miss:
                    probs.append(f"the offer asks for {miss}: prove each with a fact of the candidate data")
                if measured and not measured_in(body):
                    probs.append("no measured result: cite at least one number of the candidate's experiences or projects")
                if away and not contains_term(fold(body), fold(city)):
                    probs.append(f"the offer is in {city} and the candidate lives in {ident.get('city')}: say the candidate "
                                 f"can move there ({mobility})")
                return probs

            def repair_letter(a):
                """REPAIR_BY_PROGRAM: copied or over-claiming sentences are removed; a missing proof, figure or mobility
                sentence is added from your own CV lines (word for word, so nothing is invented)."""
                last_letter[0] = True
                given = a.get("paragraphs")
                given = [p for p in (given if isinstance(given, list) else [given]) if isinstance(p, str) and p.strip()]
                if len(given) > 3:
                    given = [given[0], " ".join(given[1:-1]), given[-1]]
                given = given + [""] * (3 - len(given))
                ps = [keep_sentences(p, lambda x: copied_phrases(x, offer["description"], OFFER_COPY_WORDS)
                                     or fact_problems(x, corpus if i == 1 else corpus_letter, lexicon) or moved(x)
                                     or wrong_proofs(x, items, lexicon)
                                     or overclaims(x, profile_folded, overclaim_terms)) for i, p in enumerate(given)]
                ps[0] = ps[0] or words_l["letter_start"] + " " + header["summary"]
                ps[2] = ps[2] or words_l["letter_end"]
                body = fold(" ".join(ps))
                adds = [proofs[x] for x in distinctive if proofs.get(x)
                        and not any(contains_term(body, t) for t in terms_of(x))]
                if measured and not measured_in(" ".join(ps + adds)):
                    adds.append(measured)
                for ln in all_lines:                       # too little left: your most relevant CV lines
                    if len(" ".join(ps + adds).split()) >= 150:
                        break
                    if ln not in adds and not near_same(ln, " ".join(ps)):
                        adds.append(ln)
                if adds:
                    adds = [x if x.rstrip().endswith((".", "!", "?")) else x.rstrip() + "." for x in adds]
                    ps[1] = (ps[1] + f" {words_l['example']} " + " ".join(
                        x[:1].lower() + x[1:] if x[:1].isupper() and not x[1:2].isupper() else x for x in adds)).strip()
                if away and not contains_term(fold(" ".join(ps)), fold(city)) and "france" in fold(mobility):
                    ps[2] = words_l["move"].format(city=city) + ps[2]
                return {"paragraphs": [p if p.strip() else header["summary"] for p in ps]}

            la, lp, lc = ask_with_corrections(client, in_language(LETTER_PROMPT, lang), letter_payload, check_letter, purpose="letter", lang=lang,
                                              ctx=ctx, max_corrections=max_corr, repair=repair_letter)
            if la and lp:
                outcomes.append({"check": "LETTER_CONCRETE", "item": oid, "outcome": "corrected",
                                 "detail": "corrigé par le programme : " + "; ".join(lp)[:300]})
            if la:
                lenv = jinja_env(self._template(ctx, "letter_template").parent)
                (folder / "letter.tex").write_text(lenv.get_template(self._template(ctx, "letter_template").name).render(
                    L=words_l, name=tex(ident["full_name"]), city=tex(ident.get("city", "")), phone=tex(ident.get("phone", "")),
                    email=tex(ident.get("email", "")), company=tex(offer["company"]),
                    offer_title=tex(re.sub(r"\s{2,}", " ", re.sub(GENDER, " ", offer["title"], flags=re.I)).strip(" -,")),
                    company_city=tex(city), date_line=tex(f"{ident.get('city') or ''}, {'le ' if lang == 'fr' else ''}{letter_date(datetime.now(), lang)}".strip(", ")),
                    paragraphs=[tex(p) for p in la["paragraphs"]]), encoding="utf-8")
                (folder / "letter.txt").write_text("\n\n".join(la["paragraphs"]), encoding="utf-8")
                lok, llog = compile_tex(ctx, folder, "letter")
                letter_ref = str(folder / ("letter.pdf" if lok else "letter.txt"))
                letter_note = "rédigée" + ("" if lok else f" (échec du PDF : {llog[-120:]})")
                outcomes.append({"check": "LETTER_FACTS_FROM_PROFILE", "item": oid,
                                 "outcome": "corrected" if lc else "pass", "detail": f"{lc} correction(s)"})
            else:
                letter_note = "non rédigée : " + "; ".join(lp)[:200]
                warnings.append("cover letter asked but not written: " + "; ".join(lp)[:150])
                outcomes.append({"check": "LETTER_FACTS_FROM_PROFILE", "item": oid, "outcome": "kept_despite",
                                 "detail": letter_note})

        # ---- PROJECT_GAIN: for each project proposed for this offer, the gain between your optimal CV without and with it
        gain_section = []
        with ctx.connect() as c:
            for bid, btitle, bskill in c.execute("SELECT brief_id, title, skill FROM project_briefs WHERE offer_id=? "
                                                 "AND status!='dismissed'", (oid,)).fetchall():
                g = project_gain(c, oid, [x.strip() for x in bskill.split(",")], criteria=ctx.instance["criteria"],
                                 words=ctx.words, scoring=ctx.config["scoring"])
                if g:
                    gain_section += ["", f"### Avec le projet proposé « {btitle} »", ""] + gain_lines(g)
        # ---- package and tracking row
        vigilance = list(lang_notes)
        if score:
            if score["missing"]:
                vigilance.append(f"Compétences demandées absentes de ton profil : {', '.join(score['missing'])}.")
            if score["eliminated"]:
                fr = ctx.words["ui_text"]["fr"]
                why = [fr.get(ctx.words["elimination_reasons"].get(e, e), e) for e in score["elimination_reasons"]]
                vigilance.append("Offre éliminée par le score : " + " ".join(why))
            # FIT_GAPS_IN_PACKAGE (2026-12-08): the requirements the reading found missing, to prepare in the letter
            # or the interview (the reading of agent004, offer_fits)
            gaps = [r for r in score["components"].get("requirements") or [] if r.get("match") == "non"
                    and r.get("importance") == "obligatoire"]
            if gaps:
                vigilance.append("Exigences de l'offre que ton CV ne montre pas : " + " ; ".join(
                    f"{r['label']} (« {r['quote']} »)" for r in gaps[:6]) + ".")
            sal = score["components"]["notes"].get("salary")
            if sal == "salaire non communiqué":
                vigilance.append("Salaire non communiqué.")
        if dec:
            d = dec["user_override"] or dec["decision"]
            if d != "keep" or dec["reason_code"] not in ("NO_REQUIREMENT", "JUNIOR_SIGNAL", "YEARS_WITHIN_LIMIT"):
                verdict = {"keep": "compatible", "review": "à vérifier", "reject": "rejetée"}.get(d, d)
                vigilance.append(f"Expérience {verdict} : {dec['reason']}"
                                 + (f" « {dec['source_sentence']} »" if dec["source_sentence"] else ""))
        vigilance += [f"Contrôle {o['check']} non satisfait : {o['detail']}" for o in outcomes if o["outcome"] == "kept_despite"]
        changed = [k for k in ("headline", "tagline", "summary")
                   if header[k] != {"headline": ident["headline_variants"][0], "tagline": ident.get("tagline_variants", [""])[0],
                                    "summary": profile["summary_variants"][0]}[k]]
        md = [f"# {offer['title']} · {offer['company']}", "",
              f"- Offre : {offer['url']}", f"- Lieu : {offer.get('location') or '?'} · contrat : {offer.get('contract') or '?'}",
              f"- Score : {score['score']:.0f} sur 100" if score else "- Score : non calculé",
              f"- Langue du CV et de la lettre : {NAMES[lang]}" + (" (ton choix)" if asked_lang else ""),
              f"- CV : {pages} page, texte lisible par les logiciels de tri", f"- Lettre de motivation : {letter_note}",
              "", "## Fiche entreprise", ""] + company_lines(ctx, offer["company"]) + ["",
              "## Correspondance du CV avec l'offre (contrôle qualité)", ""] + match_lines(match) + gain_section + ["",
              "## Points de vigilance", ""] + [f"- {v}" for v in vigilance or ["Aucun."]] + [
              "", "## Ce que le modèle a adapté (à relire)", ""] + (
              [f"- {LABELS_FR[k]} : {header[k]}" for k in changed] or ["- Rien : tes formulations d'origine."]) + [
              "", "## Projets retenus (ordre)", ""] + [f"- {p['name']}" for p in kept_projects] + [
              "", "## Et maintenant", "", "Rien n'a été envoyé. Relis le CV, modifie-le si besoin (fichier cv.tex), envoie ta "
              "candidature toi-même, puis clique sur « Marquer comme envoyée » sur la page de l'offre."]
        (folder / "package.md").write_text("\n".join(md) + "\n", encoding="utf-8")
        (folder / "checks.json").write_text(json.dumps({"language": lang, "outcomes": outcomes, "fit_attempts": attempts, "offer_match": match}, ensure_ascii=False,
                                                       indent=1), encoding="utf-8")
        cv_sha = hashlib.sha256((folder / "cv.pdf").read_bytes()).hexdigest()
        with ctx.connect() as c:
            # ONE_READY_PACKAGE_PER_OFFER (case 2026-11-21: 5 'ready' rows for one offer after 5 preparations): a new
            # package replaces the one still 'ready'; an application already sent is never touched.
            prev = c.execute("SELECT application_id FROM applications WHERE offer_id=? AND status='ready'", (oid,)).fetchone()
            app_id = prev[0] if prev else "a_" + sha(f"{oid}:{ctx.run_id}", 14)
            upsert(c, rows, "applications", {"application_id": app_id, "offer_id": oid, "status": "ready",
                   "cv_version": ctx.run_id, "cv_sha256": cv_sha, "source_id": offer["source_id"],
                   "package_ref": folder.relative_to(ctx.run_dir.parent).as_posix(), "run_id": ctx.run_id,
                   "created_at": utc_now(), "sent_at": None})
        ctx.store.record_outcomes(ctx.run_id, outcomes)
        bad = [o for o in outcomes if o["outcome"] == "kept_despite"]
        status = "partial" if bad else "succeeded"
        arts = [str(folder / f) for f in ("cv.pdf", "cv.tex", "cv.txt", "package.md")] + ([letter_ref] if letter_ref else [])
        return envelope(ctx, AGENT_ID, status, warnings=warnings + [f"{o['check']}: {o['detail']}"[:200] for o in bad],
                        data={"application_id": app_id, "folder": str(folder), "pages": pages, "letter": letter_note, "language": lang,
                              "model_changed": changed, "projects": [p["id"] for p in kept_projects],
                              "offer_match": match},
                        artifact_refs=arts, metrics={"pages": pages, "fit_attempts": len(attempts),
                                                     "offer_coverage": match["coverage"],
                                                     "corrections": corrections, "kept_despite": len(bad)},
                        sources=[{"kind": "verified_fact", "ref": "profile.yaml"}, {"kind": "verified_fact", "ref": offer["url"]}])


# =========================================================================== USER_ACTIONS (called by agent000.act)
def action_mark_sent(orch, *, application_id: str) -> dict:
    """You sent the application yourself (nothing is ever sent by job_pilot): the 'ready' package becomes 'sent'."""
    with db_connect(orch.db_path) as c:
        row = c.execute("SELECT offer_id FROM applications WHERE application_id=? AND status='ready'",
                        (application_id,)).fetchone()
        if not row:
            raise NotFound(application_id)
        c.execute("UPDATE applications SET status='sent', sent_at=? WHERE application_id=?", (utc_now(), application_id))
    return {"event": "application_sent", "detail": application_id, "offer_id": row[0]}


ACTIONS = {"mark_sent": action_mark_sent}


if __name__ == "__main__":
    from app.agent.agent000_job_pilot import run_standalone
    sys.exit(run_standalone(AGENT_ID))
