"""LinkedIn jobs through Agent Reach (`agent-reach linkedin jobs` / `linkedin read`): no API key and no scraping
by job_pilot itself — Agent Reach performs the access (the user's own browser session) and job_pilot only reads the
public /jobs/view/ pages it returns. Off by default; the source stays 'not_configured' until the user has run
`agent-reach add linkedin` and `agent-reach login linkedin`. Wired like a connector (user request 2026-12-16):
job_pilot does not install or log in to anything, it only calls the already-installed CLI."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess

from app.agent import RunContext
from app.agent.common_http import Http, SourceError
from app.agent.source_base import _title_wanted, make_offer

JOB_VIEW = re.compile(r"https?://[^\s\"']*linkedin\.com/jobs/view/(\d+)", re.I)
_NEEDS_USER = {"NEED_SETUP", "NEED_LOGIN", "NOT_INSTALLED", "BAD_INPUT"}


def _reach(ctx: RunContext, args: list[str], timeout: int) -> list[dict]:
    """Run one agent-reach command and return its items; turn a 'not ready' answer into a misconfiguration
    SourceError (shown as 'not_configured' with the fix) rather than a failure."""
    exe = ctx.config["sources"]["linkedin"].get("cmd") or "agent-reach"
    resolved = shutil.which(exe)
    if resolved is None and not (os.path.isabs(exe) and os.access(exe, os.X_OK)):
        raise SourceError("misconfiguration", "agent-reach introuvable : installe-le puis `agent-reach add linkedin` "
                                              "et `agent-reach login linkedin`.")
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
            raise SourceError("misconfiguration", f"LinkedIn via agent-reach pas prêt ({code}). "
                                                  f"Fais `agent-reach add linkedin` puis `agent-reach login linkedin`. {hint}")
        raise SourceError("source_unavailable", f"agent-reach linkedin : {err.get('message') or code or 'échec'}")
    return data.get("items") or []


def _job_url(item: dict) -> tuple[str | None, str | None]:
    """A listing item only has to yield the canonical /jobs/view/<id> URL; the authoritative fields come from the
    detail read. Robust to the exact listing shape: try the usual link fields, then the whole payload, then a bare id."""
    for k in ("url", "link", "job_url", "jobUrl", "permalink", "canonical_url"):
        m = JOB_VIEW.search(str(item.get(k) or ""))
        if m:
            return f"https://www.linkedin.com/jobs/view/{m.group(1)}", m.group(1)
    m = JOB_VIEW.search(json.dumps(item, ensure_ascii=False))
    if m:
        return f"https://www.linkedin.com/jobs/view/{m.group(1)}", m.group(1)
    jid = str(item.get("jobId") or item.get("job_id") or item.get("id") or "").strip()
    return (f"https://www.linkedin.com/jobs/view/{jid}", jid) if jid.isdigit() else (None, None)


def fetch_linkedin(ctx: RunContext, http: Http, terms: dict) -> tuple[list[dict], int]:
    """For each of the profile's title terms: `linkedin jobs <term>` to list postings, then `linkedin read <url>`
    for the authoritative title/company/location/description. Public /jobs/view/ pages only; titles filtered like
    every other source. All access is Agent Reach's; job_pilot stores no LinkedIn credential."""
    spec = ctx.config["sources"]["linkedin"]
    timeout = int(spec.get("timeout_s", 90))
    limit = int(spec.get("max_per_query", 10))
    location = (spec.get("location") or "").strip() or None
    out, seen, queries = [], set(), 0
    for term in sorted(terms["title"])[: int(spec.get("max_queries", 3))]:
        args = ["linkedin", "jobs", term, "--limit", str(limit)]
        if location:
            args += ["--location", location]
        listing = _reach(ctx, args, timeout)
        queries += 1
        for item in listing:
            url, jid = _job_url(item)
            if not jid or jid in seen:
                continue
            seen.add(jid)
            detail = _reach(ctx, ["linkedin", "read", url], timeout)
            queries += 1
            d = detail[0] if detail else {}
            title = (d.get("title") or item.get("title") or "").strip()
            if not title or not _title_wanted(title, terms):
                continue
            offer = make_offer(ctx.words, source_id="linkedin", external_id=jid, title=title,
                               company=d.get("company") or item.get("company"), url=url,
                               description=d.get("description") or "",
                               location=d.get("location") or item.get("location"), contract=d.get("job_type"))
            if offer:
                out.append(offer)
    return out, queries
