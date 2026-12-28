"""Shared test helpers of job_pilot (no network, no model, temporary databases only).

Guard (socle busy_runs, auto_clip TESTS_NOT_DURING_A_RUN): the suite refuses to start while a real run of
app/instance/job_pilot.db is in progress.
Every test file also runs without pytest:  .venv/bin/python app/tests/test_<subject>.py  (PASS / FAIL per case).
"""
from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# TESTS_NEVER_ONLINE (real case 2026-11-25: with JOB_PILOT_DATABASE_URL in .env, a test tried to restore the REAL online
# snapshot): the online variables are blanked BEFORE job_pilot reads .env (python-dotenv never overrides an existing
# variable, even empty), and every subprocess of the tests inherits the blanks.
for _k in ("JOB_PILOT_DATABASE_URL", "JOB_PILOT_SNAPSHOT_KEY", "JOB_PILOT_SNAPSHOT_DIR", "JOB_PILOT_APP_PASSWORD"):
    os.environ[_k] = ""
# TEMP_INSTANCE_KEPT (real case 2026-12-28: a test started a page on a temporary instance, imported this file, and the
# blanked folder sent it back to the REAL app/instance, where it wrote a fake project): a temporary instance folder given
# by a test is kept; any other value is blanked.
_given = os.environ.get("JOB_PILOT_INSTANCE_DIR") or ""
if not (_given and Path(_given).resolve().is_relative_to(Path(tempfile.gettempdir()).resolve())):
    os.environ["JOB_PILOT_INSTANCE_DIR"] = ""

# TESTS_NO_REAL_KEYS (real case 2026-12-01: a daily-chain test without a fake model made agent007 call the REAL
# DeepSeek API with the key of .env): the secret keys are blanked too; a test that needs one sets a fake value.
for _k in ("DEEPSEEK_API_KEY", "IMAP_PASSWORD", "FT_CLIENT_ID", "FT_CLIENT_SECRET", "PORTFOLIO_TOKEN", "GITHUB_TOKEN"):
    os.environ[_k] = ""

# TESTS_NO_NETWORK (same case): any connection outside this machine fails at once, whatever the code path (model,
# mailbox, web): a test reaches the outside world only through the fakes it installs.
import socket  # noqa: E402

_real_connect = socket.socket.connect


def _local_only(self, address):
    host = address[0] if isinstance(address, tuple) else address
    if isinstance(host, str) and host not in ("127.0.0.1", "::1", "localhost") and not host.startswith("/"):
        raise OSError(f"TESTS_NO_NETWORK: connection to {host} refused in tests")
    return _real_connect(self, address)


socket.socket.connect = _local_only
_real_getaddrinfo = socket.getaddrinfo


def _no_dns(host, *a, **k):
    if host not in (None, "127.0.0.1", "::1", "localhost"):
        raise OSError(f"TESTS_NO_NETWORK: name lookup of {host} refused in tests")
    return _real_getaddrinfo(host, *a, **k)


socket.getaddrinfo = _no_dns

from app.agent import DB_PATH, load_schemas  # noqa: E402
from app.agent import supervision as sv  # noqa: E402

_busy = sv.busy_runs(DB_PATH)
if _busy:
    raise SystemExit(f"refusing to run the tests: real run(s) in progress {_busy}")

# REAL_INSTANCE_UNTOUCHED (real case 2026-11-23: a test wrote a draft profile into the real instance folder): the
# files of YOUR instance must be exactly the same after the tests (the base and the runs are excluded: the scheduler
# of a running interface may write them meanwhile).
_REAL = DB_PATH.parent
_WATCH = ("job_pilot.json", "profile.yaml", "profile.draft.yaml", "profile.en.yaml", "profile.en.draft.yaml", "profile.pair.json", "config_archive", "profile_archive")


def _real_state() -> dict:
    return {n: (_REAL / n).stat().st_mtime_ns if (_REAL / n).exists() else None for n in _WATCH}


_REAL_BEFORE = _real_state()


def pytest_sessionfinish(session, exitstatus):
    after = _real_state()
    changed = [n for n in _WATCH if after[n] != _REAL_BEFORE[n]]
    if changed:
        session.exitstatus = 1
        print(f"\nREAL_INSTANCE_UNTOUCHED failed: the tests changed {changed} in {_REAL}")

EXAMPLE_PROFILE = ROOT / "app/assets/profile.example.yaml"
_EXAMPLE_JSON = ROOT / "app/assets/job_pilot.example.json"
# The harness profile (app/harness.yaml) copies only .py files and the five schemas: the example instance is read
# when present, so test_experience.py runs in its container without app/assets/.
EXAMPLE_INSTANCE = json.loads(_EXAMPLE_JSON.read_text(encoding="utf-8")) if _EXAMPLE_JSON.is_file() else None


