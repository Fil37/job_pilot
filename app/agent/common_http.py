"""Bounded HTTP client of a source and robots.txt rules (shared by agent002 and agent005, moved out of agent002 on
2026-11-23)."""
from __future__ import annotations

import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from app.agent import RunContext


class SourceError(Exception):
    def __init__(self, category: str, message: str):
        self.category = category
        super().__init__(message)


# =========================================================================== HTTP
class Http:
    """Bounded HTTP client of one source: generic User-Agent, delay between requests, request budget."""

    def __init__(self, ctx: RunContext, source_id: str):
        self.cfg, self.source_id = ctx.config, source_id
        self.left = ctx.config["budgets"]["http_requests_per_source"]
        self.transport = ctx.transport or _urllib_transport
        self.last = 0.0
        self.count = 0

    def request(self, method: str, url: str, *, headers=None, data: dict | None = None) -> tuple[int, str]:
        if self.left <= 0:
            raise SourceError("budget_exhausted", f"budget de requêtes de {self.source_id} épuisé")
        wait = self.cfg["http"]["min_delay_s"] - (time.monotonic() - self.last)
        if wait > 0 and self.transport is _urllib_transport:
            time.sleep(wait)
        self.left -= 1
        self.count += 1
        self.last = time.monotonic()
        h = {"User-Agent": self.cfg["http"]["user_agent"], "Accept": "application/json", **(headers or {})}
        return self.transport(method, url, h, data, self.cfg["timeouts_s"]["http_request"])

    def json(self, method: str, url: str, **kw):
        status, body = self.request(method, url, **kw)
        if status == 204:
            return None
        if status in (401, 403):
            raise SourceError("access_denied", f"HTTP {status} sur {urllib.parse.urlsplit(url).netloc}")
        if status == 404:
            raise SourceError("missing_data", f"HTTP 404 sur {urllib.parse.urlsplit(url).path}")
        if status not in (200, 206):
            raise SourceError("source_unavailable", f"HTTP {status} sur {urllib.parse.urlsplit(url).netloc}")
        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            raise SourceError("software_failure", f"JSON invalide reçu de {self.source_id}") from exc


def _urllib_transport(method, url, headers, data, timeout):
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    if body is not None:
        headers = {**headers, "Content-Type": "application/x-www-form-urlencoded"}
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")[:500]
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise SourceError("source_unavailable", f"réseau : {type(exc).__name__}") from exc


# =========================================================================== normalisation
def html_to_text(s: str) -> str:
    # <script>/<style> first, with their content: an enriched aggregator page (real case 2026-12-17, STMicro offer via
    # jobkuppler) otherwise leaks CSS like "@font-face{...}" into the description.
    s = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", s or "")
    s = html.unescape(s)
    s = re.sub(r"(?i)<\s*(br|/p|/li|/h\d|/div)\s*/?>", "\n", s)
    s = re.sub(r"(?i)<li[^>]*>", "\n• ", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t\xa0]+", " ", s)
    s = re.sub(r"(?m)^[ \t]+", "", s)                  # no leading space on a line (stripped tags leave gaps)
    s = re.sub(r"(?m)^•[ \t]*$", "", s)                # drop empty bullets from menus / nav
    return re.sub(r"\n\s*\n+", "\n", s).strip()


# Common Markdown marks left in by LinkedIn (agent-reach) and JS-rendered pages (Scrapling), removed so every
# source yields the same readable plain text. Conservative: only `**bold**` (not `_` / single `*`, which appear in
# snake_case and code), link text, line-start bullets, ATX headings and backticks.
_MD_LINK = re.compile(r"\[([^\]\n]+)\]\((?:[^)\s]+)\)")
_MD_HEADING = re.compile(r"(?m)^[ \t]{0,3}#{1,6}[ \t]+")
_MD_BULLET = re.compile(r"(?m)^[ \t]{0,3}[-*+][ \t]+")
_MD_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
_MD_CODE = re.compile(r"`+")


def clean_description(text: str | None) -> str:
    """One readable plain-text form of an offer description for every source: HTML stripped (html_to_text), then the
    common Markdown marks removed. Idempotent on text that is already plain, so a source hands its raw payload here
    without cleaning it first; the whole project writes a description only through this."""
    s = html_to_text(text or "")
    s = _MD_LINK.sub(r"\1", s)
    s = _MD_HEADING.sub("", s)
    s = _MD_BULLET.sub("• ", s)
    s = _MD_BOLD.sub(r"\1", s)
    s = _MD_CODE.sub("", s)
    return re.sub(r"\n\s*\n+", "\n", s).strip()


def robots_rules(text: str) -> list[tuple[str, str]]:
    """(allow|disallow, pattern) of the 'User-agent: *' group."""
    rules, active = [], False
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (x.strip() for x in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            active = value == "*"
        elif active and key in ("allow", "disallow") and value:
            rules.append((key, value))
    return rules


def robots_allowed(rules: list[tuple[str, str]], path: str) -> bool:
    """Longest matching rule wins (RFC 9309), '*' wildcard and '$' end anchor supported."""
    best, verdict = -1, True
    for kind, pattern in rules:
        rx = re.escape(pattern).replace(r"\*", ".*")
        rx = rx[:-2] + "$" if rx.endswith(r"\$") else rx
        if re.match(rx, path) and len(pattern) > best:
            best, verdict = len(pattern), kind == "allow"
    return verdict


def robots_allowed_by_settings(ctx, rules: list[tuple[str, str]], path: str) -> bool:
    """Use the user's centralized Settings toggle; default behavior follows robots.txt."""
    access = ctx.config.get("access") or {}
    return bool(access.get("allow_robots_blocked")) or robots_allowed(rules, path)


def restricted_host(url: str, access: dict) -> dict | None:
    """Return the configured restriction for a host, including its subdomains."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower().rstrip(".")
    for rule in access.get("restricted_sites") or []:
        domain = str(rule.get("host") or "").lower().strip().lstrip(".")
        if domain and (host == domain or host.endswith("." + domain)):
            return rule
    return None


def blocked_challenge(text: str, access: dict) -> bool:
    """Detect challenge pages from the centralized marker list before any render fallback."""
    content = (text or "").casefold()
    return any(str(marker).strip().casefold() in content for marker in access.get("blocked_challenges") or []
               if str(marker).strip())
