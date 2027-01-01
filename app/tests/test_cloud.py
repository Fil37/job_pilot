"""SNAPSHOT_SYNC (deployment on Streamlit, 2026-11-23): the instance folder saved as one encrypted snapshot,
restored before use; a save on top of an older version is refused; a lease makes a running chain exclusive."""
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from conftest import env_vars, run_main  # noqa: E402

from app.agent import common_cloud as cloud  # noqa: E402
from app.agent.supervision import ClosingConnection  # noqa: E402

KEY = cloud.new_key()


def instance(tmp: Path) -> Path:
    folder = tmp / "instance"
    (folder / "runs" / "r1").mkdir(parents=True)
    with sqlite3.connect(folder / "job_pilot.db", factory=ClosingConnection) as c:
        c.execute("CREATE TABLE t (x TEXT)")
        c.execute("INSERT INTO t VALUES ('mon offre')")
    (folder / "profile.yaml").write_text("identity: {full_name: Prénom Nom}\n", encoding="utf-8")
    (folder / "runs" / "r1" / "cv.pdf").write_bytes(b"%PDF fake")
    (folder / "backups").mkdir()
    (folder / "backups" / "old.db").write_bytes(b"x" * 100)
    return folder


def test_snapshot_is_encrypted_restored_and_skips_local_backups():
    tmp = Path(tempfile.mkdtemp())
    store = cloud.FolderStore(tmp / "store")
    src = instance(tmp)
    assert cloud.push(store, src, KEY) == 1
    raw = (tmp / "store" / "main.bin").read_bytes()
    assert b"mon offre" not in raw and b"Pr\xc3\xa9nom" not in raw          # Neon only sees unreadable bytes
    dst = tmp / "elsewhere"
    assert cloud.pull(store, dst, KEY) is True and cloud.pull(store, dst, KEY) is False   # second time: up to date
    assert sqlite3.connect(dst / "job_pilot.db").execute("SELECT x FROM t").fetchone()[0] == "mon offre"
    assert (dst / "runs" / "r1" / "cv.pdf").read_bytes() == b"%PDF fake" and not (dst / "backups").exists()
    try:
        cloud.pull(store, tmp / "x", cloud.new_key())
        raise AssertionError("decrypted with another key")
    except Exception as exc:  # noqa: BLE001 - cryptography.fernet.InvalidToken
        assert "InvalidToken" in type(exc).__name__


def test_an_up_to_date_copy_downloads_nothing():
    """PULL_ASKS_VERSION_FIRST (real case 2026-12-22: 5 GB of transfer used up, database closed)."""
    tmp = Path(tempfile.mkdtemp())
    store, reads = cloud.FolderStore(tmp / "store"), []
    get = store.get
    store.get = lambda *a: reads.append(1) or get(*a)
    src, dst = instance(tmp), tmp / "b"
    cloud.push(store, src, KEY)
    assert cloud.pull(store, dst, KEY) and len(reads) == 1
    assert not cloud.pull(store, dst, KEY) and not cloud.pull(store, src, KEY) and len(reads) == 1
    cloud.push(store, src, KEY)
    assert cloud.pull(store, dst, KEY) and len(reads) == 2


def spend(store, size: int, days_ago: int = 0) -> None:
    import json
    from datetime import timedelta
    day = (cloud._now() - timedelta(days=days_ago)).date().isoformat()
    f = store.folder / "usage.json"
    f.write_text(json.dumps({**(json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}), day: [size, 1]}), encoding="utf-8")


def test_transfer_budget_stops_before_the_provider_does():
    """TRANSFER_BUDGET (2026-12-23): counted before the download, over 32 days, refused before the allowance ends."""
    assert [cloud.transfer_level(int(x * 1e9), int(5e9)) for x in (2.9, 3, 3.9, 4, 4.7, 4.8, 9)] == \
        ["normal", "reduced", "reduced", "reserve", "reserve", "closed", "closed"]
    assert cloud.transfer_level(10 ** 12, None) == "normal"
    tmp = Path(tempfile.mkdtemp())
    store = cloud.FolderStore(tmp / "store", limit=10 ** 6)
    src = instance(tmp)
    cloud.push(store, src, KEY)
    size = store.usage()["size"]
    assert cloud.pull(store, tmp / "b", KEY)
    assert store.usage()["used"] == size and store.usage()["downloads"] == 1
    spend(store, 960_000 - size + 1)                      # one byte too many
    try:
        cloud.pull(store, tmp / "c", KEY)
        raise AssertionError("downloaded past the budget")
    except cloud.TransferBudgetSpent:
        pass
    assert store.usage()["downloads"] == 1                # a refused download counts for nothing
    spend(store, 960_000 - size)
    assert cloud.pull(store, tmp / "c", KEY)
    (store.folder / "usage.json").unlink()
    spend(store, 10 ** 6, days_ago=31)
    assert cloud.storage_summary(store)["level"] == "closed"
    (store.folder / "usage.json").unlink()
    spend(store, 10 ** 6, days_ago=32)
    assert cloud.storage_summary(store)["level"] == "normal"


