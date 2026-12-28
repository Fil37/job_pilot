"""TP_SOURCES (request of the user 2026-12-28: « tu as des outils venant de job_pilot qui peuvent te permettre d'avoir accès à
plusieurs types de sources »): the hands-on document is written from pages really read, not from the model's memory.

For each step: (1) the pages and example files named by the plan, (2) real example files found in the official GitHub
repository, (3) a web search (Agent Reach) when it is available. Same rules as the offers: https public addresses only,
robots.txt and refused sites respected, every redirect checked, no wall bypassed. What is read is cut to the passages
that speak of the step. A source that does not answer is simply absent: nothing is invented in its place."""
from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request

from app.agent import fold
from app.agent import source_link
from app.agent.common_http import Http, SourceError, html_to_text
from app.agent.common_profile import pdf_bytes_to_text

CODE_FILE = re.compile(r"\.(c|h|cpp|hpp|py|v|sv|vhd|vhdl|overlay|dtsi?|conf|ya?ml|json|m|cs|java|sh|ld|tcl|sdc|qsf|txt|md|rst|cmake)$|(^|/)kconfig[^/]*$", re.I)
MAX_FILE = 12_000_000


def raw_github(url: str) -> str:
    """A GitHub file page → the file itself."""
    m = re.match(r"https://github\.com/([\w.-]+)/([\w.-]+)/blob/(.+)$", url)
    return f"https://raw.githubusercontent.com/{m[1]}/{m[2]}/{m[3]}" if m else url


def fetch(ctx, http: Http, url: str) -> tuple[str, bytes, str]:
    """(content type, bytes, final address) of a public page; every redirect is checked like the first address."""
    for _ in range(6):
        refused = source_link._allowed(ctx, http, url)
        if refused:
            raise SourceError("access_denied", refused)
        req = urllib.request.Request(url, headers={"User-Agent": ctx.config["http"]["user_agent"], "Accept-Language": "en,fr;q=0.8",
                                                   "Accept": "text/html,application/pdf,text/plain,*/*;q=0.5"})
        try:
            with urllib.request.build_opener(source_link._Stop()).open(req, timeout=20) as r:  # noqa: S310 - https, checked above
                return r.headers.get_content_type(), r.read(MAX_FILE), url
        except urllib.error.HTTPError as exc:
            target = exc.headers.get("Location")
            if exc.code not in (301, 302, 303, 307, 308) or not target:
                raise SourceError("source_unavailable", f"HTTP {exc.code}") from exc
            url = urllib.parse.urljoin(url, target)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise SourceError("source_unavailable", type(exc).__name__) from exc
    raise SourceError("source_unavailable", "trop de redirections")


def read_source(ctx, http: Http, url: str) -> dict | None:
    """{"url", "title", "text"} of a page, a PDF or a code file, or None."""
    try:
        kind, data, final = fetch(ctx, http, raw_github(url))
        if kind == "application/pdf" or data[:5] == b"%PDF-":
            text, title = pdf_bytes_to_text(data), final.rsplit("/", 1)[-1]
        else:
            page = data.decode("utf-8", errors="replace")
            if kind == "text/html":
                m = re.search(r"<title[^>]*>(.*?)</title>", page[:200000], re.I | re.S)
                title, text = " ".join(html.unescape(m[1]).split()) if m else "", html_to_text(page)
            else:
                title, text = final.split("/", 3)[-1], page
        access = ctx.config.get("access") or {}
        if kind == "text/html" and source_link.is_page(text, access) or re.search(r"not found|introuvable|\b404\b", title, re.I):
            return None
    except (SourceError, RuntimeError, ValueError, OSError):
        return None
    return {"url": url, "title": title[:160], "text": text} if text.strip() else None


def passages(text: str, words: list[str], limit: int) -> str:
    """The parts of a long text that speak of the step (windows of lines, best ones first, kept in their order)."""
    if len(text) <= limit:
        return text
    lines, blocks, cur = text.splitlines(), [], []
    for ln in lines:
        cur.append(ln[:400])
        if sum(map(len, cur)) > 900:
            blocks.append("\n".join(cur))
            cur = []
    blocks.append("\n".join(cur))
    keys = [fold(w) for w in words if len(w) > 2]
    score = [(sum(min(fold(b).count(k), 4) * (3 if "_" in k or re.search(r"\d", k) else 1) for k in keys), -n) for n, b in enumerate(blocks)]
    keep, size = [], 0
    for s, minus in sorted(score, reverse=True):
        if s <= 0 or size + len(blocks[-minus]) > limit:
            continue
        keep.append(-minus)
        size += len(blocks[-minus])
    return "\n[...]\n".join(blocks[n] for n in sorted(keep)) or text[:limit]


