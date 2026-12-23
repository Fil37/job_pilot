"""PORTFOLIO_FOLLOWED (request of the user, 2026-12-23: « si demain je mets à jour mon portfolio, que je n'aie pas à ajouter
les projets manuellement »): the project cards of your own portfolio, French and English pages, join your profiles by a fixed
rule, no model. The addresses are identity.links.portfolio of each profile.
A card = an <article> with an <h3> title and a paragraph. The same card in the two pages = the same picture.
- new card: the project is added, its sentences and figures copied as published;
- changed card: the project is updated, unless you edited it in your profile (you are told);
- project already in your CV: your own words stay (you are told when its card changes);
- project you removed from your profile: never added again; card removed from the portfolio: you are told, nothing is deleted.
Each profile changed is archived first and must pass the same checks as when you validate it."""
from __future__ import annotations

import html
import json
import re

import yaml

from app.agent import common_language as cl
from app.agent import fold, sha, utc_now
from app.agent.common_profile import numbers
from app.agent.common_text import sentences

MAX_WORDS = 45          # of the introduction of a card; 60 when its first sentence is only a short title
MONTHS = ("jan", "fev", "mar", "avr", "mai", "juin", "juil", "aou", "sep", "oct", "nov", "dec")
MONTHS_EN = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def _text(s: str) -> str:
    s = html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")))
    s = s.replace("\u2212", "-").replace("’", "'")
    return re.sub(r"\s+([,.])", r"\1", re.sub(r"\s+", " ", s)).strip()


def _dates(side: str) -> dict:
    """« nov. 2025 à févr. 2026 » -> 2025-11, 2026-02; « 2025-2026 » and « 2026 » -> years; {} when the card says none."""
    found = []
    for m in re.finditer(r"(?:([a-z]{3,9})\.? )?(20\d\d)", fold(side)):
        w, month = m.group(1) or "", None
        for names in (MONTHS, MONTHS_EN):
            month = month or next((i for i, n in enumerate(names, 1) if w.startswith(n)), None)
        found.append(f"{m.group(2)}-{month:02d}" if month else m.group(2))
    return {"start": found[0], "end": found[-1]} if found else {}


def cards(page: str, lang: str, lexicon: dict) -> dict[str, dict]:
    """{key: project} in the order of the page."""
    out = {}
    for m in re.finditer(r"(?is)<article\b([^>]*)>(.*?)</article>", page):
        attrs, body = m.groups()
        title = re.search(r"(?is)<h3[^>]*>(.*?)</h3>\s*(?:<p[^>]*>(.*?)</p>)?", body)
        if not title or not _text(title.group(1)) or not _text(title.group(2) or ""):
            continue
        image = re.search(r"""(?i)<img\b[^>]*\bsrc=["']([^"']+)""", body)
        name = _text(title.group(1))
        key = image.group(1).split("?")[0].rsplit("/", 1)[-1] if image else fold(name)
        side = re.search(r"""(?is)<div[^>]*class=["'][^"']*\bside\b[^"']*["'][^>]*>(.*?)</div>""", body)
        side = _text(side.group(1)) if side else ""
        tags = [t for t in (_text(x) for x in re.findall(r"(?is)<li[^>]*>(.*?)</li>", body)) if t]
        intro, n = [], 0
        for s in sentences(_text(title.group(2))):
            n += len(s.split())
            if intro and n > (60 if len(intro[0].split()) <= 16 else MAX_WORDS):
                break
            intro.append(s)
        to = " to " if lang == "en" else " à "
        colon = ":" if lang == "en" else " :"
        # « 91,5 % de bonne classification » reads alone; « 12 agents : deux orchestrateurs » needs the colon
        figures = [f"**{_text(a).replace(' → ', to)}**" + (colon if re.search(r"^(0x|[^\W\d])|[^\W\d]{4,}$", _text(a)) else "")
                   + f" {_text(b)}" for a, b in
                   re.findall(r"(?is)<div>\s*<b>(.*?)</b>\s*<span>(.*?)</span>\s*</div>", body)][:3]
        texts = [" ".join(intro).replace(" → ", to)] + ([("; " if lang == "en" else " ; ").join(figures) + "."] if figures else [])
        texts[1:] = [t[:1].upper() + t[1:] for t in texts[1:]]
        words = [" " + " ".join(re.split(r"[\s/]+", fold(t))) + " " for t in tags]           # « whisper.cpp » is not C++
        skills = [k for k, terms in lexicon.items() if any(f" {fold(x)} " in w for w in words for x in [k, *terms])]
        personal = re.search(r"data-type=[\"']perso", attrs) or re.search(r"projet personnel|personal project", fold(side))
        pid = f"prj_pf_{sha(key, 8)}"
        if key in out:
            continue
        out[key] = {"id": pid, "name": name, "tags": " · ".join(tags[:3 if len(name) > 45 else 4]), "kind": "personal" if personal else "academic", **_dates(side),
                    "bullets": [{"id": f"{pid}_b{i}", "variants": [t], "skills": skills if i == 1 else [], "figures": sorted(numbers(t))}
                                for i, t in enumerate(texts, 1)]}
    return out


