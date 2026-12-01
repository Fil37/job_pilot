"""Job alerts that job sites send to YOUR mailbox (LinkedIn, Meteojob, APEC, employer career sites on SuccessFactors
'jobs2web'). User request 2026-12-01: « tu peux faire la lecture des offres qui me sont envoyées par mail par les
sites comme Meteojob ».

MAIL_ALERTS rules:
- the mailbox stays read-only (common_mail.ReadOnlyMailbox: EXAMINE, SEARCH, FETCH BODY.PEEK; never marked as read);
- only the senders listed in settings.sources.mail_alerts.senders are searched; no other mail is opened;
- only the offer lines of the alert are kept (title, company, place, contract, salary, offer number); your name, the
  greeting, tracking and login tokens of the links are dropped: the stored link is rebuilt from the offer number;
- the job sites' pages are NEVER read by the program (LinkedIn, Meteojob, HelloWork and WTTJ forbid automated reading,
  APEC blocks robots): the offer is stored as an excerpt (description_complete = 0); its full text arrives when the
  same job is found on an allowed source (France Travail), or when you paste it on the offer page.
"""
from __future__ import annotations

import base64
import email
import email.utils
import html
import imaplib
import os
import re
import urllib.parse
from datetime import datetime, timedelta, timezone
from email import policy
from html.parser import HTMLParser

from app.agent import RunContext
from app.agent.common_http import Http, SourceError
from app.agent.common_mail import ReadOnlyMailbox
from app.agent.source_base import _title_wanted, make_offer

SITE_LABELS = {"linkedin": "LinkedIn", "meteojob": "Meteojob", "apec": "APEC", "jobs2web": "site carrière"}
LINKEDIN_NOISE = re.compile(r"^(your job alert for|this company is actively hiring|apply with resume|be an early "
                            r"applicant|actively recruiting|promoted|\d+\s+(school alum|connection|company alum)|see all "
                            r"jobs|manage your job alerts)", re.I)


def connect(cfg: dict):
    """Overridable in tests (fake mailbox)."""
    return imaplib.IMAP4_SSL(cfg["host"], int(cfg.get("port", 993)), timeout=60)


# =========================================================================== one parser per site
def parse_linkedin(text: str) -> list[dict]:
    """Text part: blocks separated by dashes; title, company, place, then 'View job: <link>'."""
    out = []
    for block in re.split(r"\n-{10,}\s*\n", text):
        m = re.search(r"View job:\s*https?://[^\s]*?/jobs/view/(\d+)", block)
        if not m:
            continue
        lines = [ln.strip() for ln in block[:m.start()].splitlines() if ln.strip() and not LINKEDIN_NOISE.match(ln.strip())]
        if len(lines) < 2:
            continue
        out.append({"external_id": m.group(1), "title": lines[0], "company": lines[1],
                    "location": lines[2] if len(lines) > 2 else None,
                    "url": f"https://www.linkedin.com/jobs/view/{m.group(1)}/"})
    return out


def parse_meteojob(text: str) -> list[dict]:
    """Text part: title, 'Pour voir l'offre ... : <link>', 'COMPANY -', contract, '- duration', '- Place (dd) - Region',
    '- salary'."""
    out = []
    for block in re.split(r"\n\s*-{10,}\s*\n", html.unescape(text)):
        m = re.search(r"Pour voir l'offre[^:]*:\s*https?://www\.meteojob\.com/jobs/(\d+)", block)
        if not m:
            continue
        before = [ln.strip() for ln in block[:m.start()].splitlines() if ln.strip()]
        after = [ln.strip() for ln in block[m.end():].splitlines()[1:] if ln.strip()]
        if not before or not after:
            continue
        dashed = [ln.lstrip("- ").strip() for ln in after[1:] if ln.startswith("-")]
        plain_ = [ln for ln in after[1:] if not ln.startswith("-")]
        out.append({"external_id": m.group(1), "title": before[-1], "company": after[0].rstrip(" -").strip(),
                    "contract": plain_[0] if plain_ else None,
                    "location": next((d for d in dashed if re.search(r"\(\d{2,3}|2[AB]\)", d)), None),
                    "salary_text": next((d for d in dashed if "€" in d), None),
                    "url": f"https://www.meteojob.com/jobs/{m.group(1)}"})
    return out


