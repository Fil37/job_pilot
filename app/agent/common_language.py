"""TWO_LANGUAGES (request of the user, 2026-12-23): your profile in French and in English, the application written in the
language of the offer. profile.yaml stays the reference (score, search, projects); profile.en.yaml sits next to it with the
same structure. Everything here is program: which language an offer is in, the fixed words of a CV and a letter, what
differs between the two profiles, what a translation may not change (figures, technologies, bold parts)."""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

from app.agent import ROOT, contains_term, fold, sha, utc_now
from app.agent.common_profile import load_profile, numbers, plain

LANGS = ("fr", "en")
NAMES = {"fr": "français", "en": "anglais"}
NAMES_EN = {"fr": "French", "en": "English"}
SECTIONS = ("education", "experiences", "projects")
_COMMON = {"fr": "le la les des du une et est sont vous nous votre notre pour dans avec sur au aux par qui que ou en ce cette vos nos",
           "en": "the of and to you your we our for with will are is this that be have on as an or at by from who their",
           "de": "der die das und sie wir mit ist sind fur auf ein eine zu im den dem bei oder werden ihre unsere von"}
_COMMON = {k: set(v.split()) for k, v in _COMMON.items()}

LABELS = {
    "fr": {"babel": "french", "skills": "Compétences techniques", "experience": "Expériences professionnelles",
           "projects": "Projets", "education": "Formation", "languages": "Langues :", "certifications": "Certifications :",
           "portfolio": "Portfolio :", "also": "Également", "personal": "Personnel", "to": "à", "present": "aujourd'hui",
           "subject": "Objet :", "application": "candidature au poste", "open": "«\u00a0", "close": "\u00a0»",
           "greeting": "Madame, Monsieur,", "example": "Par exemple :",
           "closing": "Je vous prie d'agréer, Madame, Monsieur, l'expression de mes salutations distinguées.",
           "move": "Mobile partout en France, je peux m'installer à {city}. ",
           "letter_start": "Je vous adresse ma candidature à ce poste, qui rejoint mon parcours.",
           "letter_end": "Je reste à votre disposition pour un entretien."},
    "en": {"babel": "english", "skills": "Technical skills", "experience": "Professional experience",
           "projects": "Projects", "education": "Education", "languages": "Languages:", "certifications": "Certifications:",
           "portfolio": "Portfolio:", "also": "Also", "personal": "Personal", "to": "to", "present": "present",
           "subject": "Subject:", "application": "application for the position of", "open": "“", "close": "”",
           "greeting": "Dear Hiring Manager,", "example": "For example:", "closing": "Yours faithfully,",
           "move": "I can relocate anywhere in France, including {city}. ",
           "letter_start": "I am applying for this position, which matches my background.",
           "letter_end": "I would be glad to discuss this position with you in an interview."}}
MONTHS = {"fr": ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre",
                 "décembre"),
          "en": ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November",
                 "December")}
KINDS_EN = {"job": "of employment", "freelance": "of freelance work", "apprenticeship": "of apprenticeship",
            "internship": "of internships"}


# =========================================================================== language of a text
def _counts(text: str) -> dict[str, int]:
    words = re.findall(r"[a-z]+", fold(text or ""))
    return {k: sum(w in v for w in words) for k, v in _COMMON.items()}


def text_language(text: str) -> str:
    """'fr', 'en' or 'other', by the most common words of each language (a fixed rule, no model)."""
    n = _counts(text)
    best = max(n, key=n.get)
    if n[best] < 3:
        return "fr"                                     # too short to tell: the site's own language
    return best if best in LANGS else "other"


def offer_language(offer: dict) -> str:
    """The language to apply in: French for a French offer, English for every other one."""
    return "fr" if text_language(f"{offer.get('title') or ''}\n{offer.get('description') or ''}") == "fr" else "en"


def in_language(prompt: str, lang: str) -> str:
    """The prompts are written for a French CV; the same rules in English."""
    if lang == "fr":
        return prompt
    for a, b in ((' (French, e.g.\n  "essais sur cible", never an English keyword)', ""), ('formal French ("vous")', "formal English"),
                 ('"vous", polite', "polite"), ("French", "English")):
        prompt = prompt.replace(a, b)
    return prompt