def _blocks(text: str) -> dict[str, tuple[int, int]]:
    """{id: (start, end)} of each project in the YAML text."""
    m = re.search(r"(?m)^projects:[^\n]*\n", text)
    if not m:
        return {}
    after = re.search(r"(?m)^[A-Za-z_]\w*:", text[m.end():])
    stop = m.end() + after.start() if after else len(text)
    first = re.search(r"(?m)^( *)- ", text[m.end():stop])
    if not first:
        return {}
    starts = [m.end() + x.start() for x in re.finditer(rf"(?m)^{first.group(1)}- ", text[m.end():stop])] + [stop]
    out = {}
    for a, b in zip(starts, starts[1:]):
        try:
            out[str(yaml.safe_load(text[a:b])[0]["id"])] = (a, b)
        except (yaml.YAMLError, KeyError, TypeError, IndexError):
            continue
    return out


def _aligned(item: dict, prof: dict) -> dict:
    """The names of your own skills for the technologies of a card (« freertos » = your « rtos »)."""
    known = {}
    for s in prof.get("skills") or []:
        for n in [s["name"], *(s.get("aliases") or [])]:
            known.setdefault(fold(n), s["name"])
    return {**item, "bullets": [{**b, "skills": list(dict.fromkeys(known.get(fold(x), x) for x in b["skills"]))} for b in item["bullets"]]}


def _said(item: dict) -> str:
    """What a reader sees of a project: the fingerprint that tells your edit from the text this module wrote."""
    return sha(json.dumps([item.get("name"), item.get("tags"), [b.get("variants") for b in item.get("bullets") or []]], ensure_ascii=False), 12)


def merge(pages: dict[str, dict[str, dict]], texts: dict[str, str], state: dict) -> tuple[dict[str, str], dict, list[tuple[str, str, str]]]:
    """(new YAML text per language changed, new state, what to tell you). Pure: no file, no network.
    state = {key: {"id", "<lang>": {"card": print of the card, "wrote": print of the project written, None = your words}}}."""
    from app.agent.agent001_profile_builder import _dump, _insert
    state, new, told = json.loads(json.dumps(state)), dict(texts), []
    for lang in [x for x in cl.LANGS if x in pages and x in texts]:
        prof = yaml.safe_load(texts[lang])
        mine = {str(p.get("id")): p for p in prof.get("projects") or []}
        text, add = texts[lang], []
        taken = {s["id"] for s in state.values()}
        for key, card in pages[lang].items():
            card = _aligned(card, prof)
            s, seen = state.get(key), _said(card)
            old, now = (s or {}).get(lang), mine.get(s["id"]) if s else None
            if old and old["card"] == seen:
                continue                                                # the card says the same thing: nothing to do
            if not old and now is None:                                 # is it already in your CV, in your own words?
                now = max((p for i, p in mine.items() if i not in taken), key=lambda p: cl.alike("projects", {**card, "id": None}, p), default=None)
                if now is not None and cl.alike("projects", {**card, "id": None}, now) < 0.6:
                    now = None
                if s is None:
                    s = state[key] = {"id": str(now["id"]) if now else card["id"]}
                taken |= {s["id"]} | ({str(now["id"])} if now else set())
            card = {**card, "id": s["id"], "bullets": [{**b, "id": f"{s['id']}_p{i}"} for i, b in enumerate(card["bullets"], 1)]}
            if not old and now is not None:
                s[lang] = {"card": seen, "wrote": None}                 # wrote None = your own words
            elif not old:
                add.append(card)
                told.append(("ajouté", card["name"], lang))
                s[lang] = {"card": seen, "wrote": seen}
            elif now is None:                                           # you removed it from your profile
                s[lang] = {**old, "card": seen}
            elif _said(now) != old["wrote"]:                            # written or edited by you: never overwritten
                told.append(("changé dans ton portfolio, mais ton profil garde tes propres mots : vérifie", card["name"], lang))
                s[lang] = {**old, "card": seen}
            else:
                a, b = _blocks(text)[s["id"]]
                pad = re.match(r" *", text[a:b]).group(0)
                tail = re.search(r"\n(?:[ \t]*(?:#[^\n]*)?\n)*\Z", text[a:b])
                block = "".join(pad + ln + "\n" for ln in _dump([card]).splitlines())
                text = text[:a] + block + (tail.group(0)[1:] if tail else "") + text[b:]
                told.append(("mis à jour", card["name"], lang))
                s[lang] = {"card": seen, "wrote": seen}
        gone = [k for k, s in state.items() if s.get(lang) and k not in pages[lang] and not s[lang].get("gone")]
        for k in gone:
            if state[k]["id"] in mine and state[k][lang]["wrote"]:
                told.append(("absent de ton portfolio maintenant, gardé dans ton profil", mine[state[k]["id"]]["name"], lang))
            state[k][lang]["gone"] = True
        for k in pages[lang]:
            state[k].get(lang, {}).pop("gone", None)
        text = _insert(text, "projects", add)
        prof = yaml.safe_load(text)
        known = {fold(x["name"]) for x in prof.get("skills") or []}
        extra = dict.fromkeys(x for p in prof.get("projects") or [] for b in p.get("bullets") or [] for x in b.get("skills") or [] if fold(x) not in known)
        new[lang] = _insert(text, "skills", [{"name": x, "level": "working"} for x in extra])
    return {k: v for k, v in new.items() if v != texts[k]}, state, told


