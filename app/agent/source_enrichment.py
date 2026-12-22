"""Optional Exa discovery for incomplete offers; snippets only discover URLs, fetched pages supply the text."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from app.agent import fold, sha, utc_now, upsert
from app.agent.common_http import (Http, SourceError, _urllib_transport, blocked_challenge, clean_description,
                                   page_offer_text, robots_allowed, robots_rules, restricted_host)

_RENDERER_PREPARED = False

STOP = {"de", "du", "des", "la", "le", "les", "l", "d", "et", "a", "au", "aux", "h", "f", "hf",
        "emploi", "offre", "job", "jobs", "recrutement", "recrute", "cdi", "cdd", "ingenieur", "ingenieure"}


# EMPLOYER_FIRST: the employer's own career site or its recruiting tool (ATS) is tried before a job aggregator, which
# copies the offer inside its own menus. Only the ORDER changes: an aggregator is still tried, and accepted, when no
# better page matches (real case 2026-12-17: STMicro, only jobkuppler had the offer).
ATS_HOSTS = ("eightfold.ai", "myworkdayjobs.com", "myworkdaysite.com", "greenhouse.io", "lever.co", "ashbyhq.com",
             "smartrecruiters.com", "successfactors.", "taleo.net", "icims.com", "teamtailor.com", "welcomekit.co",
             "workable.com", "recruitee.com", "jobvite.com", "breezy.hr", "softgarden.",
             "personio.", "oraclecloud.com", "csod.com", "flatchr.io", "digitalrecruiters.com")
AGGREGATOR_HOSTS = ("jobkuppler.", "bebee.com", "glassdoor.", "indeed.", "jooble.", "talent.com", "hellowork.com",
                    "jobijoba.", "optioncarriere.", "adzuna.", "jobted.", "careerjet.", "neuvoo.", "monster.",
                    "linkedin.com", "jobrapido.", "whatjobs.", "emploi.lefigaro.fr", "meteojob.", "regionsjob.",
                    "workmundi.")
_COMPANY_NOISE = {"france", "group", "groupe", "sas", "sasu", "sarl", "inc", "ltd", "gmbh", "international", "europe",
                  "services", "solutions", "technologies", "company"}


def _candidate_rank(offer: dict, url: str) -> int:
    """0: the employer's site or its ATS; 1: any other page; 2: a known aggregator. Used for a stable sort only."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if any(h in host for h in ATS_HOSTS):
        return 0
    if any(h in host for h in AGGREGATOR_HOSTS):
        return 2
    company = _tokens(offer.get("company") or "") - _COMPANY_NOISE
    if company & _tokens(host.replace(".", " ").replace("-", " ")):
        return 0
    return 0 if _domain_is_company(host, offer.get("company") or "") else 1


def _domain_is_company(host: str, company: str) -> bool:
    """The site's own name (st in careers.st.com) is the company's: it starts one of its words (st ->
    STMicroelectronics), begins with one (thalesgroup -> Thales) or is its initials (edf -> Électricité de France). Two letters at least; a wrong guess only
    moves a page up the order, it never discards one."""
    labels = [x for x in host.split(".") if x and x != "www"]
    if len(labels) < 2:
        return False
    name = labels[-3] if len(labels) >= 3 and labels[-2] in ("co", "com", "gouv", "org") else labels[-2]
    if len(name) < 2:
        return False
    words = re.findall(r"[a-z0-9]+", fold(company))
    acronyms = {"".join(w[0] for w in words), "".join(w[0] for w in words if w not in STOP)}
    own = [w for w in words if w not in _COMPANY_NOISE and w not in STOP]
    return (any(w.startswith(name) or (len(w) >= 4 and name.startswith(w)) for w in own)
            or name in {a for a in acronyms if len(a) >= 2})


def _tokens(text: str) -> set[str]:
    return {x for x in re.findall(r"[a-z0-9+#]+", fold(text)) if len(x) > 2 and x not in STOP}