def make_instance(tmp: Path, **criteria) -> dict:
    inst = copy.deepcopy(EXAMPLE_INSTANCE)
    prof = tmp / "profile.yaml"
    if not prof.exists():
        prof.write_text(EXAMPLE_PROFILE.read_text(encoding="utf-8"), encoding="utf-8")
    inst["profile_path"] = str(prof)
    inst["criteria"].update(criteria)
    # The tests of the API flow keep the France Travail API on and the public-pages source off (their fake web does
    # not serve robots.txt). Expectation updated on 2026-11-21: the settings now ship the API off (closed to new
    # applications) and france_travail_web on; test_france_travail_pages_source_* covers that source. Arbeitnow (2026-11-23)
    # is off here too; test_arbeitnow_* covers it.
    # mail_alerts (2026-12-01) off too: a test never opens a mailbox (test_mail_alerts_* covers it with a fake one).
    # linkedin and offer_enrichment (2026-12-17) off too: both drive the external `agent-reach` binary, so left on they
    # hit the real network and go 'failed' (e.g. LinkedIn rate limit) → a flaky chain. test_linkedin_* and
    # test_enrichment.py cover them with fakes.
    inst["overrides"] = {"sources": {"france_travail": {"enabled": True}, "france_travail_web": {"enabled": False},
                                     "arbeitnow": {"enabled": False}, "mail_alerts": {"enabled": False},
                                     "linkedin": {"enabled": False}, "offer_enrichment": {"enabled": False}}}
    return inst


def ft_offer(i, title="Data Engineer (H/F)", company="ACME SAS", city="75 - Paris 11e", desc=None, contract="CDI",
             salary="Annuel de 42000,00 Euros à 48000,00 Euros", label="D"):
    return {"id": f"FT{i}", "intitule": title, "entreprise": {"nom": company}, "lieuTravail": {"libelle": city},
            "typeContrat": contract, "salaire": {"libelle": salary}, "experienceExige": label,
            "description": desc or "Vous construirez des pipelines Python, SQL et Airflow. Une première expérience de 1 an est appréciée.",
            "dateCreation": "2026-11-20T08:00:00Z", "origineOffre": {"urlOrigine": f"https://example.org/ft/{i}"}}


def gh_job(i, title="Data Engineer", location="Paris, France", content=None):
    return {"id": i, "title": title, "absolute_url": f"https://boards.example.org/acme/{i}",
            "location": {"name": location}, "updated_at": "2026-11-20T08:00:00Z",
            "content": content or "&lt;p&gt;Build pipelines in Python and SQL. 2+ years of experience.&lt;/p&gt;"}


class FakeWeb:
    """Injectable transport of agent002: canned answers per URL, every call recorded."""

    def __init__(self, ft=None, gh=None, fail=()):
        self.ft, self.gh, self.fail, self.calls = ft or [], gh or {}, set(fail), []

    def __call__(self, method, url, headers, data, timeout):
        self.calls.append((method, url))
        if any(f in url for f in self.fail):
            return 503, "unavailable"
        if "access_token" in url:
            return 200, json.dumps({"access_token": "tok", "expires_in": 1499})
        if "offresdemploi" in url:
            return (206 if self.ft else 204), json.dumps({"resultats": self.ft}) if self.ft else ""
        if "greenhouse" in url:
            token = url.split("/boards/")[1].split("/")[0]
            return 200, json.dumps({"jobs": self.gh.get(token, [])})
        if "lever.co" in url:
            return 200, "[]"
        if "recherche-entreprises" in url:          # agent005: company registry (nothing found)
            return 200, json.dumps({"results": []})
        if "wikipedia.org" in url:
            return 200, json.dumps({"query": {"search": []}})
        return 404, "not found"


def make_orch(tmp: Path | None = None, transport=None, instance=None, **criteria):
    from app.agent.agent000_job_pilot import Orchestrator
    tmp = Path(tmp or tempfile.mkdtemp())
    inst = instance or make_instance(tmp, **criteria)
    # HERMETIC_SOURCES (2026-12-17): linkedin and offer_enrichment drive the external agent-reach binary (real
    # network); a test that replaces overrides.sources without naming them must still not reach it, else its offer
    # counts swing with live LinkedIn results (and pass only while the API is rate-limited). Off unless set on purpose.
    src = inst.setdefault("overrides", {}).setdefault("sources", {})
    for name in ("linkedin", "offer_enrichment"):
        src.setdefault(name, {"enabled": False})
    orch = Orchestrator(db_path=tmp / "t.db", instance=inst, runs_dir=tmp / "runs", transport=transport, backup=False)
    # REAL_INSTANCE_UNTOUCHED (real case 2026-12-08: the test of approve_fit_labels wrote its thresholds into the real
    # app/instance/job_pilot.json, restored from the backup): an approval handler writes the test's own file
    orch.instance_path = tmp / "job_pilot.json"
    orch.startup()
    return orch


class env_vars:
    """Context manager setting environment variables (works with and without pytest)."""

    def __init__(self, **values):
        self.values, self.saved = values, {}

    def __enter__(self):
        for k, v in self.values.items():
            self.saved[k] = os.environ.get(k)
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        return self

    def __exit__(self, *exc):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def run_main(namespace: dict) -> None:
    """PASS / FAIL per case when a test file is run directly."""
    failed = 0
    for name, fn in sorted((k, v) for k, v in namespace.items() if k.startswith("test_") and callable(v)):
        try:
            fn()
            print(f"PASS  {name}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL  {name}: {type(exc).__name__}: {exc}")
    sys.exit(1 if failed else 0)


SCHEMAS = load_schemas()