def sentences_for_you(told: list[tuple[str, str, str]]) -> list[str]:
    """« Portfolio, profil français : 2 projet(s) ajouté(s) : A ; B. »"""
    groups: dict[tuple, list[str]] = {}
    for what, name, lang in told:
        groups.setdefault((what, lang), []).append(name if len(name) <= 45 else name[:44].rstrip() + "…")
    return [f"Portfolio, profil {cl.NAMES[lang]}, {what} : {' ; '.join(names)}." for (what, lang), names in groups.items()]


def sync(ctx) -> dict:
    """{"checked", "told", "problems"}: reads your pages, updates the profiles. A page that cannot be read changes nothing."""
    from app.agent import source_link as sl
    from app.agent.agent001_profile_builder import check_profile
    out = {"checked": False, "told": [], "problems": []}
    if not (ctx.config.get("portfolio") or {}).get("follow", True):
        return out
    waiting = [lg for lg in cl.LANGS if cl.draft_file(cl.profile_file(ctx.instance).parent, lg).is_file()]
    if waiting:                  # validating an older draft would undo what is written now: the follower waits for you
        return {**out, "waiting": waiting}
    pages, texts, urls = {}, {}, {}
    for lang in cl.LANGS:
        prof = cl.own_profile(ctx.instance, lang)
        url = str((((prof or {}).get("identity") or {}).get("links") or {}).get("portfolio") or "").strip()
        if not url or url in urls.values():
            continue
        urls[lang] = url
        try:
            http = sl.Http(ctx, "one_link")
            http.transport = ctx.transport or sl.pages._no_redirect_transport
            page = sl._direct(ctx, http, sl.normal_url(url))[0]
        except (sl.SourceError, ValueError, OSError) as exc:
            out["problems"].append(f"portfolio {cl.NAMES[lang]} non lu : {exc}")
            continue
        found = cards(page, lang, ctx.words["skill_lexicon"])
        if not found:
            continue                    # another layout: « Compléter avec ton portfolio » reads it on demand
        written = cl.text_language(" ".join(b["variants"][0] for p in found.values() for b in p["bullets"]))
        if written != lang:
            out["problems"].append(f"la page {url} n'est pas en {cl.NAMES[lang]}")
            continue
        pages[lang], texts[lang] = found, cl.profile_file(ctx.instance, lang).read_text(encoding="utf-8")
    if not pages:
        return out
    pair = cl.pair_state(ctx.instance)
    before = json.dumps(pair, sort_keys=True)
    new, state, told = merge(pages, texts, pair["portfolio"])
    for lang, text in new.items():
        bad = check_profile(yaml.safe_load(text))[0]
        if bad:
            out["problems"].append(f"profil {cl.NAMES[lang]} non modifié : {'; '.join(bad[:3])}")
            return out
    for lang, text in new.items():
        cl.replace_profile(ctx.instance, lang, text)
    pair["portfolio"] = state
    # a card with no English page: « Mettre à jour depuis l'autre langue » translates it
    if cl.own_profile(ctx.instance, "en") and any(lang == "fr" and what in ("ajouté", "mis à jour") and not any(
            s.get("en") for s in state.values() if s.get("fr") and s["fr"]["card"] == _said(c))
            for what, name, lang in told for c in pages["fr"].values() if c["name"] == name):
        pair["en_behind"] = True
    if json.dumps(pair, sort_keys=True) != before:
        cl.write_pair(ctx.instance, pair)
    return {**out, "checked": True, "told": sentences_for_you(told), "at": utc_now()}
