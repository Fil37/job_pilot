"""Your data online without changing the code: SNAPSHOT_SYNC (deployment on Streamlit, 2026-11-23).

job_pilot keeps SQLite and files in its instance folder. Online (Streamlit Community Cloud, whose disk is wiped at
each restart, and GitHub Actions for the daily collection and the mails), that folder is saved as ONE encrypted
snapshot in a Postgres database (Neon, free) and restored before use:

  pull()   restores the latest snapshot if it is newer than the local copy
  push()   saves the local folder; refused (SnapshotConflict) if someone else saved in between (compare-and-swap)
  lease()  a short lock while a chain runs (GitHub Actions or a CV preparation): the interface is read-only meanwhile

The snapshot is encrypted (Fernet, key JOB_PILOT_SNAPSHOT_KEY known only by your secrets) BEFORE it leaves the
machine: Neon only stores unreadable bytes. Two stores: PostgresStore (JOB_PILOT_DATABASE_URL) and FolderStore (tests,
or your own server with a mounted disk).

TRANSFER_BUDGET (2026-12-23, after the free 5 GB a month were used up and the database closed): every snapshot download
is counted in the database BEFORE it starts, over the last 32 days (any billing month fits in that window, whatever its
start). Fixed thresholds of the allowance (JOB_PILOT_TRANSFER_LIMIT_GB, 5 by default):
  60 % « reduced »  one automatic collection a day     80 % « reserve »  no automatic chain, the rest is for the page
  96 % « closed »   nothing is downloaded any more, so the provider never has to close the database

GitHub Actions: python -m app.agent.agent000_job_pilot --chain daily --sync
Encrypted copy on your PC (harness, every night): python -m app.agent.common_cloud backup
Read such a copy into an empty folder: python -m app.agent.common_cloud open-copy FILE FOLDER
First upload of your local data: python -m app.agent.common_cloud push
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import re
import sqlite3
import sys
import tarfile
import tempfile
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

SNAPSHOT_ID = "main"
VERSION_FILE = ".snapshot_version"
COPY_FOLDER = "online_copy"
SKIP = {"backups", COPY_FOLDER, ".snapshot_version", "job_pilot.db-wal", "job_pilot.db-shm", "nightly.lock"}


class SnapshotConflict(RuntimeError):
    """Someone else (GitHub Actions, another tab) saved a newer snapshot: reload, then redo the action."""


# TRANSFER_BUDGET: share of the monthly allowance from which each level applies, worst first
LEVELS = (("closed", 0.96), ("reserve", 0.80), ("reduced", 0.60))
WINDOW_DAYS = 32
REPORT_DAYS = 7            # SNAPSHOT_DIET: age from which report.json and digest.md leave the snapshot


class LeaseBusy(RuntimeError):
    """A chain is running elsewhere (lease held): read-only until it ends."""


class StoreUnavailable(RuntimeError):
    """The online database refuses connections. `quota`: its monthly allowance is used up (nothing is deleted)."""

    def __init__(self, message: str, quota: bool = False):
        super().__init__(message)
        self.quota = quota


class TransferBudgetSpent(StoreUnavailable):
    """TRANSFER_BUDGET: this download would pass the closing threshold; refused by job_pilot, the database stays open."""


def transfer_level(used: int, limit: int | None) -> str:
    if limit:
        for name, share in LEVELS:
            if used >= share * limit:
                return name
    return "normal"


def _check_budget(used: int, size: int, limit: int | None) -> None:
    if limit and used + size > LEVELS[0][1] * limit:
        raise TransferBudgetSpent(f"transfer budget: {used / 1e9:.2f} GB used of {limit / 1e9:g}, download refused")


def _now() -> datetime:
    return datetime.now(timezone.utc)


# =========================================================================== encryption and archive
def fernet(key: str | None = None):
    from cryptography.fernet import Fernet
    key = key or os.environ.get("JOB_PILOT_SNAPSHOT_KEY")
    if not key:
        raise RuntimeError("JOB_PILOT_SNAPSHOT_KEY missing: your data is never stored online unencrypted")
    return Fernet(key.encode() if isinstance(key, str) else key)


def new_key() -> str:
    from cryptography.fernet import Fernet
    return Fernet.generate_key().decode()


def seal(data: bytes, key: str | None = None) -> bytes:
    """Encrypted bytes. RAW_TOKEN: Fernet writes its token in base64, a third heavier; it is stored decoded."""
    return base64.urlsafe_b64decode(fernet(key).encrypt(data))


def unseal(blob: bytes, key: str | None = None) -> bytes:
    """Reads both forms: raw (first byte 0x80) and the base64 token saved before 2026-12-23."""
    return fernet(key).decrypt(base64.urlsafe_b64encode(blob) if blob[:1] == b"\x80" else blob)


def _diet(today: datetime):
    """SNAPSHOT_DIET: the reports of old runs are read by no page (their summary is in the database): they leave the
    snapshot. CVs, letters, project sheets and every other file stay, and nothing is deleted on this machine."""
    oldest = (today - timedelta(days=REPORT_DAYS)).strftime("%Y%m%dT")

    def keep(member: tarfile.TarInfo):
        parts = Path(member.name).parts
        old = (len(parts) == 3 and parts[0] == "runs" and parts[2] in ("report.json", "digest.md")
               and re.match(r"\d{8}T", parts[1]) and parts[1] < oldest)
        return None if old else member
    return keep


def pack(folder: Path) -> bytes:
    """tar.gz of the instance folder; the SQLite base is copied with the backup API (consistent even if open)."""
    keep = _diet(_now())
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar, tempfile.TemporaryDirectory() as tmp:
        for p in sorted(folder.iterdir()):
            if p.name in SKIP:
                continue
            if p.suffix == ".db":
                copy = Path(tmp) / p.name
                with closing(sqlite3.connect(p)) as src, closing(sqlite3.connect(copy)) as dst:   # Windows cannot delete an open file
                    src.backup(dst)
                tar.add(copy, arcname=p.name)
            else:
                tar.add(p, arcname=p.name, filter=keep)
    return buf.getvalue()


def unpack(data: bytes, folder: Path) -> None:
    """Restore into the instance folder; members are checked (no absolute path, no '..', no link)."""
    folder.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        members = []
        for m in tar.getmembers():
            if m.name.startswith("/") or ".." in Path(m.name).parts or m.issym() or m.islnk():
                raise RuntimeError(f"unsafe member in the snapshot: {m.name}")
            members.append(m)
        for name in ("job_pilot.db-wal", "job_pilot.db-shm"):
            (folder / name).unlink(missing_ok=True)
        tar.extractall(folder, members=members, filter="data")


def local_version(folder: Path) -> int:
    f = folder / VERSION_FILE
    return int(f.read_text(encoding="utf-8")) if f.is_file() else 0


def _set_local_version(folder: Path, v: int) -> None:
    (folder / VERSION_FILE).write_text(str(v), encoding="utf-8")


# =========================================================================== stores
class PostgresStore:
    """One row per snapshot in Postgres (Neon). CAS on 'version', lease with an expiry time. job_pilot_usage holds one
    row a day: bytes downloaded (TRANSFER_BUDGET) and an upper estimate of the seconds the database was awake."""

    def __init__(self, url: str | None = None):
        import psycopg
        self.psycopg = psycopg
        self.limit = int(float(os.environ.get("JOB_PILOT_TRANSFER_LIMIT_GB") or 5) * 1e9)
        self._marked = None
        self.url = url or os.environ["JOB_PILOT_DATABASE_URL"]
        with self._conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS job_pilot_snapshot (id TEXT PRIMARY KEY, version BIGINT NOT NULL, "
                      "data BYTEA NOT NULL, updated_at TIMESTAMPTZ NOT NULL, lease_owner TEXT, lease_until TIMESTAMPTZ)")
            c.execute("CREATE TABLE IF NOT EXISTS job_pilot_usage (day DATE PRIMARY KEY, bytes BIGINT NOT NULL DEFAULT 0, "
                      "downloads INT NOT NULL DEFAULT 0, awake_s DOUBLE PRECISION NOT NULL DEFAULT 0, "
                      "last_seen TIMESTAMPTZ)")
        self._marked = 0.0

    def _conn(self):
        try:
            c = self.psycopg.connect(self.url, autocommit=True)
        except self.psycopg.OperationalError as exc:
            quota = "exceeded the quota" in str(exc)
            raise StoreUnavailable("online database: monthly quota used up" if quota
                                   else f"online database unreachable: {str(exc)[:300]}", quota) from exc
        if self._marked is not None and time.time() - self._marked > 60:
            # AWAKE_TIME: the database sleeps 5 minutes after the last query: each visit adds the time since the
            # previous one, 5 minutes at most
            self._marked = time.time()
            c.execute("INSERT INTO job_pilot_usage (day, awake_s, last_seen) SELECT current_date, LEAST(300, COALESCE("
                      "EXTRACT(EPOCH FROM now() - (SELECT max(last_seen) FROM job_pilot_usage)), 300)), now() "
                      "ON CONFLICT (day) DO UPDATE SET awake_s=job_pilot_usage.awake_s + EXCLUDED.awake_s, last_seen=now()")
        return c

    def _used(self, c) -> tuple:
        return c.execute("SELECT COALESCE(sum(bytes), 0)::bigint, COALESCE(sum(downloads), 0)::bigint, "
                         "COALESCE(sum(awake_s), 0)::float FROM job_pilot_usage WHERE day > current_date - %s::int",
                         (WINDOW_DAYS,)).fetchone()

    def usage(self, sid=SNAPSHOT_ID) -> dict:
        with self._conn() as c:
            used, downloads, awake = self._used(c)
            row = c.execute("SELECT length(data) FROM job_pilot_snapshot WHERE id=%s", (sid,)).fetchone()
        return {"used": used, "downloads": downloads, "awake_s": awake, "size": row[0] if row else 0, "limit": self.limit}

    def get(self, sid=SNAPSHOT_ID):
        with self._conn() as c:
            with c.transaction():                       # counted and committed before a single byte is sent
                c.execute("SELECT pg_advisory_xact_lock(20261223)")
                size = (c.execute("SELECT length(data) FROM job_pilot_snapshot WHERE id=%s", (sid,)).fetchone() or (0,))[0]
                _check_budget(self._used(c)[0], size, self.limit)
                c.execute("INSERT INTO job_pilot_usage (day, bytes, downloads) VALUES (current_date, %s, 1) ON CONFLICT "
                          "(day) DO UPDATE SET bytes=job_pilot_usage.bytes + EXCLUDED.bytes, "
                          "downloads=job_pilot_usage.downloads + 1", (size,))
            # binary: the text format sends every byte as two characters, twice the billed transfer
            row = c.execute("SELECT version, data FROM job_pilot_snapshot WHERE id=%s", (sid,), binary=True).fetchone()
        return (row[0], bytes(row[1])) if row else (0, None)

    def version(self, sid=SNAPSHOT_ID) -> int:
        with self._conn() as c:
            row = c.execute("SELECT version FROM job_pilot_snapshot WHERE id=%s", (sid,)).fetchone()
        return row[0] if row else 0

    def cas(self, base: int, data: bytes, sid=SNAPSHOT_ID) -> int:
        with self._conn() as c:
            if base == 0:
                # first save; the row may already exist with version 0 if a lease was taken before any save
                cur = c.execute("INSERT INTO job_pilot_snapshot (id, version, data, updated_at) VALUES (%s, 1, %s, now()) "
                                "ON CONFLICT (id) DO UPDATE SET data=EXCLUDED.data, version=1, updated_at=now() "
                                "WHERE job_pilot_snapshot.version=0", (sid, data))
            else:
                cur = c.execute("UPDATE job_pilot_snapshot SET data=%s, version=version+1, updated_at=now() "
                                "WHERE id=%s AND version=%s", (data, sid, base))
            if cur.rowcount != 1:
                raise SnapshotConflict("a newer snapshot was saved in between")
        return base + 1

    def lease(self, owner: str, seconds: int, sid=SNAPSHOT_ID) -> bool:
        with self._conn() as c:
            c.execute("INSERT INTO job_pilot_snapshot (id, version, data, updated_at) VALUES (%s, 0, ''::bytea, now()) "
                      "ON CONFLICT (id) DO NOTHING", (sid,))
            cur = c.execute("UPDATE job_pilot_snapshot SET lease_owner=%s, lease_until=now() + %s * interval '1 second' "
                            "WHERE id=%s AND (lease_until IS NULL OR lease_until < now() OR lease_owner=%s)",
                            (owner, seconds, sid, owner))
            return cur.rowcount == 1

    def release(self, owner: str, sid=SNAPSHOT_ID) -> None:
        with self._conn() as c:
            c.execute("UPDATE job_pilot_snapshot SET lease_owner=NULL, lease_until=NULL WHERE id=%s AND lease_owner=%s",
                      (sid, owner))

    def lease_holder(self, sid=SNAPSHOT_ID) -> str | None:
        with self._conn() as c:
            row = c.execute("SELECT lease_owner FROM job_pilot_snapshot WHERE id=%s AND lease_until > now()",
                            (sid,)).fetchone()
        return row[0] if row else None


class FolderStore:
    """The same contract on a folder (tests, or your own server with a persistent disk). A lock file makes the
    compare-and-swap and the lease atomic between processes."""

    def __init__(self, folder: Path, limit: int | None = None):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.limit = limit                              # your own disk: no allowance unless one is given

    def _locked(self):
        f = open(self.folder / ".lock", "w", encoding="utf-8")      # closing it releases the lock, on every system
        try:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX)
        except ImportError:                                          # Windows: LK_LOCK gives up after 10 s, so it is asked again
            import msvcrt
            while True:
                try:
                    msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    continue
        return f

    def _meta(self, sid) -> dict:
        p = self.folder / f"{sid}.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {"version": 0, "lease_owner": None, "lease_until": None}

    def _save_meta(self, sid, meta) -> None:
        (self.folder / f"{sid}.json").write_text(json.dumps(meta), encoding="utf-8")

    def _days(self) -> dict:
        p = self.folder / "usage.json"
        days = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
        oldest = (_now() - timedelta(days=WINDOW_DAYS)).date().isoformat()
        return {d: v for d, v in days.items() if d > oldest}

    def usage(self, sid=SNAPSHOT_ID) -> dict:
        days, p = self._days(), self.folder / f"{sid}.bin"
        return {"used": sum(v[0] for v in days.values()), "downloads": sum(v[1] for v in days.values()), "awake_s": 0.0,
                "size": p.stat().st_size if p.is_file() else 0, "limit": self.limit}

    def get(self, sid=SNAPSHOT_ID):
        meta = self._meta(sid)
        p = self.folder / f"{sid}.bin"
        with self._locked():
            days, size = self._days(), p.stat().st_size if p.is_file() else 0
            _check_budget(sum(v[0] for v in days.values()), size, self.limit)
            seen = days.setdefault(_now().date().isoformat(), [0, 0])
            seen[0], seen[1] = seen[0] + size, seen[1] + 1
            (self.folder / "usage.json").write_text(json.dumps(days), encoding="utf-8")
        return (meta["version"], p.read_bytes()) if meta["version"] and p.is_file() else (0, None)

    def version(self, sid=SNAPSHOT_ID) -> int:
        return self._meta(sid)["version"]

    def cas(self, base: int, data: bytes, sid=SNAPSHOT_ID) -> int:
        with self._locked():
            meta = self._meta(sid)
            if meta["version"] != base:
                raise SnapshotConflict("a newer snapshot was saved in between")
            (self.folder / f"{sid}.bin").write_bytes(data)
            meta["version"] = base + 1
            self._save_meta(sid, meta)
        return base + 1

    def lease(self, owner: str, seconds: int, sid=SNAPSHOT_ID) -> bool:
        with self._locked():
            meta = self._meta(sid)
            until = meta.get("lease_until")
            free = not until or datetime.fromisoformat(until) < _now() or meta.get("lease_owner") == owner
            if free:
                meta.update(lease_owner=owner, lease_until=(_now() + timedelta(seconds=seconds)).isoformat())
                self._save_meta(sid, meta)
            return free

    def release(self, owner: str, sid=SNAPSHOT_ID) -> None:
        with self._locked():
            meta = self._meta(sid)
            if meta.get("lease_owner") == owner:
                meta.update(lease_owner=None, lease_until=None)
                self._save_meta(sid, meta)

    def lease_holder(self, sid=SNAPSHOT_ID) -> str | None:
        meta = self._meta(sid)
        until = meta.get("lease_until")
        return meta.get("lease_owner") if until and datetime.fromisoformat(until) > _now() else None


def store_from_env():
    """PostgresStore when JOB_PILOT_DATABASE_URL is set, FolderStore when JOB_PILOT_SNAPSHOT_DIR is set, else None
    (local use: nothing to synchronise)."""
    if os.environ.get("JOB_PILOT_DATABASE_URL"):
        return PostgresStore()
    if os.environ.get("JOB_PILOT_SNAPSHOT_DIR"):
        return FolderStore(Path(os.environ["JOB_PILOT_SNAPSHOT_DIR"]))
    return None


# =========================================================================== sync
def pull(store, folder: Path, key: str | None = None) -> bool:
    """Restore the latest snapshot if it is newer than the local copy. True when something was restored.

    PULL_ASKS_VERSION_FIRST (real case 2026-12-22: the free transfer of the month, 5 GB, was used up and the database
    closed): the whole snapshot was downloaded at every page load and every chain even when nothing had changed."""
    if store.version() <= local_version(folder):
        return False
    remote, data = store.get()
    if not data or remote <= local_version(folder):
        return False
    unpack(unseal(data, key), folder)
    _set_local_version(folder, remote)
    return True


_PUSHING = threading.Lock()


def push(store, folder: Path, key: str | None = None) -> int:
    """Save the local folder on top of the version it was restored from (SnapshotConflict otherwise)."""
    with _PUSHING:                                 # two threads of this server (a page, a background writing): one by one
        v = store.cas(local_version(folder), seal(pack(folder), key))
        _set_local_version(folder, v)
    return v


def push_with_file(store, folder: Path, path: Path) -> int:
    """KEEP_THE_WRITTEN_FILE (2026-12-28): a document written for several minutes is not thrown away because a newer
    snapshot was saved meanwhile: the newer data are restored, the file is put back on top, and saved again."""
    data = Path(path).read_bytes()
    for _ in range(3):
        try:
            return push(store, folder)
        except SnapshotConflict:
            pull(store, folder)
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_bytes(data)
    return push(store, folder)


def storage_summary(store) -> dict:
    """Numbers only, for harness (published with the run) and the Supervision page."""
    u = store.usage()
    return {"level": transfer_level(u["used"], u["limit"]), "used_gb": round(u["used"] / 1e9, 3),
            "limit_gb": round(u["limit"] / 1e9, 2) if u["limit"] else None, "downloads": u["downloads"],
            "snapshot_mb": round(u["size"] / 1e6, 1), "awake_hours": round(u["awake_s"] / 3600, 1), "days": WINDOW_DAYS}


def chain_refused(store, folder: Path, chain: str | None) -> str | None:
    """TRANSFER_BUDGET: why this automatic chain must not run now, or None. « reduced »: the daily and weekly chains
    only; another chain passes when the data are already here (it follows the daily one, no other download)."""
    u = store.usage()
    level = transfer_level(u["used"], u["limit"])
    if level in ("reserve", "closed"):
        return f"{level}: automatic chains stopped, what is left is kept for the page"
    if level == "reduced" and chain not in ("daily", "weekly") and not local_version(folder):
        return "reduced: one automatic collection a day"
    return None


def backup(store, folder: Path, key: str | None = None, keep: int = 3) -> str:
    """ONLINE_BACKUP: the snapshot, still encrypted, copied on this machine; checked by decrypting it; `keep` last ones.
    Nothing is downloaded when the version is already here, nor when the rest of the allowance is kept for the page."""
    folder = Path(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    version = store.version()
    if not version:
        return "nothing online yet"
    if (folder / f"snapshot_{version:08d}.enc").is_file():
        return f"already here: version {version}"
    u = store.usage()
    if transfer_level(u["used"], u["limit"]) in ("reserve", "closed"):
        return "skipped: the rest of the transfer allowance is kept for the page"
    version, data = store.get()
    tarfile.open(fileobj=io.BytesIO(unseal(data, key)), mode="r:gz").getmembers()       # readable, or it raises
    part = folder / "snapshot.part"
    with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
        f.write(data)
    part.replace(folder / f"snapshot_{version:08d}.enc")
    for old in sorted(folder.glob("snapshot_*.enc"))[:-keep]:
        old.unlink()
    return f"copied: version {version}, {len(data) / 1e6:.1f} MB"


def run_synced(run, *, owner: str, store, folder: Path, lease_s: int = 3600, chain: str | None = None) -> int:
    """GitHub Actions: lease, restore, run (a callable returning a run report), save, release. Exit code."""
    refused = chain_refused(store, folder, chain)
    if refused:
        print(f"SKIPPED {chain or 'run'}: transfer budget {refused}")
        return 0
    if not store.lease(owner, lease_s):
        print(f"busy: {store.lease_holder()} holds the lease; this run is skipped")
        return 0
    try:
        pull(store, folder)
        report = run()
        print(report["status"], report["run_id"])
        for attempt in range(3):
            try:
                print("saved version", push(store, folder))
                break
            except SnapshotConflict:            # never expected while we hold the lease; retry after a short wait
                time.sleep(2 + attempt)
        else:
            # RUN_NOT_SAVED (real case 2026-12-18: the page saved during the collection, the three retries failed and
            # the run still ended « success »): said loudly, and the GitHub run fails so it shows red.
            print(f"NOT SAVED: a newer snapshot was saved during run {report['run_id']}; its results are lost, "
                  "run the chain again", file=sys.stderr)
            return 1
        return 0 if report["status"] in ("succeeded", "partial") else 1
    finally:
        store.release(owner)


TECTONIC = {"version": "0.17.0",
            "url": "https://github.com/tectonic-typesetting/tectonic/releases/download/tectonic%400.17.0/"
                   "tectonic-0.17.0-x86_64-unknown-linux-musl.tar.gz",
            "sha256": "8533d07f9ccbd7a65824b9e0459041bca34af1eb33daba48f59215593753a3b7"}


def ensure_tectonic(dest: Path | None = None) -> Path:
    """Online (Streamlit): Tectonic is downloaded once from its GitHub release and used only if its SHA-256 is the
    expected one (TECTONIC_CHECKSUM). Returns the binary path."""
    import hashlib
    import shutil
    import stat
    import urllib.request
    dest = dest or Path.home() / ".local" / "bin" / "tectonic"
    if dest.is_file() or shutil.which("tectonic"):
        return dest if dest.is_file() else Path(shutil.which("tectonic"))
    with urllib.request.urlopen(TECTONIC["url"], timeout=120) as r:  # noqa: S310 - fixed https URL
        data = r.read()
    if hashlib.sha256(data).hexdigest() != TECTONIC["sha256"]:
        raise RuntimeError("Tectonic download refused: unexpected checksum")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        binary = tar.extractfile("tectonic").read()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(binary)
    dest.chmod(dest.stat().st_mode | stat.S_IXUSR)
    return dest


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="job_pilot snapshot of the instance folder (online deployment)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("push", help="save the local instance folder as the first snapshot (or on top of the latest)")
    sub.add_parser("pull", help="restore the latest snapshot into the instance folder")
    sub.add_parser("new-key", help="print a new encryption key for JOB_PILOT_SNAPSHOT_KEY")
    sub.add_parser("level", help="transfer level: normal, reduced, reserve or closed")
    sub.add_parser("usage", help="what the online database used over the last days (numbers only)")
    sub.add_parser("backup", help="encrypted copy of the online snapshot in the instance folder (online_copy)")
    copy = sub.add_parser("open-copy", help="decrypt such a copy into an empty folder")
    copy.add_argument("file", type=Path)
    copy.add_argument("folder", type=Path)
    args = ap.parse_args(argv)
    if args.cmd == "open-copy":
        if args.folder.exists() and any(args.folder.iterdir()):
            print("the folder is not empty")
            return 1
        unpack(unseal(args.file.read_bytes()), args.folder)
        print(f"opened in {args.folder}")
        return 0
    if args.cmd == "new-key":
        print(new_key())
        return 0
    from app.agent import INSTANCE_DIR
    store = store_from_env()
    if store is None:
        print("JOB_PILOT_DATABASE_URL (or JOB_PILOT_SNAPSHOT_DIR) missing")
        return 2
    if args.cmd == "level":
        print(storage_summary(store)["level"])
        return 0
    if args.cmd == "usage":
        print(json.dumps(storage_summary(store)))
        return 0
    if args.cmd == "backup":
        print(backup(store, INSTANCE_DIR / COPY_FOLDER))
        return 0
    if args.cmd == "push":
        if local_version(INSTANCE_DIR) == 0 and store.version():
            print("a snapshot already exists online: pull first")
            return 1
        print("saved version", push(store, INSTANCE_DIR))
        return 0
    print("restored" if pull(store, INSTANCE_DIR) else "already up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main())
