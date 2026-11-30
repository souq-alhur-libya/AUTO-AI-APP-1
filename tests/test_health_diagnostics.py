from app.database.db import connect, transaction
from app.database.migrate import migrate, MIGRATIONS
from app.health import collect_diagnostics


def test_diagnostics_reports_schema_queue_and_worker_without_sensitive_data(tmp_path):
    path = tmp_path / 'health.sqlite3'
    migrate(path, 'tenant-health')
    with connect(path) as db, transaction(db):
        wid, pid = 'w-health', 'p-health'
        db.execute('INSERT INTO workspaces(id,tenant_id,name) VALUES(?,?,?)', (wid, 'tenant-health', 'Private workspace'))
        db.execute('INSERT INTO projects(id,tenant_id,workspace_id,name) VALUES(?,?,?,?)', (pid, 'tenant-health', wid, 'Secret project title'))
        db.execute("INSERT INTO execution_jobs(id,tenant_id,project_id,idempotency_key,job_type,status,attempts,max_attempts,lease_until) VALUES('j-health','tenant-health','p-health','health-key-0001','project.create_checkpoint','running',1,3,'2000-01-01T00:00:00+00:00')")
    report = collect_diagnostics(path, 'tenant-health', worker_running=True)
    assert report['status'] == 'degraded'
    assert report['database']['quick_check'] == 'ok'
    assert report['database']['schema'] == {'current': len(MIGRATIONS), 'expected': len(MIGRATIONS), 'pending': 0}
    assert report['queue']['running'] == 1 and report['queue']['expired_leases'] == 1
    assert 'Secret project title' not in str(report)
    assert str(path) not in str(report)


def test_diagnostics_handles_missing_database_without_leaking_path(tmp_path):
    path = tmp_path / 'missing-secret.sqlite3'
    report = collect_diagnostics(path, 'tenant-health', worker_running=False)
    assert report['status'] == 'degraded'
    assert report['database']['status'] == 'unavailable'
    assert str(path) not in str(report)


def test_diagnostics_api_requires_owner_token_and_returns_safe_summary(client, headers):
    denied = client.get('/api/v1/health/diagnostics')
    assert denied.status_code == 401
    response = client.get('/api/v1/health/diagnostics', headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body['database']['quick_check'] == 'ok'
    assert body['database']['schema']['pending'] == 0
    assert body['worker']['status'] == 'running'
    assert 'db_path' not in body and 'tenant_id' not in body
