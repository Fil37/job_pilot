"""CHAIN_SOURCES (request of the user 2026-12-18): offers received by mail alert no longer wait for the morning run.
The hourly 'alerts' chain collects only the mail alerts, then filters and scores them; every other chain is unchanged."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.agent.agent002_offer_collector import Agent  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
SETTINGS = json.loads((ROOT / "app" / "schemas" / "settings.json").read_text(encoding="utf-8"))["defaults"]
ROUTES = json.loads((ROOT / "app" / "schemas" / "routes.json").read_text(encoding="utf-8"))


def _ctx(chain):
    return SimpleNamespace(chain=chain, config={"chain_sources": SETTINGS["chain_sources"],
                                                "sources": SETTINGS["sources"]})


def test_the_alerts_chain_collects_only_the_mail_alerts():
    planned = [s["source_id"] for s in Agent.plan(Agent.__new__(Agent), _ctx("alerts"))]
    assert planned == ["mail_alerts"]


def test_the_daily_chain_still_collects_every_source():
    planned = [s["source_id"] for s in Agent.plan(Agent.__new__(Agent), _ctx("daily"))]
    assert planned == list(SETTINGS["sources"]) and "mail_alerts" in planned and len(planned) > 1


def test_the_alerts_chain_filters_and_scores_and_runs_every_hour_online():
    assert ROUTES["chains"]["alerts"] == ["agent001", "agent002", "agent003", "agent004"]
    wf = (ROOT / ".github" / "workflows" / "job_pilot.yml").read_text(encoding="utf-8")
    assert "--chain alerts --sync" in wf and "alerts" in wf.split("options:")[1].splitlines()[0]
