"""OFFER_EXPIRY (request of the user 2026-12-08: « j'ai un souci avec les offres expirées »; real state: 1 402 offers
still 'new', 327 not seen in a search for 7 days, none ever marked expired)."""
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from conftest import make_instance, make_orch, run_main  # noqa: E402

from app.agent import upsert  # noqa: E402
from app.agent.supervision import ClosingConnection  # noqa: E402

FT_ROBOTS = "User-agent: *\nDisallow: /*motsCles=*\nAllow: /\n"


def ago(days: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")


def offer(c, rows, oid, source, *, seen, first=None, status="new", expires=None, ext=None):
    upsert(c, rows, "offers", {
        "offer_id": oid, "dedup_key": oid, "title": f"Ingénieur {oid}", "company": "ACME", "location": "91 - Orsay",
        "description": "Conception de cartes électroniques, VHDL et C embarqué. " * 4, "url": f"https://x/{oid}",
        "source_id": source, "external_id": ext or oid, "status": status, "first_seen_run": "r0",
        "first_seen_at": first or seen, "last_seen_at": seen, "expires_at": expires, "description_complete": 1})
    upsert(c, rows, "offer_aliases", {"source_id": source, "external_id": ext or oid, "offer_id": oid,
                                      "url": f"https://x/{oid}", "seen_at": seen})


def test_offers_no_longer_online_leave_the_lists():
    """France Travail offers not seen for 8 days are checked on their page: « not found » → withdrawn, found → seen
    today; an offer of another source not seen for 30 days, or a mail-alert offer of 40 days → probably expired; a
    passed closing date → expired; your application and a recent offer are untouched; a probably expired offer seen
    again in a search comes back."""
    calls = []

    def web(method, url, headers, data, timeout):
        calls.append(url)
        if url.endswith("/robots.txt"):
            return 200, FT_ROBOTS
        if "/api-descriptifoffre/offre/FTGONE1" in url:
            return 404, ""
        if "/api-descriptifoffre/offre/FTLIVE1" in url:
            return 200, '{"descriptif": "Toujours en ligne."}'
        if url.endswith(".xml"):
            return 200, "<urlset></urlset>"
        return 404, ""
    tmp = Path(tempfile.mkdtemp())
    inst = make_instance(tmp)
    inst["overrides"] = {"sources": {"manual": {"enabled": False}, "greenhouse": {"enabled": False},
                                     "lever": {"enabled": False}, "france_travail": {"enabled": False},
                                     "france_travail_web": {"enabled": True}}}
    orch = make_orch(tmp, transport=web, instance=inst)
    rows = orch.schemas["rows"]
    with sqlite3.connect(orch.db_path, factory=ClosingConnection) as c:
        offer(c, rows, "ft_gone", "france_travail_web", seen=ago(8), ext="FTGONE1")
        offer(c, rows, "ft_live", "france_travail_web", seen=ago(8), ext="FTLIVE1")
        offer(c, rows, "ft_recent", "france_travail_web", seen=ago(1), ext="FTRECENT")
        offer(c, rows, "arb_old", "arbeitnow", seen=ago(30))
        offer(c, rows, "arb_recent", "arbeitnow", seen=ago(3))
        offer(c, rows, "mail_old", "mail_alerts", seen=ago(1), first=ago(40))
        offer(c, rows, "closed", "arbeitnow", seen=ago(1), expires=ago(2))
        offer(c, rows, "applied_old", "arbeitnow", seen=ago(60), status="applied")
    r = orch.run(None, only=["agent001", "agent002"])
    # (the search pages are empty here: the source itself reports no offer; the expiry work still runs)
    assert r["results"]["agent002"]["withdrawn"] == 1 and r["results"]["agent002"]["stale"] == 2, r["results"]["agent002"]
    with sqlite3.connect(orch.db_path, factory=ClosingConnection) as c:
        st = dict(c.execute("SELECT offer_id, status FROM offers"))
        live_seen = c.execute("SELECT last_seen_at FROM offers WHERE offer_id='ft_live'").fetchone()[0]
    assert st == {"ft_gone": "expired", "ft_live": "new", "ft_recent": "new", "arb_old": "stale",
                  "arb_recent": "new", "mail_old": "stale", "closed": "expired", "applied_old": "applied"}, st
    assert live_seen > ago(0.1)
    assert not any("FTRECENT" in u for u in calls)                 # seen yesterday: not checked
    # seen again in a search → back in the lists
    from app.agent import agent002_offer_collector as a2
    with sqlite3.connect(orch.db_path, factory=ClosingConnection) as c:
        assert a2.Agent()._store(None, c, {"source_id": "arbeitnow", "external_id": "arb_old"}, ago(0)) == "already_seen"
        assert c.execute("SELECT status FROM offers WHERE offer_id='arb_old'").fetchone()[0] == "new"


def test_you_can_mark_an_offer_expired():
    orch = make_orch()
    with sqlite3.connect(orch.db_path, factory=ClosingConnection) as c:
        offer(c, orch.schemas["rows"], "o1", "arbeitnow", seen=ago(1))
    orch.act("agent002", "set_offer_status", offer_id="o1", status="expired")
    with sqlite3.connect(orch.db_path, factory=ClosingConnection) as c:
        assert c.execute("SELECT status FROM offers WHERE offer_id='o1'").fetchone()[0] == "expired"
        assert c.execute("SELECT count(*) FROM sup_events WHERE event_type='user_offer_expired'").fetchone()[0] == 1 \
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='sup_events'").fetchone() else True


if __name__ == "__main__":
    run_main(globals())
