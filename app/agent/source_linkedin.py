"""LinkedIn jobs through Agent Reach. Default backend `public-web`: public /jobs/view/ pages only, NO login and NO
browser needed — the `jobs` action already returns the full posting text. (The `opencli` backend exists too but needs
`agent-reach login linkedin`; this source falls back to `linkedin read` for it.) No API key, no scraping by job_pilot
itself. Enabled by default on the public-web backend; stays 'not_configured' when agent-reach is absent or the chosen
backend is not set up. The posting text (often Markdown) is normalised like every other source through
make_offer -> clean_description, so the description reads as plain text on the offer page."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess

from app.agent import RunContext
from app.agent.common_http import Http, SourceError
from app.agent.source_base import _title_wanted, make_offer

JOB_ID = re.compile(r"/jobs/view/(?:[^/?#]*-)?(\d+)", re.I)        # /jobs/view/<id> or /jobs/view/<slug>-<id>
JOB_AT = re.compile(r"/jobs/view/.+-at-([^/?#]+?)-\d+", re.I)      # LinkedIn slug carries the company: ...-at-<company>-<id>
TITLE_SUFFIX = re.compile(r"\s*[|·–—-]\s*LinkedIn.*$", re.I)
_NEEDS_USER = {"NEED_SETUP", "NEED_LOGIN", "NOT_INSTALLED", "BAD_INPUT"}


def _reach(ctx: RunContext, args: list[str], timeout: int) -> list[dict]:
    """Run one agent-reach command and return its items; turn a 'not ready' answer (binary absent, backend not set
    up, login required) into a misconfiguration SourceError (shown 'not_configured' with the fix), never a crash."""
    exe = ctx.config["sources"]["linkedin"].get("cmd") or "agent-reach"
    resolved = shutil.which(exe)
    if resolved is None and not (os.path.isabs(exe) and os.access(exe, os.X_OK)):
        raise SourceError("misconfiguration", "agent-reach introuvable : installe-le pour utiliser la source LinkedIn.")
    try:
        done = subprocess.run([resolved or exe, *args], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise SourceError("source_unavailable", f"agent-reach a dépassé {timeout} s")
    try:
        data = json.loads(done.stdout or "{}")
    except json.JSONDecodeError:
        raise SourceError("software_failure", "réponse d'agent-reach illisible")
    if not data.get("ok"):
        err = data.get("error") or {}
        code, hint = err.get("code"), (err.get("hint") or err.get("message") or "")
        if code in _NEEDS_USER:
            raise SourceError("misconfiguration", f"LinkedIn via agent-reach pas prêt ({code}). {hint}".strip())
        raise SourceError("source_unavailable", f"agent-reach linkedin : {err.get('message') or code or 'échec'}")
    return data.get("items") or []


def _canonical(item: dict) -> tuple[str | None, str | None, str | None]:
    """(canonical /jobs/view/<id> URL, job id, company from the slug or None). The listing only has to yield the id;
    LinkedIn's slug usually carries the employer as '...-at-<company>-<id>'."""
    url = next((str(item[k]) for k in ("url", "link", "job_url", "jobUrl", "permalink", "canonical_url")
                if JOB_ID.search(str(item.get(k) or ""))), "")
    if not url:
        m = JOB_ID.search(json.dumps(item, ensure_ascii=False))
        if m:
            url = f"https://www.linkedin.com/jobs/view/{m.group(1)}"
        else:
            jid0 = str(item.get("jobId") or item.get("job_id") or item.get("id") or "").strip()
            return (f"https://www.linkedin.com/jobs/view/{jid0}", jid0, None) if jid0.isdigit() else (None, None, None)
    jid = JOB_ID.search(url).group(1)
    at = JOB_AT.search(url)
    company = at.group(1).replace("-", " ").strip().title() if at else None
    return url, jid, company


def _title(text: str, fallback: str | None) -> str | None:
    """The job title: the first '# ...' heading of the posting text (clean), else the listing title without its
    'X recrute pour des postes de …' preamble and its ' | LinkedIn' suffix."""
    for line in (text or "").splitlines():
        s = line.strip()
        if s.startswith("#"):
            return s.lstrip("#").strip() or None
    t = TITLE_SUFFIX.sub("", (fallback or "").strip()).strip()
    return re.sub(r"(?i)^.*?\brecrute pour des postes de\s+", "", t).strip() or None


def fetch_linkedin(ctx: RunContext, http: Http, terms: dict) -> tuple[list[dict], int]:
    """For each of the profile's title terms, `linkedin jobs <term> --backend <backend>`; keep postings whose title
    matches, map to the common offer format. In public-web the listing item carries the full `text`; otherwise a
    `linkedin read` fills the description. All access is Agent Reach's; job_pilot stores no LinkedIn credential."""
    spec = ctx.config["sources"]["linkedin"]
    timeout = int(spec.get("timeout_s", 90))
    limit = int(spec.get("max_per_query", 10))
    backend = (spec.get("backend") or "public-web").strip()
    location = (spec.get("location") or "").strip() or None
    if not location:
        criteria = ctx.instance.get("criteria") or {}
        if criteria.get("mobility_france"):
            location = "France"
        else:
            zones = [str(zone.get("label") or "").strip() for zone in criteria.get("zones") or []]
            zones = [zone for zone in zones if zone]
            if zones:
                location = ", ".join(zones)
    out, seen, queries = [], set(), 0
    for term in sorted(terms["title"])[: int(spec.get("max_queries", 3))]:
        args = ["linkedin", "jobs", term, "--backend", backend, "--limit", str(limit)]
        if location:
            args += ["--location", location]
        items = _reach(ctx, args, timeout)
        queries += 1
        for item in items:
            url, jid, company = _canonical(item)
            if not jid or jid in seen:
                continue
            seen.add(jid)
            text = (item.get("text") or item.get("description") or "").strip()
            contract = None
            if not text:                                   # opencli/login shape: read the detail page
                detail = _reach(ctx, ["linkedin", "read", url, "--backend", backend], timeout)
                queries += 1
                d = detail[0] if detail else {}
                text = (d.get("description") or d.get("text") or "").strip()
                company = company or d.get("company")
                contract = d.get("job_type")
                title = _title(text, d.get("title") or item.get("title"))
            else:
                title = _title(text, item.get("title"))
            if not title or not _title_wanted(title, terms):
                continue
            offer = make_offer(ctx.words, source_id="linkedin", external_id=jid, title=title, company=company,
                               url=url, description=text, contract=contract,
                               location=item.get("location") or location)
            if offer:
                out.append(offer)
    return out, queries
