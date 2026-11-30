"""Subprocess crash test: committed handler effect survives, retry deduplicates it."""
import os
import subprocess
import sys
import uuid
from pathlib import Path

from app.database.db import connect, transaction
from app.database.migrate import migrate
from app.execution.worker import JobWorker


def test_process_crash_after_checkpoint_commit_is_recovered_without_duplicate(tmp_path):
    db_path = tmp_path / 'crash.sqlite3'
    tenant = 'tenant-crash'
    migrate(db_path, tenant)
    wid, pid, jid = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    payload = '{"label":"Crash boundary","state":{"step":1}}'
    with connect(db_path) as db, transaction(db):
        db.execute('INSERT INTO workspaces(id,tenant_id,name) VALUES(?,?,?)', (wid, tenant, 'Crash test'))
        db.execute('INSERT INTO projects(id,tenant_id,workspace_id,name) VALUES(?,?,?,?)', (pid, tenant, wid, 'Crash test'))
        db.execute("INSERT INTO execution_jobs(id,tenant_id,project_id,idempotency_key,job_type,payload_json,status,attempts,max_attempts,available_at) VALUES(?,?,?,?,?,?, 'queued',0,3,CURRENT_TIMESTAMP)", (jid, tenant, pid, 'crash-' + jid, 'project.create_checkpoint', payload))
    code = f'''\nimport os\nfrom pathlib import Path\nfrom app.execution.worker import JobWorker\nw = JobWorker(Path({str(db_path)!r}), {tenant!r})\njob = w._claim_one()\nassert job is not None\nw._dispatch(job, __import__('json').loads(job['payload_json']))\nos._exit(23)\n'''
    env = os.environ.copy()
    env['PYTHONPATH'] = str(Path(__file__).resolve().parents[1])
    child = subprocess.run([sys.executable, '-c', code], env=env, check=False, timeout=15)
    assert child.returncode == 23
    with connect(db_path) as db:
        assert db.execute('SELECT COUNT(*) FROM execution_checkpoints WHERE job_id=?', (jid,)).fetchone()[0] == 1
        db.execute("UPDATE execution_jobs SET lease_until='2000-01-01T00:00:00+00:00' WHERE id=?", (jid,))
    worker = JobWorker(db_path, tenant)
    second = worker._claim_one()
    assert second and second['attempt_no'] == 2
    result = worker._dispatch(second, __import__('json').loads(second['payload_json']))
    assert result['deduplicated'] is True
    worker._finish(second, True, result=result)
    with connect(db_path) as db:
        checkpoints = db.execute('SELECT id FROM execution_checkpoints WHERE job_id=?', (jid,)).fetchall()
        attempts = db.execute('SELECT attempt_no,status FROM execution_attempts WHERE job_id=? ORDER BY attempt_no', (jid,)).fetchall()
        job = db.execute('SELECT status,attempts FROM execution_jobs WHERE id=?', (jid,)).fetchone()
    assert len(checkpoints) == 1
    assert [(r['attempt_no'], r['status']) for r in attempts] == [(1, 'failed'), (2, 'succeeded')]
    assert (job['status'], job['attempts']) == ('succeeded', 2)