# =========================================================================== dates and experience
def month_text(value, lang: str) -> str:
    v = str(value or "")
    if v in ("", "None"):
        return ""
    if fold(v) in ("present", "aujourd'hui"):
        return LABELS[lang]["present"]
    m = re.fullmatch(r"(\d{4})-(\d{2})", v)
    return f"{MONTHS[lang][int(m.group(2)) - 1]} {m.group(1)}" if m and 1 <= int(m.group(2)) <= 12 else v


def dates_text(item: dict, lang: str) -> str:
    """« Avril à septembre 2026 » / "April to September 2026", computed from start and end."""
    a, b = month_text(item.get("start"), lang), month_text(item.get("end"), lang)
    if not a or not b or a == b:
        out = a or b
    else:
        if a[-4:] == b[-4:] and len(a) > 4:
            a = a[:-5]
        out = f"{a} {LABELS[lang]['to']} {b}"
    return out[:1].upper() + out[1:]


def letter_date(d, lang: str) -> str:
    return f"{'1er' if d.day == 1 and lang == 'fr' else d.day} {MONTHS[lang][d.month - 1]} {d.year}"


def experience_text_en(profile: dict) -> str:
    """The same computation as common_profile.experience_text, said in English."""
    from app.agent import month_index
    sets: dict[str, set[int]] = {}
    for e in profile.get("experiences") or []:
        try:
            a, b = month_index(str(e["start"])), month_index(str(e.get("end", "present")))
        except (KeyError, ValueError):
            continue
        sets.setdefault(e.get("kind") or "job", set()).update(range(a, b + 1))
    return ", ".join(f"{len(v)} months {KINDS_EN.get(k, '(' + k + ')')}" for k, v in sets.items() if v) \
        or "no professional experience declared"


# =========================================================================== the two files
def profile_file(instance: dict, lang: str = "fr") -> Path:
    p = Path(instance["profile_path"])
    p = p if p.is_absolute() else ROOT / p
    return p if lang == "fr" else p.with_name(f"{p.stem}.{lang}{p.suffix}")


def draft_file(folder: Path, lang: str = "fr") -> Path:
    return Path(folder) / ("profile.draft.yaml" if lang == "fr" else f"profile.{lang}.draft.yaml")


def own_profile(instance: dict, lang: str) -> dict | None:
    """Your validated profile in this language; None when absent, unreadable, or still the example."""
    path = profile_file(instance, lang)
    try:
        prof = load_profile(path) if path.is_file() else None
    except ValueError:
        return None
    return None if not prof or prof.get("example_profile") else prof


