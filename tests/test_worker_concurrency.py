"""P16 reliability tests for durable SQLite job claiming and lease recovery."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import uuid

from app.database.db import connect, transaction
from app.database.migrate import migrate
from app.execution.worker import JobWorker


def _seed_job(db_path: Path, tenant: str = "tenant-p16") -> str:
    migrate(db_path, tenant)
    wid, pid, jid = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    with connect(db_path) as db, transaction(db):
        db.execute("INSERT INTO workspaces(id,tenant_id,name) VALUES(?,?,?)", (wid, tenant, "Reliability"))
        db.execute("INSERT INTO projects(id,tenant_id,workspace_id,name) VALUES(?,?,?,?)", (pid, tenant, wid, "P16"))
        db.execute("""INSERT INTO execution_jobs
            (id,tenant_id,project_id,idempotency_key,job_type,payload_json,status,attempts,max_attempts,available_at)
            VALUES(?,?,?,?,?,'{}','queued',0,3,CURRENT_TIMESTAMP)""",
            (jid, tenant, pid, "p16-" + jid, "project.create_checkpoint"))
    return jid


def test_concurrent_workers_never_claim_same_queued_job(tmp_path):
    db_path = tmp_path / "concurrent.sqlite3"
    jid = _seed_job(db_path)
    workers = [JobWorker(db_path, "tenant-p16") for _ in range(12)]
    with ThreadPoolExecutor(max_workers=12) as pool:
        claims = list(pool.map(lambda w: w._claim_one(), workers))
    claimed = [claim for claim in claims if claim is not None]
    assert len(claimed) == 1
    assert claimed[0]["id"] == jid
    with connect(db_path) as db:
        attempts = db.execute("SELECT attempt_no,worker_id,status FROM execution_attempts WHERE job_id=?", (jid,)).fetchall()
        job = db.execute("SELECT status,attempts,worker_id FROM execution_jobs WHERE id=?", (jid,)).fetchone()
    assert len(attempts) == 1
    assert job["status"] == "running" and job["attempts"] == 1
    assert job["worker_id"] == claimed[0]["worker_id"]


def test_expired_lease_is_reclaimed_as_next_attempt(tmp_path):
    db_path = tmp_path / "lease.sqlite3"
    jid = _seed_job(db_path)
    first = JobWorker(db_path, "tenant-p16")._claim_one()
    assert first and first["attempt_no"] == 1
    with connect(db_path) as db, transaction(db):
        db.execute("UPDATE execution_jobs SET lease_until='2000-01-01T00:00:00+00:00' WHERE id=?", (jid,))
    second = JobWorker(db_path, "tenant-p16")._claim_one()
    assert second and second["id"] == jid and second["attempt_no"] == 2
    assert second["worker_id"] != first["worker_id"]
    with connect(db_path) as db:
        rows = db.execute("SELECT attempt_no,status FROM execution_attempts WHERE job_id=? ORDER BY attempt_no", (jid,)).fetchall()
    assert [(r["attempt_no"], r["status"]) for r in rows] == [(1, "failed"), (2, "running")]


def test_worker_claim_is_tenant_scoped(tmp_path):
    db_path = tmp_path / "tenant.sqlite3"
    jid = _seed_job(db_path, "tenant-a")
    assert JobWorker(db_path, "tenant-b")._claim_one() is None
    with connect(db_path) as db:
        row = db.execute("SELECT status,attempts FROM execution_jobs WHERE id=?", (jid,)).fetchone()
    assert (row["status"], row["attempts"]) == ("queued", 0)


def test_stale_worker_cannot_finalize_reclaimed_job(tmp_path):
    db_path = tmp_path / "fenced.sqlite3"
    jid = _seed_job(db_path)
    worker = JobWorker(db_path, "tenant-p16")
    first = worker._claim_one()
    assert first is not None
    with connect(db_path) as db, transaction(db):
        db.execute("UPDATE execution_jobs SET lease_until='2000-01-01T00:00:00+00:00' WHERE id=?", (jid,))
    second = worker._claim_one()
    assert second is not None and second["attempt_no"] == 2
    assert worker._finish(first, True, result={"stale": True}) is False
    with connect(db_path) as db:
        job = db.execute("SELECT status,worker_id,attempts FROM execution_jobs WHERE id=?", (jid,)).fetchone()
        attempts = db.execute("SELECT attempt_no,status FROM execution_attempts WHERE job_id=? ORDER BY attempt_no", (jid,)).fetchall()
        events = db.execute("SELECT event_type FROM audit_events WHERE entity_id=? AND event_type LIKE 'execution.%'", (jid,)).fetchall()
    assert (job["status"], job["worker_id"], job["attempts"]) == ("running", second["worker_id"], 2)
    assert [(r["attempt_no"], r["status"]) for r in attempts] == [(1, "failed"), (2, "running")]
    assert events == []


def test_worker_stop_reports_timeout_and_can_finish_cooperatively(tmp_path):
    import threading
    import time

    worker = JobWorker(tmp_path / "lifecycle.sqlite3", "tenant-p16", poll_seconds=0.01)
    entered = threading.Event()
    release = threading.Event()

    def blocked_claim():
        entered.set()
        release.wait(2)
        return None

    worker._claim_one = blocked_claim
    assert worker.start() is True
    assert entered.wait(1)
    assert worker.stop(timeout=0.01) is False
    assert worker.status()["state"] == "stopping"
    assert worker.status()["stop_timed_out"] is True
    release.set()
    deadline = time.monotonic() + 1
    while worker.is_running() and time.monotonic() < deadline:
        time.sleep(0.005)
    assert worker.stop(timeout=0.1) is True
    assert worker.status()["state"] == "stopped"
    assert worker.status()["stopped_at"] is not None
    assert worker.start() is True
    assert worker.stop(timeout=1) is True