def test_automatic_chains_slow_down_then_stop():
    import os
    tmp = Path(tempfile.mkdtemp())
    store = cloud.FolderStore(tmp / "store", limit=10 ** 6)
    cloud.push(store, instance(tmp), KEY)
    os.environ["JOB_PILOT_SNAPSHOT_KEY"] = KEY
    ran = []

    def go(chain, folder):
        n = len(ran)
        assert cloud.run_synced(lambda: ran.append(chain) or {"status": "succeeded", "run_id": "r"}, owner="actions-1",
                                store=store, folder=folder, chain=chain) == 0
        return len(ran) > n
    try:
        assert go("inbox", tmp / "m0")
        spend(store, 600_000)
        assert not go("inbox", tmp / "m1") and not go("alerts", tmp / "m1")
        assert go("daily", tmp / "m1") and go("inbox", tmp / "m1")          # the data are here: no other download
        assert store.usage()["downloads"] == 2
        spend(store, 800_000)
        assert not go("daily", tmp / "m2") and not go("weekly", tmp / "m2")
        assert store.lease_holder() is None and cloud.pull(store, tmp / "page", KEY)      # the page still opens
    finally:
        os.environ.pop("JOB_PILOT_SNAPSHOT_KEY", None)


def test_old_reports_leave_the_snapshot_and_nothing_else():
    tmp = Path(tempfile.mkdtemp())
    src, now = instance(tmp), cloud._now().strftime("%Y%m%dT%H%M%S")
    for run in ("20200101T000000_aaaaaa", f"{now}_bbbbbb"):
        folder = src / "runs" / run / "application_x"
        folder.mkdir(parents=True)
        for f in (folder / "cv.pdf", folder / "report.json", folder.parent / "report.json", folder.parent / "digest.md"):
            f.write_text("x", encoding="utf-8")
    (src / cloud.COPY_FOLDER).mkdir()
    cloud.unpack(cloud.pack(src), tmp / "out")
    old, new = tmp / "out/runs/20200101T000000_aaaaaa", tmp / f"out/runs/{now}_bbbbbb"
    assert (old / "application_x/cv.pdf").exists() and (old / "application_x/report.json").exists()
    assert not (old / "report.json").exists() and not (old / "digest.md").exists()
    assert (new / "report.json").exists() and (new / "digest.md").exists()
    assert not (tmp / "out" / cloud.COPY_FOLDER).exists()
    assert (src / "runs/20200101T000000_aaaaaa/report.json").exists()       # nothing deleted on this machine


def test_both_forms_of_the_encrypted_snapshot_are_read():
    data = b"x" * 3000
    old, new = cloud.fernet(KEY).encrypt(data), cloud.seal(data, KEY)
    assert cloud.unseal(old, KEY) == cloud.unseal(new, KEY) == data and len(new) < 0.76 * len(old)


def test_encrypted_copy_on_this_machine():
    """ONLINE_BACKUP: one copy per version, checked, three kept, readable without the database."""
    import os
    tmp = Path(tempfile.mkdtemp())
    store, src, copies = cloud.FolderStore(tmp / "store", limit=10 ** 6), instance(tmp), tmp / "copies"
    assert cloud.backup(store, copies, KEY).startswith("nothing")
    for _ in range(5):
        cloud.push(store, src, KEY)
        assert cloud.backup(store, copies, KEY).startswith("copied")
    assert cloud.backup(store, copies, KEY).startswith("already") and store.usage()["downloads"] == 5
    files = sorted(copies.iterdir())
    assert [f.name for f in files] == [f"snapshot_{v:08d}.enc" for v in (3, 4, 5)]
    assert (os.name == "nt" or files[-1].stat().st_mode & 0o077 == 0) and b"mon offre" not in files[-1].read_bytes()
    os.environ["JOB_PILOT_SNAPSHOT_KEY"] = KEY
    try:
        assert cloud.main(["open-copy", str(files[-1]), str(tmp / "back")]) == 0
        assert cloud.main(["open-copy", str(files[-1]), str(tmp / "back")]) == 1       # never over existing data
    finally:
        os.environ.pop("JOB_PILOT_SNAPSHOT_KEY", None)
    assert sqlite3.connect(tmp / "back/job_pilot.db").execute("SELECT x FROM t").fetchone()[0] == "mon offre"
    cloud.push(store, src, KEY)
    spend(store, 800_000)
    assert cloud.backup(store, copies, KEY).startswith("skipped")