def pair_state(instance: dict) -> dict:
    """{en_behind, keys: {lang: {key: sha of the source text it was translated from}}, pending: the same for a draft not
    validated yet}. A text with no key is your own wording: no translation ever replaces it."""
    try:
        d = json.loads(_pair(instance).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    return {"en_behind": bool(d.get("en_behind")), "keys": d.get("keys") or {}, "pending": d.get("pending") or {},
            "portfolio": d.get("portfolio") or {}}


def _pair(instance: dict) -> Path:
    return profile_file(instance).with_name("profile.pair.json")


def write_pair(instance: dict, state: dict) -> None:
    _pair(instance).write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


def replace_profile(instance: dict, lang: str, text: str) -> None:
    """Writes a profile already checked; the previous one is archived, never deleted."""
    path = profile_file(instance, lang)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        archive = path.parent / "profile_archive"
        archive.mkdir(exist_ok=True)
        path.replace(archive / f"{path.stem}_{utc_now().replace(':', '')}.yaml")
    path.write_text(text, encoding="utf-8")


# =========================================================================== texts to translate
def texts_of(profile: dict) -> dict[str, str]:
    """{key: text} of everything a reader sees and a translation changes. Names, dates, links, contacts, skill names
    and figures are not in it: the program copies them."""
    out = {}
    ident = profile.get("identity") or {}
    for k in ("country", "mobility", "availability"):
        out[f"identity/{k}"] = ident.get(k)
    for k in ("headline_variants", "tagline_variants"):
        out |= {f"identity/{k}/{i}": t for i, t in enumerate(ident.get(k) or [])}
    out |= {f"summary_variants/{i}": t for i, t in enumerate(profile.get("summary_variants") or [])}
    for i, g in enumerate(profile.get("skill_groups") or []):
        out |= {f"skill_groups/{i}/label": g.get("label"), f"skill_groups/{i}/text": g.get("text")}
    for i, x in enumerate(profile.get("languages") or []):
        out |= {f"languages/{i}/name": x.get("name"), f"languages/{i}/level": x.get("level")}
    out |= {f"certifications/{i}": t for i, t in enumerate(profile.get("certifications") or [])}
    for sec in SECTIONS:
        for it in profile.get(sec) or []:
            for k in ("degree", "school", "country", "role", "company", "city", "name", "tags"):
                out[f"{sec}/{it.get('id')}/{k}"] = it.get(k)
            for b in it.get("bullets") or []:
                out |= {f"{sec}/{it.get('id')}/bullets/{b.get('id')}/{i}": t for i, t in enumerate(b.get("variants") or [])}
    return {k: str(v) for k, v in out.items() if isinstance(v, (str, int, float)) and str(v).strip()}


def _group(key: str) -> str:
    """The part of a profile a key belongs to: one item (experiences/exp_1) or one field (summary_variants)."""
    parts = key.split("/")
    return "/".join(parts[:2]) if parts[0] in SECTIONS or parts[0] == "identity" else parts[0]


def _put(profile: dict, key: str, text: str) -> None:
    parts = key.split("/")
    node = profile
    if parts[0] in SECTIONS:
        node = next(it for it in profile[parts[0]] if str(it.get("id")) == parts[1])
        parts = parts[2:]
        if parts[0] == "bullets":
            node = next(b for b in node["bullets"] if str(b.get("id")) == parts[1])["variants"]
            parts = parts[2:]
    for p in parts[:-1]:
        node = node[int(p)] if isinstance(node, list) else node[p]
    last = parts[-1]
    if isinstance(node, list):
        node[int(last)] = text
    else:
        node[last] = text


def to_translate(source: dict, target: dict | None, known: dict) -> dict[str, str]:
    """What is new or changed in `source`. A part you wrote yourself in the target language (your own CV) is never
    translated over; a text you corrected after a translation is kept as long as its source did not change."""
    have = texts_of(target) if target else {}
    own = {_group(k) for k in have} - {_group(k) for k in known}
    return {k: t for k, t in texts_of(source).items()
            if _group(k) not in own and not (k in have and known.get(k) == sha(t, 12))}


def assemble(source: dict, target: dict | None, known: dict, done: dict[str, str], lang: str) -> dict:
    """The profile in the other language: the structure of `source`, your existing texts, the translations `done`."""
    out = copy.deepcopy(source)
    have = texts_of(target) if target else {}
    own = {_group(k) for k in have} - {_group(k) for k in known}
    for key, text in texts_of(source).items():
        if _group(key) not in own:
            _put(out, key, done.get(key) or have.get(key) or text)
    for g in sorted(own):
        head, _, item = g.partition("/")
        if head == "identity":
            out["identity"][item] = copy.deepcopy(target["identity"][item])
        elif head in SECTIONS:
            mine = next(it for it in target[head] if str(it.get("id")) == item)
            place = next((i for i, it in enumerate(out.get(head) or []) if str(it.get("id")) == item), None)
            if place is None:
                out.setdefault(head, []).append(copy.deepcopy(mine))
            else:
                out[head][place] = copy.deepcopy(mine)
        else:
            out[head] = copy.deepcopy(target[head])
    if target and (target.get("identity") or {}).get("links"):        # e.g. the English page of your portfolio
        out["identity"]["links"] = {**((out.get("identity") or {}).get("links") or {}), **target["identity"]["links"]}
    for it in out.get("experiences") or []:
        if f"experiences/{it.get('id')}" not in own:
            it["dates_text"] = dates_text(it, lang)
    known_skills = {fold(s["name"]) for s in out.get("skills") or []}
    for sec in SECTIONS:
        for it in out.get(sec) or []:
            for b in it.get("bullets") or []:
                b["figures"] = sorted(set().union(*(numbers(v) for v in b.get("variants") or [""])))
                for s in b.get("skills") or []:
                    if fold(s) not in known_skills:
                        known_skills.add(fold(s))
                        out.setdefault("skills", []).append({"name": s, "level": "working"})
    return out


# =========================================================================== what must not change
def figures(text: str, lang: str) -> set[str]:
    """Figures comparable between the two languages: « 4 885 » = "4,885", « 0,9 » = "0.9"."""
    if lang == "en":
        text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text or "")
    return numbers(text or "")