def _repo_files(ctx, repo: str, cache: dict) -> list[str]:
    """The files of a public GitHub repository (one request per repository and per document)."""
    if repo not in cache:
        cache[repo] = []
        if re.fullmatch(r"[\w.-]+/[\w.-]+", repo or ""):
            headers = {"User-Agent": ctx.config["http"]["user_agent"], "Accept": "application/vnd.github+json"}
            try:
                req = urllib.request.Request(f"https://api.github.com/repos/{repo}/git/trees/HEAD?recursive=1", headers=headers)
                with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310 - fixed https host
                    cache[repo] = [x["path"] for x in json.load(r).get("tree", []) if x.get("type") == "blob" and CODE_FILE.search(x["path"])]
            except (urllib.error.URLError, OSError, ValueError, KeyError):
                pass
    return cache[repo]


def example_files(ctx, repo: str, words: list[str], cache: dict, limit: int = 2) -> list[str]:
    """Example files of the official repository whose path carries the words of the step."""
    keys = [fold(w) for w in words if len(w) > 1]
    scored = []
    for path in _repo_files(ctx, repo, cache):
        parts = set(re.split(r"[^a-z0-9]+", fold(path)))
        n = sum(1 for k in keys if set(re.split(r"[^a-z0-9]+", k)) - {""} <= parts)
        if n:
            example = bool(re.search(r"(^|/)(samples?|examples?|demos?)/", path, re.I))
            code = bool(re.search(r"\.(c|cpp|py|v|sv|vhd|vhdl|overlay|m|cs|java)$", path, re.I))
            scored.append((-n, not example, not code, path.count("/"), path))
    best = sorted(scored)[:limit]
    return [f"https://github.com/{repo}/blob/HEAD/{p}" for n, *_x, p in best if -n >= min(2, len(keys))]


def web_search(ctx, query: str, state: dict) -> list[str]:
    """Addresses found by Agent Reach; stopped for this document as soon as its free allowance is used up."""
    local = os.path.expanduser("~/.local/bin/agent-reach")
    exe = shutil.which("agent-reach") or (local if os.path.isfile(local) else None)
    if not exe or not query or state.get("closed"):
        return []
    try:
        data = json.loads(subprocess.run([exe, "web", "search", query[:200], "--limit", "4"], capture_output=True, text=True,
                                         timeout=45).stdout or "{}")
    except (subprocess.TimeoutExpired, OSError, ValueError):
        data = {}
    if not isinstance(data, dict) or not data.get("ok"):
        state["closed"] = True
        return []
    return [str(x["url"]) for x in data.get("items") or [] if isinstance(x, dict) and str(x.get("url")).startswith("https://")]


TOO_COMMON = 100


def step_sources(ctx, http: Http, look: dict, cfg: dict, cache: dict, parts: list[str] = ()) -> list[dict]:
    """The sources of one step: [{"url", "title", "text"}], the text cut to its useful passages."""
    look = look if isinstance(look, dict) else {}
    repo, repos = str(look.get("repo") or ""), cache.setdefault("repos", {})
    words = [str(w) for w in look.get("words") or []][:12]
    pages = cache.setdefault("pages", {})
    out, seen = [], set()

    def add(urls):
        for url in urls:
            if len(out) >= cfg["sources_per_step"]:
                return
            url = str(url)
            if url in seen or not url.startswith("https://"):
                continue
            seen.add(url)
            if url not in pages:
                pages[url] = read_source(ctx, http, url)
            if pages[url]:
                out.append({**pages[url], "text": passages(pages[url]["text"], words, cfg["source_chars"])})
    path_words = [str(w) for w in look.get("path_words") or []]
    add(example_files(ctx, repo, path_words, repos))
    # what the repository says of the very components of the project (device description, example): read once
    for part in parts:
        if repo and (repo, part) not in cache:
            cache[repo, part] = True
            named = [p for p in _repo_files(ctx, repo, repos) if fold(part) in fold(p)]
            if len(named) > TOO_COMMON:            # "STM32", "ESP32": a family, not a component; its files say nothing of this project
                named = []
            named.sort(key=lambda p: (not re.search(r"bindings|samples?/|examples?/", p, re.I), p.count("/"), len(p)))
            cache.setdefault("extra", []).extend(f"https://github.com/{repo}/blob/HEAD/{p}" for p in named[:2])
    if any(fold(p) in fold(" ".join([*words, *path_words])) for p in parts):
        add(cache.get("extra") or [])
    add((look.get("urls") or [])[:4])
    if len(out) < 2:
        add(web_search(ctx, str(look.get("query") or ""), cache))
    return out