def test_a_used_up_quota_is_named():
    import psycopg
    store = object.__new__(cloud.PostgresStore)
    store.url = "x"
    for text, quota in (("ERROR:  Your account or project has exceeded the quota.", True), ("timeout", False)):
        def refuse(*a, _t=text, **k):
            raise psycopg.OperationalError(_t)
        store.psycopg = type("P", (), {"OperationalError": psycopg.OperationalError, "connect": staticmethod(refuse)})
        try:
            store.version()
            raise AssertionError("no error")
        except cloud.StoreUnavailable as exc:
            assert exc.quota is quota


def test_a_save_on_top_of_an_older_version_is_refused():
    """Streamlit and GitHub Actions both saved: the second one must reload instead of erasing the first."""
    tmp = Path(tempfile.mkdtemp())
    store = cloud.FolderStore(tmp / "store")
    a = instance(tmp)
    cloud.push(store, a, KEY)
    b = tmp / "b"
    cloud.pull(store, b, KEY)
    cloud.push(store, b, KEY)                   # b saves version 2
    try:
        cloud.push(store, a, KEY)               # a still on version 1
        raise AssertionError("an older copy overwrote a newer one")
    except cloud.SnapshotConflict:
        pass
    assert cloud.pull(store, a, KEY) and cloud.push(store, a, KEY) == 3


def test_a_written_document_survives_a_newer_snapshot():
    """KEEP_THE_WRITTEN_FILE (2026-12-28): another machine saved while a document was being written here: its data are
    restored AND the document is saved with them, instead of being thrown away."""
    from cryptography.fernet import Fernet
    tmp = Path(tempfile.mkdtemp())
    with env_vars(JOB_PILOT_SNAPSHOT_KEY=Fernet.generate_key().decode()):
        s, here, there = cloud.FolderStore(tmp / "s"), tmp / "here", tmp / "there"
        for f in (here, there):
            f.mkdir()
        (here / "a.txt").write_text("1", encoding="utf-8")
        cloud.push(s, here)
        cloud.pull(s, there)
        (there / "a.txt").write_text("2", encoding="utf-8")
        cloud.push(s, there)
        doc = here / "runs" / "project_tp" / "b.json"
        doc.parent.mkdir(parents=True)
        doc.write_text("{}", encoding="utf-8")
        assert cloud.push_with_file(s, here, doc) == 3 and (here / "a.txt").read_text(encoding="utf-8") == "2"
        cloud.pull(s, there)
        assert (there / "runs" / "project_tp" / "b.json").read_text(encoding="utf-8") == "{}"


def test_lease_makes_a_chain_exclusive_and_run_synced_saves_its_work():
    tmp = Path(tempfile.mkdtemp())
    store = cloud.FolderStore(tmp / "store")
    folder = instance(tmp)
    cloud.push(store, folder, KEY)
    assert store.lease("streamlit", 60) and not store.lease("actions-1", 60)
    assert store.lease_holder() == "streamlit"
    import os
    os.environ["JOB_PILOT_SNAPSHOT_KEY"] = KEY
    try:
        ran = []
        assert cloud.run_synced(lambda: ran.append(1) or {"status": "succeeded", "run_id": "r"}, owner="actions-1",
                                store=store, folder=folder) == 0
        assert ran == []                        # busy: skipped, not failed
        store.release("streamlit")

        def run():
            with sqlite3.connect(folder / "job_pilot.db", factory=ClosingConnection) as c:
                c.execute("INSERT INTO t VALUES ('collectée par Actions')")
            return {"status": "succeeded", "run_id": "r2"}
        assert cloud.run_synced(run, owner="actions-1", store=store, folder=folder) == 0
        assert store.lease_holder() is None and store.version() == 2
        other = tmp / "other"
        cloud.pull(store, other)
        assert sqlite3.connect(other / "job_pilot.db").execute("SELECT COUNT(*) FROM t").fetchone()[0] == 2
    finally:
        os.environ.pop("JOB_PILOT_SNAPSHOT_KEY", None)