def technologies(text: str, lexicon: dict) -> set[str]:
    t = fold(plain(text))
    return {k for k, terms in lexicon.items() if any(contains_term(t, x) for x in [k, *terms])}


def english_typo(text: str) -> str:
    """English typography, written by the program: 1,632 and not 1 632; 0.9 and not 0,9; no space before ; : %."""
    text = re.sub(r"(?<![\d.,])(\d+),(\d{1,2})(?![\d,])", r"\1.\2", text)
    text = re.sub(r"(?<![\d.,])(\d{1,3})((?:[ \u00a0\u202f]\d{3})+)(?!\d)", lambda m: m.group(1) + re.sub(r"\D", ",", m.group(2)), text)
    return re.sub(r"[ \u00a0\u202f]+(?=[;:%](?:\W|$))", "", text)


def translation_problems(source: str, target, source_lang: str, lang: str, lexicon: dict) -> tuple[list[str], list[str]]:
    """(refused, to check by you) for one translated text."""
    if not isinstance(target, str) or not target.strip():
        return ["empty"], []
    hard, soft = [], []
    a, b = figures(source, source_lang), figures(target, lang)
    if a != b:
        hard.append(f"figures changed: {sorted(a ^ b)}")
    if source.count("**") != target.count("**"):
        hard.append("the **bold** parts are not the same")
    n = _counts(target)
    if n[source_lang] >= 3 and n[source_lang] > n[lang]:
        hard.append(f"not written in {'English' if lang == 'en' else 'French'}")
    if len(target) > 1.8 * len(source) + 40:
        hard.append("much longer than the source: nothing may be added")
    s, t = technologies(source, lexicon), technologies(target, lexicon)
    if t - s:
        soft.append(f"technologie en plus : {', '.join(sorted(t - s))}")
    if s - t:
        soft.append(f"technologie disparue : {', '.join(sorted(s - t))}")
    return hard, soft


# =========================================================================== the two profiles compared
def _tokens(*texts) -> set[str]:
    return {w for t in texts for w in re.findall(r"[a-z0-9+#]{3,}", fold(plain(str(t or ""))))}


def alike(sec: str, a: dict, b: dict) -> float:
    """How much two items look like the same one: names, dates and skills, which do not depend on the language."""
    if a.get("id") and a.get("id") == b.get("id"):
        return 10.0
    def shared(x, y, least=False):
        return len(x & y) / max(1, min(len(x), len(y)) if least else len(x | y))
    names = [_tokens(i.get("company"), i.get("school"), i.get("name")) for i in (a, b)]
    tags = [_tokens(i.get("tags")) for i in (a, b)]
    skills = [{fold(s) for x in i.get("bullets") or [] for s in x.get("skills") or []} for i in (a, b)]
    # the same technologies alone (0.55 at most) never make two projects one: a name, a figure or a date must agree too
    score = shared(*names, least=True) + 0.3 * shared(*tags) + 0.25 * shared(*skills)
    if re.fullmatch(r"\d{4}-\d{2}", str(a.get("start") or "")) and str(a["start"]) == str(b.get("start")):
        score += 0.6 if sec == "experiences" else 0.3
    fa, fb = (_item_figures(i, "fr") | _item_figures(i, "en") for i in (a, b))
    if fa & fb:
        score += 0.5
    return score


def _item_figures(item: dict, lang: str) -> set[str]:
    return set().union(set(), *(figures((b.get("variants") or [""])[0], lang) for b in item.get("bullets") or []))