def _public_https(url: str) -> bool:
    p = urllib.parse.urlsplit(url)
    host = p.hostname or ""
    if p.scheme != "https" or not host or p.username or p.password or p.port not in (None, 443):
        return False
    if host.lower() in {"localhost", "localhost.localdomain"} or host.endswith((".localhost", ".local", ".internal")):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        try:
            addresses = {ipaddress.ip_address(item[4][0]) for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
        except (OSError, ValueError):
            return False
        return bool(addresses) and all(ip.is_global for ip in addresses)


def _robots_ok(ctx, http: Http, url: str) -> bool:
    access = ctx.config.get("access") or {}
    if access.get("allow_robots_blocked"):
        return True
    p = urllib.parse.urlsplit(url)
    try:
        status, body = http.request("GET", urllib.parse.urlunsplit((p.scheme, p.netloc, "/robots.txt", "", "")),
                                    headers={"Accept": "text/plain"})
    except SourceError:
        return False
    if status == 404:
        return True
    if status != 200:
        return False
    return robots_allowed(robots_rules(body), p.path or "/")


def _no_redirect_transport(method, url, headers, data, timeout):
    """Fetch only the requested host. A redirect is rechecked as a separate Exa candidate."""
    request = urllib.request.Request(url, headers=headers, data=data, method=method)
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")[:500]
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise SourceError("source_unavailable", f"réseau : {type(exc).__name__}") from exc


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _render_page(ctx, url: str) -> str | None:
    global _RENDERER_PREPARED
    cfg = ctx.config.get("render") or {}
    if not cfg.get("enabled"):
        return None
    cmd = cfg.get("cmd", "scrapling")
    exe = shutil.which(cmd) or (os.path.expanduser(f"~/.local/bin/{cmd}")
                                if os.path.isfile(os.path.expanduser(f"~/.local/bin/{cmd}")) else None)
    if not exe:
        return None
    if not _RENDERER_PREPARED:
        # RENDER_INSTALL_BEST_EFFORT: `scrapling install` pulls the Fetchers' browser deps on a fresh machine, but its
        # system-package step (patchright install-deps chromium) needs root and returns non-zero where the libraries
        # are already present — and `extract fetch` then works anyway. So its exit code never gates rendering: the old
        # hard-fail silently disabled a working renderer AND re-ran the 300 s install on every call. The fetch below
        # is the real test (a genuinely missing browser makes it return non-zero → None).
        try:
            subprocess.run([exe, "install"], capture_output=True, text=True,
                           timeout=float(cfg.get("install_timeout_s", 300)))
        except (subprocess.TimeoutExpired, OSError, ValueError):
            pass
        _RENDERER_PREPARED = True
    # RENDER_AS_HTML: Scrapling picks its output format from the file extension. HTML (not Markdown) keeps the page's
    # <main>/<nav>/<footer> marks and JobPosting data, so a rendered page goes through the same page_offer_text as a
    # fetched one. (`--ai-targeted` was tried on the real jobkuppler page on 2026-12-18: the country menu stayed.)
    fd, out = tempfile.mkstemp(suffix=".html")
    os.close(fd)
    try:
        proc = subprocess.run([exe, "extract", "fetch", url, out, "--headless",
                               "--timeout", str(int((cfg.get("timeout_ms") or 30000)))],
                              capture_output=True, text=True, timeout=float(cfg.get("timeout_s", 90)))
        if proc.returncode != 0:
            return None
        page = Path(out).read_text(encoding="utf-8", errors="replace").strip()
        return page_offer_text(page) if page else None
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return None
    finally:
        try:
            os.remove(out)
        except OSError:
            pass


# OFFER_BODY: a page can name the title, the company and the city without holding the offer: an aggregator page made
# of menus, adverts and "similar offers", or a careers page listing every open role. A real offer describes the job,
# so it uses several of these words; a page with fewer than OFFER_BODY_MIN of them is not taken as the offer's text.
OFFER_BODY_WORDS = ("mission", "profil", "competence", "experience", "responsabilit", "diplom", "formation",
                    "qualification", "requirement", "responsibilit", "skills", "you will", "vous serez", "vous etes",
                    "votre role", "your role", "about the role", "nous recherchons", "we are looking", "maitrise",
                    "connaissance", "aufgaben", "erfahrung", "kenntnisse", "anforderungen")
OFFER_BODY_MIN = 3


def _has_offer_body(text: str) -> bool:
    folded = fold(text)
    return sum(1 for w in OFFER_BODY_WORDS if w in folded) >= OFFER_BODY_MIN


def _same_offer(offer: dict, result_title: str, url: str, text: str) -> bool:
    needed = _tokens(offer.get("title") or "")
    found = _tokens(result_title + " " + text[:8000])
    company = _tokens(offer.get("company") or "")
    place = _tokens(offer.get("location") or "")
    path_tokens = _tokens(urllib.parse.urlsplit(url).netloc + " " + urllib.parse.urlsplit(url).path)
    if not needed or len(needed & found) / len(needed) < 0.72:
        return False
    if company and not (company & (found | path_tokens)):
        return False
    if place and not (place & (found | path_tokens)):
        return False
    if not _has_offer_body(text):
        return False
    return len(text.strip()) >= int((offer.get("min_text_chars") or 600))


def complete_partial_offers(ctx, *, limit: int, text_changed) -> dict:
    """Find and verify full text for a few incomplete active offers; never stores Exa's result snippet."""
    spec = ctx.config["sources"].get("offer_enrichment") or {}
    started = utc_now()
    stats = {"searched": 0, "enriched": 0, "no_match": 0, "failed": 0, "queries": 0}
    if not spec.get("enabled"):
        return {**stats, "status": "disabled"}
    exe = shutil.which(spec.get("cmd", "agent-reach"))
    if not exe:
        local = os.path.expanduser(f"~/.local/bin/{spec.get('cmd', 'agent-reach')}")
        exe = local if os.path.isfile(local) else None
    if not exe:
        stats["status"] = "not_configured"
        with ctx.connect() as c:
            upsert(c, ctx.rows, "source_runs", {"run_id": ctx.run_id, "source_id": "offer_enrichment",
                   "status": stats["status"], "queried": 0, "fetched": 0, "new_offers": 0,
                   "merged": 0, "discarded": 0, "error": "Agent Reach non disponible",
                   "started_at": started, "completed_at": utc_now()})
        return stats
    with ctx.connect() as c:
        offers = [dict(r) for r in c.execute(
            "SELECT offer_id,title,company,location,url,description,source_id FROM offers "
            "WHERE status IN ('new','stale') AND (description_complete=0 OR "
            "(description_complete IS NULL AND length(description)<600)) "
            "ORDER BY CASE WHEN description_complete=0 THEN 0 ELSE 1 END,last_seen_at DESC LIMIT ?", (limit,))]
    access = ctx.config.get("access") or {}
    http = Http(ctx, "offer_enrichment")
    if ctx.transport is None or ctx.transport is _urllib_transport:
        # Do not silently follow redirects into a domain which was never checked against Settings/robots.txt.
        http.transport = _no_redirect_transport
    for offer in offers:
        stats["searched"] += 1
        query = " ".join(x for x in (f'"{offer["title"]}"', f'"{offer["company"]}"', offer.get("location"), "emploi") if x)
        try:
            proc = subprocess.run([exe, "web", "search", query, "--limit", str(int(spec.get("max_results", 5)))],
                                  capture_output=True, text=True, timeout=float(spec.get("timeout_s", 60)))
            stats["queries"] += 1
            data = json.loads(proc.stdout or "{}")
        except (subprocess.TimeoutExpired, OSError, json.JSONDecodeError):
            stats["failed"] += 1
            continue
        if proc.returncode != 0 or not isinstance(data, dict) or not data.get("ok"):
            stats["failed"] += 1
            continue
        candidates = [x for x in data.get("items", []) if isinstance(x, dict) and x.get("url")]
        candidates.sort(key=lambda x: _candidate_rank(offer, str(x.get("url") or "")))     # EMPLOYER_FIRST, stable
        accepted = False
        for item in candidates[:int(spec.get("max_pages_per_offer", 3))]:
            url = str(item.get("url") or "").strip()
            if not _public_https(url) or restricted_host(url, access) or not _robots_ok(ctx, http, url):
                continue
            try:
                status, page = http.request("GET", url, headers={"Accept": "text/html,application/xhtml+xml"})
            except SourceError:
                continue
            if status != 200:
                continue                  # A login, CAPTCHA, or bot wall is never sent through a renderer.
            text = page_offer_text(page)          # PAGE_MAIN_TEXT: the offer, not the site's menus and footer
            if blocked_challenge(text, access):
                continue
            if len(text) < int((ctx.config.get("render") or {}).get("near_empty_chars", 500)):
                rendered = _render_page(ctx, url)
                if rendered and not blocked_challenge(rendered, access):
                    text = rendered
            if not _same_offer(offer, str(item.get("title") or ""), url, text):
                continue
            with ctx.connect() as c:
                changed = c.execute("UPDATE offers SET description=?,description_complete=1 WHERE offer_id=? "
                                    "AND (description_complete=0 OR description_complete IS NULL)",
                                    (clean_description(text), offer["offer_id"]))
                if changed.rowcount:
                    text_changed(c, offer["offer_id"])
                    upsert(c, ctx.rows, "offer_aliases", {"source_id": "offer_enrichment",
                           "external_id": sha(f"{offer['offer_id']}:{url}", 20), "offer_id": offer["offer_id"],
                           "url": url, "seen_at": utc_now()})
                    stats["enriched"] += 1
                    accepted = True
                    break
        if not accepted:
            stats["no_match"] += 1
    stats["status"] = "succeeded" if not stats["failed"] else ("partial" if stats["queries"] else "failed")
    with ctx.connect() as c:
        upsert(c, ctx.rows, "source_runs", {"run_id": ctx.run_id, "source_id": "offer_enrichment",
               "status": stats["status"], "queried": http.count + stats["queries"], "fetched": stats["enriched"],
               "new_offers": 0, "merged": stats["enriched"], "discarded": 0, "error": None,
               "started_at": started, "completed_at": utc_now()})
    return stats