class _Links(HTMLParser):
    """(link, text) pairs of an HTML mail, in order."""

    def __init__(self):
        super().__init__()
        self.items, self._href, self._text = [], None, []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href, self._text = dict(attrs).get("href") or "", []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            text = re.sub(r"\s+", " ", "".join(self._text)).strip()
            if text:
                self.items.append((self._href, text))
            self._href = None


def _links(html_text: str) -> list[tuple[str, str]]:
    p = _Links()
    p.feed(html_text)
    return p.items


def _apec_offer_number(href: str) -> str | None:
    """APEC redirect links carry base64 'e' = 'p1=www.apec.fr&p2=<offer number>' (no identifier of yours is kept)."""
    e = urllib.parse.parse_qs(urllib.parse.urlsplit(href).query).get("e", [""])[0]
    try:
        dec = base64.b64decode(e + "=" * (-len(e) % 4)).decode("utf-8", "replace")
    except ValueError:
        return None
    m = re.search(r"(?:^|&)p2=([0-9]{5,12}[A-Z]?)(?:&|$)", dec)
    return m.group(1) if m else None


def parse_apec(html_text: str) -> list[dict]:
    """HTML: each offer = consecutive links to the same offer number: title, company, 'CDI •', 'Place - dd'."""
    groups: dict[str, list[str]] = {}
    for href, text in _links(html_text):
        num = _apec_offer_number(href)
        if num:
            groups.setdefault(num, []).append(text.rstrip(" •").strip())
    out = []
    for num, texts in groups.items():
        if len(texts) < 2:
            continue
        out.append({"external_id": num, "title": texts[0], "company": texts[1],
                    "contract": texts[2] if len(texts) > 2 else None, "location": texts[3] if len(texts) > 3 else None,
                    "url": f"https://www.apec.fr/candidat/recherche-emploi.html/emploi/detail-offre/{num}"})
    return out


def parse_jobs2web(html_text: str, company: str) -> list[dict]:
    """HTML of a SuccessFactors career site alert: links '<site>/job/<slug>/<number>/' named 'Title - City, FR'."""
    out = []
    for href, text in _links(html_text):
        m = re.match(r"(https://[\w.-]+)/job/[^?#]*?/(\d{5,})/?", href)
        if not m:
            continue
        title, _, place = text.rpartition(" - ")
        out.append({"external_id": m.group(2), "title": title or text, "company": company, "location": place or None,
                    "url": m.group(0) if m.group(0).endswith("/") else m.group(0) + "/"})
    return out


def place(text: str | None) -> str | None:
    """Places in France Travail's form, so that the same job from two sources merges (dedup key = company, title,
    city): 'Saint-Nazaire (44) - Pays de la Loire' and 'Toulouse - 31' -> '44 - Saint-Nazaire', '31 - Toulouse';
    'Wissous, FR' -> 'Wissous, France'."""
    if not text:
        return None
    t = text.strip()
    m = re.match(r"^(.+?)\s*\((\d{2,3}|2[AB])\)", t) or re.match(r"^(.+?)\s+-\s+(\d{2,3}|2[AB])$", t)
    if m:
        return f"{m.group(2)} - {m.group(1).strip()}"
    return re.sub(r",\s*FR$", ", France", t)


def parse_alert(site: str, msg) -> list[dict]:
    return [{**o, "location": place(o.get("location"))} for o in _parse_alert(site, msg)]