def matched(fr: dict, en: dict, sec: str) -> list[tuple[dict | None, dict | None]]:
    left, right, pairs = list(fr.get(sec) or []), list(en.get(sec) or []), []
    ranked = sorted(((alike(sec, a, b), i, j) for i, a in enumerate(left) for j, b in enumerate(right)), key=lambda x: (-x[0], x[1], x[2]))
    used_l, used_r = {}, set()
    for score, i, j in ranked:
        if score >= 0.6 and i not in used_l and j not in used_r:
            used_l[i] = j
            used_r.add(j)
    pairs = [(a, right[used_l[i]] if i in used_l else None) for i, a in enumerate(left)]
    return pairs + [(None, b) for j, b in enumerate(right) if j not in used_r]


def _name(sec: str, it: dict) -> str:
    return str({"education": it.get("degree"), "experiences": it.get("company"), "projects": it.get("name")}[sec] or it.get("id"))


def differences(fr: dict, en: dict) -> list[str]:
    """What one profile says and the other does not (sentences for you). Wording is free; facts are not."""
    out = []
    what = {"education": "Formation", "experiences": "Expérience", "projects": "Projet"}
    for sec in SECTIONS:
        for a, b in matched(fr, en, sec):
            if not a or not b:
                out.append(f"{what[sec]} « {_name(sec, a or b)} » : seulement en {'français' if a else 'anglais'}.")
                continue
            for k, label in (("start", "début"), ("end", "fin"), ("kind", "type")):
                va, vb = str(a.get(k) or ""), str(b.get(k) or "")
                if va != vb and va and vb and not (k != "kind" and (va.startswith(vb) or vb.startswith(va))):
                    out.append(f"{what[sec]} « {_name(sec, a)} », {label} : {va} en français, {vb} en anglais.")
            fa, fb = _item_figures(a, "fr"), _item_figures(b, "en")
            if fa - fb:
                out.append(f"{what[sec]} « {_name(sec, a)} » : chiffres seulement en français : {', '.join(sorted(fa - fb))}.")
            if fb - fa:
                out.append(f"{what[sec]} « {_name(sec, a)} » : chiffres seulement en anglais : {', '.join(sorted(fb - fa))}.")
    for k, label in (("full_name", "nom"), ("email", "e-mail"), ("phone", "téléphone")):
        va, vb = (str((p.get("identity") or {}).get(k) or "") for p in (fr, en))
        if fold(va).replace(" ", "") != fold(vb).replace(" ", ""):
            out.append(f"Identité, {label} différent dans les deux profils.")
    return out


def same_ids(reference: dict, draft: dict) -> dict:
    """The items of a CV just read take the ids of the same items in your other profile (they are then one item in two
    languages); a skill already known keeps its name, level and other names."""
    out = copy.deepcopy(draft)
    for sec in SECTIONS:
        for a, b in matched(reference, out, sec):
            if not a or not b:
                continue
            b["id"] = a["id"]
            ref = a.get("bullets") or []
            for j, x in enumerate(b.get("bullets") or []):
                x["id"] = ref[j]["id"] if len(ref) == len(b["bullets"]) else f"{a['id']}_x{j + 1}"
    known = {}
    for s in reference.get("skills") or []:
        for n in [s["name"], *(s.get("aliases") or [])]:
            known.setdefault(fold(n), s)
    skills, rename = {}, {}
    for s in out.get("skills") or []:
        k = known.get(fold(s["name"]))
        rename[fold(s["name"])] = (k or s)["name"]
        skills.setdefault(fold((k or s)["name"]), copy.deepcopy(k or s))
    for sec in SECTIONS:
        for it in out.get(sec) or []:
            for b in it.get("bullets") or []:
                b["skills"] = list(dict.fromkeys(rename.get(fold(x), x) for x in b.get("skills") or []))
    if skills:
        out["skills"] = list(skills.values())
    return out


def in_order_of(reference: dict, profile: dict) -> dict:
    """`profile` with its items placed like those of `reference`: the reading of an offer cites the lines of your French
    profile by position (E1.2), this finds the same line in an English CV."""
    out = {k: v for k, v in profile.items() if k not in SECTIONS}
    for sec in SECTIONS:
        out[sec] = [b or {} for a, b in matched(reference, profile, sec) if a]
    return out
