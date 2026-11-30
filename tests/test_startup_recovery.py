from datetime import datetime, timedelta, timezone
import uuid

from app.core.startup_recovery import reconcile_startup
from app.database.db import connect, transaction
from app.database.migrate import migrate


def _job(db, tenant, project, *, status, attempts=1, max_attempts=3, lease_until=None):
    jid = str(uuid.uuid4())
    db.execute(
        """INSERT INTO execution_jobs
           (id,tenant_id,project_id,idempotency_key,job_type,payload_json,status,attempts,max_attempts,lease_until,worker_id)
           VALUES(?,?,?,?,?,'{}',?,?,?, ?,?)""",
        (jid, tenant, project, 'key-' + jid, 'task.update_status', status, attempts, max_attempts, lease_until, 'worker-' + jid if status == 'running' else None),
    )
    if status == 'running':
        db.execute("INSERT INTO execution_attempts(job_id,attempt_no,worker_id,status) VALUES(?,?,?,'running')", (jid, attempts, 'worker-' + jid))
    return jid


def test_startup_recovery_preserves_valid_lease_and_exposes_expired_for_reclaim(tmp_path):
    path = tmp_path / 'startup.sqlite3'; tenant = 'startup-tenant'
    migrate(path, tenant)
    wid, pid = str(uuid.uuid4()), str(uuid.uuid4())
    future = (datetime.now(timezone.utc) + timedelta(minutes=3)).isoformat()
    past = (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat()
    with connect(path) as db, transaction(db):
        db.execute('INSERT INTO workspaces(id,tenant_id,name) VALUES(?,?,?)', (wid, tenant, 'W'))
        db.execute('INSERT INTO projects(id,tenant_id,workspace_id,name) VALUES(?,?,?,?)', (pid, tenant, wid, 'P'))
        valid = _job(db, tenant, pid, status='running', lease_until=future)
        expired = _job(db, tenant, pid, status='running', lease_until=past)
        exhausted = _job(db, tenant, pid, status='running', attempts=3, max_attempts=3, lease_until=past)
    result = reconcile_startup(path, tenant)
    assert result['valid_leases_preserved'] == 1
    assert result['expired_leases_ready_for_worker_reclaim'] == 1
    assert result['retry_exhausted_jobs_terminalized'] == 1
    with connect(path) as db:
        rows = {r['id']: r for r in db.execute('SELECT id,status,worker_id,lease_until FROM execution_jobs')}
        attempts = db.execute('SELECT status FROM execution_attempts WHERE job_id=?', (exhausted,)).fetchone()
    assert rows[valid]['status'] == 'running' and rows[valid]['worker_id'] is not None
    assert rows[expired]['status'] == 'running' and rows[expired]['lease_until'] == past
    assert rows[exhausted]['status'] == 'failed' and rows[exhausted]['worker_id'] is None
    assert attempts['status'] == 'failed'


def test_startup_recovery_is_tenant_scoped(tmp_path):
    path = tmp_path / 'tenant.sqlite3'; migrate(path, 'tenant-a')
    with connect(path) as db:
        # The schema's tenant foreign key ensures the other tenant is independently valid.
        db.execute("INSERT INTO tenants(id,name) VALUES('tenant-b','Tenant B')")
        wid, pid = str(uuid.uuid4()), str(uuid.uuid4())
        db.execute('INSERT INTO workspaces(id,tenant_id,name) VALUES(?,?,?)', (wid, 'tenant-b', 'W'))
        db.execute('INSERT INTO projects(id,tenant_id,workspace_id,name) VALUES(?,?,?,?)', (pid, 'tenant-b', wid, 'P'))
        jid = _job(db, 'tenant-b', pid, status='running', attempts=3, max_attempts=3, lease_until='2000-01-01T00:00:00+00:00')
    result = reconcile_startup(path, 'tenant-a')
    assert result['retry_exhausted_jobs_terminalized'] == 0
    with connect(path) as db:
        assert db.execute('SELECT status FROM execution_jobs WHERE id=?', (jid,)).fetchone()['status'] == 'running'