def _parse_alert(site: str, msg) -> list[dict]:
    body = msg.get_body(("plain",)) if site in ("linkedin", "meteojob") else msg.get_body(("html",))
    if body is None:
        return []
    content = body.get_content()
    if site == "linkedin":
        return parse_linkedin(content)
    if site == "meteojob":
        return parse_meteojob(content)
    if site == "apec":
        return parse_apec(content)
    if site == "jobs2web":
        name = email.utils.parseaddr(str(msg.get("From") or ""))[0]
        host = re.search(r"https://careers\.([\w-]+)\.", content)
        company = (host.group(1).capitalize() if host else "") or name or "Entreprise"
        return parse_jobs2web(content, company)
    return []


def description_of(site: str, o: dict, received: str) -> str:
    facts = ", ".join(x for x in (o["title"], o["company"], o.get("location"), o.get("contract"), o.get("salary_text")) if x)
    return (f"Offre reçue par alerte e-mail {SITE_LABELS.get(site, site)} le {received[:10]} : {facts}. "
            "Le texte complet est sur le site de l'annonce (non lu par le programme : conditions d'utilisation du site) ; "
            "colle-le sur la page de l'offre pour qu'elle soit jugée sur tout son texte.")


# =========================================================================== source
def fetch_mail_alerts(ctx: RunContext, http: Http, terms: dict) -> tuple[list[dict], int]:
    """MAIL_ALERTS: the offers of the job alerts received in the last lookback_days days, from the listed senders."""
    spec = ctx.config["sources"]["mail_alerts"]
    mcfg = (ctx.instance.get("external_refs") or {}).get("mailbox") or {}
    password = os.environ.get(mcfg.get("password_env", "IMAP_PASSWORD"), "").replace(" ", "")
    if not mcfg.get("host") or not mcfg.get("user") or not password:
        raise SourceError("misconfiguration", "boîte mail non configurée (IMAP_PASSWORD absent) : alertes non lues")
    since = (datetime.now(timezone.utc) - timedelta(days=int(spec.get("lookback_days", 7)))).strftime("%d-%b-%Y")
    try:
        box = ReadOnlyMailbox(connect(mcfg))
    except OSError as exc:                       # network down, DNS, timeout: the other sources go on
        raise SourceError("source_unavailable", f"boîte mail injoignable ({type(exc).__name__})") from exc
    out, searches = [], 0
    try:
        try:
            box.login(mcfg["user"], password)
        except imaplib.IMAP4.error as exc:
            raise SourceError("access_denied", "connexion IMAP refusée") from exc
        box.examine(spec.get("mailbox", "INBOX"))
        for sender, site in spec["senders"].items():
            typ, data = box.search_from_since(sender, since)
            searches += 1
            for uid in (data[0] or b"").split()[-int(spec.get("max_mails_per_sender", 40)):]:
                typ, parts = box.fetch_whole_peek(uid)
                raw = b"".join(p[1] for p in parts if isinstance(p, tuple))
                msg = email.message_from_bytes(raw, policy=policy.default)
                try:
                    received = email.utils.parsedate_to_datetime(str(msg.get("Date"))).astimezone(timezone.utc)
                except (TypeError, ValueError):
                    received = datetime.now(timezone.utc)
                when = received.isoformat(timespec="seconds")
                for o in parse_alert(site, msg):
                    if not _title_wanted(o["title"], terms):
                        continue
                    rec = make_offer(ctx.words, source_id="mail_alerts", external_id=f"{site}:{o['external_id']}",
                                     title=o["title"], company=o["company"], url=o["url"],
                                     description=description_of(site, o, when), location=o.get("location"),
                                     contract=o.get("contract"), salary_text=o.get("salary_text"), published_at=when)
                    if rec:
                        rec["description_complete"] = False
                    out.append(rec)
    except (OSError, imaplib.IMAP4.abort) as exc:   # connection cut while reading: the run goes on without them
        raise SourceError("source_unavailable", f"lecture des alertes interrompue ({type(exc).__name__})") from exc
    finally:
        box.logout()
    return out, searches