def test_a_run_whose_save_is_refused_fails_loudly(monkeypatch):
    """RUN_NOT_SAVED (real case 2026-12-18: the page saved during the GitHub collection; the collection's save was
    refused three times and the run still ended « success », its offers lost): the run now fails (exit 1)."""
    tmp = Path(tempfile.mkdtemp())
    store = cloud.FolderStore(tmp / "store")
    folder = instance(tmp)
    cloud.push(store, folder, KEY)
    monkeypatch.setenv("JOB_PILOT_SNAPSHOT_KEY", KEY)
    monkeypatch.setattr(cloud.time, "sleep", lambda s: None)

    def run():
        other = tmp / "page"                    # someone else saves while the chain runs
        cloud.pull(store, other)
        cloud.push(store, other)
        return {"status": "succeeded", "run_id": "r3"}
    assert cloud.run_synced(run, owner="actions-1", store=store, folder=folder) == 1
    assert store.lease_holder() is None         # the lease is released all the same


def test_unsafe_archive_members_are_refused():
    import io
    import tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("../evil.txt")
        info.size = 1
        tar.addfile(info, io.BytesIO(b"x"))
    try:
        cloud.unpack(buf.getvalue(), Path(tempfile.mkdtemp()))
        raise AssertionError("path traversal accepted")
    except RuntimeError:
        pass


def test_postgres_store_same_contract():
    """The real Postgres store (Neon online): only when JOB_PILOT_TEST_PG_URL points to a throwaway database."""
    import os
    url = os.environ.get("JOB_PILOT_TEST_PG_URL")
    if not url:
        return
    tmp = Path(tempfile.mkdtemp())
    store = cloud.PostgresStore(url)
    with store._conn() as c:
        c.execute("DELETE FROM job_pilot_snapshot")
        c.execute("DELETE FROM job_pilot_usage")
    store._marked = 0.0
    assert store.lease("actions-1", 60) and not store.lease("streamlit", 60) and store.lease_holder() == "actions-1"
    folder = instance(tmp)
    assert cloud.push(store, folder, KEY) == 1          # first save even though a lease row already existed
    store.release("actions-1")
    assert store.lease_holder() is None and store.lease("streamlit", 60)
    b = tmp / "b"
    assert cloud.pull(store, b, KEY) and cloud.push(store, b, KEY) == 2
    try:
        cloud.push(store, folder, KEY)
        raise AssertionError("an older copy overwrote a newer one")
    except cloud.SnapshotConflict:
        pass
    assert sqlite3.connect(b / "job_pilot.db").execute("SELECT x FROM t").fetchone()[0] == "mon offre"
    u = store.usage()                                   # TRANSFER_BUDGET, same rules on the real store
    assert u["downloads"] == 1 and u["used"] >= u["size"] * 0.9 > 0 and 0 < u["awake_s"] <= 600, u
    with store._conn() as c:
        c.execute("UPDATE job_pilot_usage SET day = current_date - 31, bytes = %s", (int(0.96 * store.limit),))
    try:
        cloud.pull(store, tmp / "c", KEY)
        raise AssertionError("downloaded past the budget")
    except cloud.TransferBudgetSpent:
        pass
    with store._conn() as c:
        c.execute("UPDATE job_pilot_usage SET day = current_date - 32")
    assert cloud.pull(store, tmp / "c", KEY) and store.usage()["downloads"] == 1



def test_stored_files_follow_the_instance_and_stay_confined():
    """Real case 2026-11-25 (FILES_FOLLOW_THE_INSTANCE): online, every project said "fichier du brief absent" because the
    stored path was written by GitHub Actions (/home/runner/...) or on the PC. It is found in THIS runs folder; a path
    that would leave the folder is refused."""
    from app.agent import runs_path
    tmp = Path(tempfile.mkdtemp())
    runs = tmp / "instance" / "runs"
    (runs / "20261125T145206_x").mkdir(parents=True)
    (runs / "20261125T145206_x" / "brief_o1.md").write_text("# Projet", encoding="utf-8")
    stored = "/home/runner/work/_temp/instance/runs/20261125T145206_x/brief_o1.md"  # ANY_SYSTEM: a path written on GitHub's Linux machine, read elsewhere
    assert runs_path(stored, runs).read_text(encoding="utf-8") == "# Projet"
    assert runs_path(str(runs / "20261125T145206_x" / "brief_o1.md"), runs).is_file()
    assert runs_path("/home/runner/work/_temp/instance/runs/../../../etc/passwd", runs) is None  # ANY_SYSTEM: a path written on GitHub's Linux machine, read elsewhere
    assert runs_path("/etc/passwd", runs) is None and runs_path("", runs) is None and runs_path("/x/runs", runs) is None


if __name__ == "__main__":
    run_main(globals())
