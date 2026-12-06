"""common_board — what the home page of job_pilot shows, computed once for both interfaces (Flask and Streamlit).

Web overhaul (user request 2026-12-06: « un chiffre n'a de valeur que s'il est comparé et suivi d'une action »):
- headline(): the few figures of the day, each with what it is compared with and the next action;
- board(): the applications as columns by status (ready, sent, answer, interview or test, offer, closed), each card
  with its age and a « à relancer » flag after the follow-up delay of the configuration.
READ ONLY: no table is written here (the web never writes, test_modularity); every figure is counted by the program.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

COLUMNS = [  # (column key, application statuses) in the order of the hiring process
    ("ready", ("ready",)),
    ("sent", ("sent", "no_answer")),
    ("answer", ("acknowledged", "info_request")),
    ("interview", ("technical_test", "interview")),
    ("offer", ("offer",)),
    ("closed", ("rejected", "withdrawn")),
]
ANSWERED = {"acknowledged", "info_request", "technical_test", "interview", "offer", "rejected"}
WAITING = {"sent", "acknowledged", "no_answer"}


def _now(now: str | None) -> datetime:
    return datetime.fromisoformat(now.replace("Z", "+00:00")) if now else datetime.now(timezone.utc)


def _days(since: str | None, now: datetime) -> int | None:
    if not since:
        return None
    try:
        t = datetime.fromisoformat(since.replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return max(0, (now - t).days)


def board(conn: sqlite3.Connection, followup_after_days: int = 7, now: str | None = None) -> dict:
    """{columns: [{key, cards}], follow_up: [card], counts: {key: n}}; a card = application + offer + age."""
    t = _now(now)
    rows = conn.execute(
        "SELECT a.application_id, a.offer_id, a.status, a.created_at, a.sent_at, a.cv_version, o.title, o.company, "
        "o.location, (SELECT category FROM email_events e WHERE e.application_id=a.application_id "
        "ORDER BY received_at DESC LIMIT 1) AS last_mail, (SELECT MAX(received_at) FROM email_events e "
        "WHERE e.application_id=a.application_id) AS last_mail_at FROM applications a JOIN offers o USING(offer_id) "
        "ORDER BY COALESCE(a.sent_at, a.created_at) DESC").fetchall()
    cards = []
    for r in rows:
        card = dict(zip(("application_id", "offer_id", "status", "created_at", "sent_at", "cv_version", "title",
                         "company", "location", "last_mail", "last_mail_at"), r))
        card["age_days"] = _days(card["sent_at"] or card["created_at"], t)
        quiet = _days(card["last_mail_at"] or card["sent_at"], t)
        card["follow_up"] = bool(card["status"] in WAITING and card["sent_at"] and quiet is not None
                                 and quiet >= followup_after_days)
        cards.append(card)
    columns = [{"key": key, "cards": [c for c in cards if c["status"] in statuses]} for key, statuses in COLUMNS]
    return {"columns": columns, "follow_up": [c for c in cards if c["follow_up"]],
            "counts": {col["key"]: len(col["cards"]) for col in columns}, "total": len(cards)}


def headline(conn: sqlite3.Connection, digest: dict, followup_after_days: int = 7, now: str | None = None,
             top_n: int = 15) -> list[dict]:
    """The figures of the day, each compared and with its next action (keys read by both interfaces)."""
    t = _now(now)
    day, two = (t - timedelta(days=1)).isoformat(), (t - timedelta(days=2)).isoformat()
    n = lambda sql, *a: conn.execute(sql, a).fetchone()[0]  # noqa: E731
    new_24h = n("SELECT COUNT(*) FROM offers WHERE first_seen_at >= ?", day)
    new_before = n("SELECT COUNT(*) FROM offers WHERE first_seen_at >= ? AND first_seen_at < ?", two, day)
    b = board(conn, followup_after_days, now)
    ready = b["columns"][0]["cards"]
    oldest_ready = max((c["age_days"] or 0 for c in ready), default=None)
    sent = n("SELECT COUNT(*) FROM applications WHERE sent_at IS NOT NULL")
    answered = n("SELECT COUNT(*) FROM applications WHERE sent_at IS NOT NULL AND status IN (%s)"
                 % ",".join("?" * len(ANSWERED)), *sorted(ANSWERED))
    interviews = n("SELECT COUNT(*) FROM applications WHERE status IN ('technical_test','interview','offer')")
    last = conn.execute("SELECT metrics, created_at FROM metrics_snapshots ORDER BY created_at DESC LIMIT 1").fetchone()
    weekly = json.loads(last[0]) if last else {}
    alerts = n("SELECT COUNT(*) FROM alerts WHERE seen_at IS NULL")
    urgent = n("SELECT COUNT(*) FROM alerts WHERE seen_at IS NULL AND kind='immediate'")
    top = digest.get("top") or []
    review = digest.get("review") or []
    return [
        {"key": "new_offers", "state": "good" if new_24h else "warn", "value": new_24h, "before": new_before,
         "target": None},
        {"key": "best", "state": "good" if top else "warn", "value": len(top), "cap": top_n,
         "best_score": round(top[0]["score"]) if top else None, "review": len(review),
         "target": {"offer_id": top[0]["offer_id"], "title": top[0]["title"]} if top else None},
        {"key": "ready", "state": "warn" if ready else "good", "value": len(ready), "oldest_days": oldest_ready,
         "target": {"offer_id": ready[-1]["offer_id"], "title": ready[-1]["title"]} if ready else None},
        {"key": "follow_up", "state": "warn" if b["follow_up"] else "good", "value": len(b["follow_up"]),
         "after_days": followup_after_days, "waiting": sum(1 for c in b["columns"][1]["cards"]) +
         sum(1 for c in b["columns"][2]["cards"]),
         "target": {"offer_id": b["follow_up"][0]["offer_id"], "title": b["follow_up"][0]["title"]}
         if b["follow_up"] else None},
        {"key": "answers", "state": "good" if not sent or answered else "warn", "value": answered, "sent": sent,
         "rate": round(100 * answered / sent) if sent else None, "interviews": interviews,
         "weekly_rate": round(100 * weekly["answer_rate"]) if weekly.get("answer_rate") is not None else None,
         "weekly_at": (last[1][:10] if last else None)},
        {"key": "alerts", "state": "bad" if urgent else "warn" if alerts else "good", "value": alerts,
         "urgent": urgent, "target": None},
    ]
