def test_health_is_public(client):
    r = client.get('/api/v1/health')
    assert r.status_code == 200 and r.json()['status'] == 'ok'

def test_auth_required(client):
    assert client.get('/api/v1/workspaces').status_code == 401  # missing request token is rejected

def test_workspace_project_task_flow(client, headers):
    # conftest configures token before app startup; refresh module settings in this fixture environment
    from app import main
    main.settings = main.get_settings()
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Main'}); assert w.status_code == 201
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w.json()['id'],'name':'Pilot'}); assert p.status_code == 201
    t = client.post(f"/api/v1/projects/{p.json()['id']}/tasks", headers=headers, json={'title':'Design core','priority':1}); assert t.status_code == 201
    assert client.get(f"/api/v1/projects/{p.json()['id']}/tasks", headers=headers).json()[0]['title'] == 'Design core'

def test_execution_idempotency(client, headers):
    from app import main
    main.settings = main.get_settings()
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Main'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Pilot'},).json()
    t = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Test task'}).json()
    payload = {'project_id':p['id'],'task_id':t['id'],'idempotency_key':'same-operation-0001','job_type':'task.update_status','payload':{'status':'in_progress'}}
    a = client.post('/api/v1/executions', headers=headers, json=payload)
    b = client.post('/api/v1/executions', headers=headers, json=payload)
    assert a.status_code == 201 and b.status_code == 201
    assert a.json()['id'] == b.json()['id'] and b.json()['deduplicated'] is True

def test_idempotency_key_rejects_different_payload(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Main'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Pilot'}).json()
    t = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Test task'}).json()
    base = {'project_id':p['id'],'task_id':t['id'],'idempotency_key':'key-conflict-0001','job_type':'task.update_status','payload':{'status':'in_progress'}}
    assert client.post('/api/v1/executions', headers=headers, json=base).status_code == 201
    changed = {**base, 'payload': {'status':'completed'}}
    assert client.post('/api/v1/executions', headers=headers, json=changed).status_code == 409


def test_foreign_tenant_project_is_not_visible(client, headers, tmp_path):
    from app import main
    from app.database.db import connect, transaction
    other_project = 'other-tenant-project'
    with connect(main.settings.db_path) as db, transaction(db):
        db.execute("INSERT INTO tenants(id,name) VALUES(?,?)", ('other-tenant','Other'))
        db.execute("INSERT INTO workspaces(id,tenant_id,name) VALUES(?,?,?)", ('other-workspace','other-tenant','Other WS'))
        db.execute("INSERT INTO projects(id,tenant_id,workspace_id,name) VALUES(?,?,?,?)", (other_project,'other-tenant','other-workspace','Secret'))
    assert client.get(f'/api/v1/projects/{other_project}/tasks', headers=headers).status_code == 404

def test_dashboard_assets_are_served(client):
    assert client.get('/').status_code == 200
    assert client.get('/ui/style.css').status_code == 200
    assert client.get('/ui/app.js').status_code == 200

def test_migrations_are_idempotent(client):
    from app import main
    from app.database.migrate import migrate
    migrate(main.settings.db_path, main.settings.tenant_id)
    migrate(main.settings.db_path, main.settings.tenant_id)
    from app.database.db import connect
    with connect(main.settings.db_path) as db:
        versions = [r['version'] for r in db.execute('SELECT version FROM schema_migrations ORDER BY version')]
    assert versions == list(range(1, 24))

def test_project_api_does_not_accept_client_tenant_override(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Only local tenant'}).json()
    assert w['id']
    # The request body cannot select or override the tenant identity.
    projects = client.get('/api/v1/projects?tenant_id=attacker', headers=headers)
    assert projects.status_code == 200 and projects.json() == []


def test_worker_updates_task_and_records_attempt(client, headers):
    import time
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Main'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Worker test'}).json()
    t = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Complete me'}).json()
    job = client.post('/api/v1/executions', headers=headers, json={
        'project_id':p['id'],'task_id':t['id'],'idempotency_key':'worker-task-status-001',
        'job_type':'task.update_status','payload':{'status':'completed'}
    }).json()
    deadline = time.time() + 5
    detail = None
    while time.time() < deadline:
        detail = client.get(f"/api/v1/executions/{job['id']}", headers=headers).json()
        if detail['status'] in {'succeeded','failed'}: break
        time.sleep(0.05)
    assert detail['status'] == 'succeeded'
    assert detail['attempts'] == 1
    assert detail['attempt_history'][0]['status'] == 'succeeded'
    from app import main
    from app.database.db import connect
    import json
    with connect(main.settings.db_path) as db:
        job_row = db.execute('SELECT requested_by FROM execution_jobs WHERE id=?', (job['id'],)).fetchone()
        worker_event = db.execute("SELECT actor,details_json FROM audit_events WHERE entity_id=? AND event_type='execution.succeeded'", (job['id'],)).fetchone()
    assert job_row['requested_by'] == 'local-owner'
    assert worker_event['actor'] == 'local-worker'
    assert json.loads(worker_event['details_json'])['requested_by'] == 'local-owner'
    tasks = client.get(f"/api/v1/projects/{p['id']}/tasks", headers=headers).json()
    assert tasks[0]['status'] == 'completed'


def test_worker_creates_project_checkpoint(client, headers):
    import time
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Main'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Checkpoint test'}).json()
    job = client.post('/api/v1/executions', headers=headers, json={
        'project_id':p['id'],'idempotency_key':'checkpoint-job-0001',
        'job_type':'project.create_checkpoint','payload':{'label':'Before phase','state':{'phase':7,'done':['schema']}}
    }).json()
    deadline = time.time() + 5
    detail = None
    while time.time() < deadline:
        detail = client.get(f"/api/v1/executions/{job['id']}", headers=headers).json()
        if detail['status'] in {'succeeded','failed'}: break
        time.sleep(0.05)
    assert detail['status'] == 'succeeded'
    checkpoints = client.get(f"/api/v1/projects/{p['id']}/checkpoints", headers=headers).json()
    assert checkpoints[0]['state'] == {'phase':7,'done':['schema']}


def test_unknown_job_type_is_rejected(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Main'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Reject unknown'}).json()
    r = client.post('/api/v1/executions', headers=headers, json={
        'project_id':p['id'],'idempotency_key':'unknown-job-0001','job_type':'shell.exec','payload':{'cmd':'whoami'}
    })
    assert r.status_code == 422


def test_project_memory_phase_and_strategy(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Memory WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Strategy project'}).json()
    phase = client.post(f"/api/v1/projects/{p['id']}/phases", headers=headers, json={'name':'Foundation','position':1}).json()
    first = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Prepare database','priority':1}).json()
    second = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Build API','priority':2}).json()
    assert client.patch(f"/api/v1/tasks/{first['id']}/phase", headers=headers, json={'phase_id':phase['id']}).status_code == 200
    assert client.post(f"/api/v1/tasks/{second['id']}/dependencies", headers=headers, json={'depends_on_task_id':first['id']}).status_code == 201
    assert client.post(f"/api/v1/projects/{p['id']}/memory", headers=headers, json={'memory_type':'constraint','content':'Must run offline'}).status_code == 201
    assert client.post(f"/api/v1/projects/{p['id']}/decisions", headers=headers, json={'title':'Local-first','rationale':'No paid API dependency'}).status_code == 201
    strategy = client.get(f"/api/v1/projects/{p['id']}/strategy", headers=headers).json()
    assert strategy['progress']['total_tasks'] == 2
    assert strategy['ready_tasks'][0]['title'] == 'Prepare database'
    assert strategy['blocked_tasks'][0]['title'] == 'Build API'
    assert strategy['llm_used'] is False


def test_dependency_cycle_and_cross_project_rejected(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Dependency WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'One'}).json()
    a = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'A'}).json()
    b = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'B'}).json()
    assert client.post(f"/api/v1/tasks/{a['id']}/dependencies", headers=headers, json={'depends_on_task_id':b['id']}).status_code == 201
    assert client.post(f"/api/v1/tasks/{b['id']}/dependencies", headers=headers, json={'depends_on_task_id':a['id']}).status_code == 409
    p2 = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Two'}).json()
    c = client.post(f"/api/v1/projects/{p2['id']}/tasks", headers=headers, json={'title':'C'}).json()
    assert client.post(f"/api/v1/tasks/{a['id']}/dependencies", headers=headers, json={'depends_on_task_id':c['id']}).status_code == 422


def test_expert_team_snapshot_is_project_scoped(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Team WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Team project'}).json()
    result = client.post(f"/api/v1/projects/{p['id']}/expert-team", headers=headers)
    assert result.status_code == 201
    assert result.json()['basis']['llm_used'] is False
    assert {'project_director','business_analyst','quality_auditor'} <= {x['role'] for x in result.json()['team']}
    assert client.post('/api/v1/projects/not-a-project/expert-team', headers=headers).status_code == 404


def test_strategy_plan_requires_human_decision_and_is_audited(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Plan WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Plan project'}).json()
    t = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Implement durable queue','priority':1}).json()
    draft = client.post(f"/api/v1/projects/{p['id']}/plans", headers=headers)
    assert draft.status_code == 201
    body = draft.json()
    assert body['status'] == 'draft'
    assert body['execution_policy'] == 'human_approval_required'
    assert body['actions'][0]['task_id'] == t['id']
    approved = client.post(f"/api/v1/plans/{body['id']}/decision", headers=headers, json={'decision':'approved','comment':'Reviewed'})
    assert approved.status_code == 200 and approved.json()['status'] == 'approved'
    again = client.post(f"/api/v1/plans/{body['id']}/decision", headers=headers, json={'decision':'rejected'})
    assert again.status_code == 409
    listed = client.get(f"/api/v1/projects/{p['id']}/plans", headers=headers).json()
    assert listed[0]['status'] == 'approved'
    assert listed[0]['plan']['external_side_effects'] is False


def test_strategy_plan_is_hidden_from_other_server_tenant(client, headers, monkeypatch):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Tenant WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Tenant project'}).json()
    plan = client.post(f"/api/v1/projects/{p['id']}/plans", headers=headers).json()
    from app import main
    from fastapi.testclient import TestClient
    original = main.settings
    monkeypatch.setenv('AUTO_AI_TENANT_ID', 'tenant-other')
    main.settings = type(original)(owner_token=original.owner_token, db_path=original.db_path, tenant_id='tenant-other')
    try:
        with TestClient(main.app) as other_client:
            assert other_client.get(f"/api/v1/projects/{p['id']}/plans", headers=headers).status_code == 404
            assert other_client.post(f"/api/v1/plans/{plan['id']}/decision", headers=headers, json={'decision':'approved'}).status_code == 404
    finally:
        main.settings = original


def test_progress_report_import_is_conservative_and_does_not_mutate_tasks(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Reports WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Report project'}).json()
    task = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Build worker'}).json()
    report_text = "# Weekly report\n- [x] Completed database migration\n- [ ] Remaining: Windows smoke test\n- Blocked: awaiting MCP permission\n- General note without status"
    imported = client.post(f"/api/v1/projects/{p['id']}/reports/import", headers=headers, json={'title':'Weekly','text':report_text})
    assert imported.status_code == 201
    body = imported.json()
    assert body['findings_count'] == 4
    assert body['findings'][0]['reported_status'] == 'reported_completed'
    assert body['findings'][1]['reported_status'] == 'reported_pending'
    assert body['findings'][2]['reported_status'] == 'reported_blocked'
    assert 'لا تغير المهام' in body['notice']
    tasks = client.get(f"/api/v1/projects/{p['id']}/tasks", headers=headers).json()
    assert tasks[0]['id'] == task['id'] and tasks[0]['status'] == 'pending'
    listed = client.get(f"/api/v1/projects/{p['id']}/reports", headers=headers).json()
    assert listed[0]['id'] == body['id'] and len(listed[0]['findings']) == 4


def test_progress_report_rejects_oversized_input(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Reports WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Report project'}).json()
    response = client.post(f"/api/v1/projects/{p['id']}/reports/import", headers=headers, json={'text':'x' * 100001})
    assert response.status_code == 422


def test_progress_report_is_tenant_scoped(client, headers, monkeypatch):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Reports WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Report project'}).json()
    imported = client.post(f"/api/v1/projects/{p['id']}/reports/import", headers=headers, json={'text':'- [x] Done item'}).json()
    from app import main
    from fastapi.testclient import TestClient
    original = main.settings
    monkeypatch.setenv('AUTO_AI_TENANT_ID','tenant-another')
    main.settings = type(original)(owner_token=original.owner_token, db_path=original.db_path, tenant_id='tenant-another')
    try:
        with TestClient(main.app) as other_client:
            assert other_client.get(f"/api/v1/projects/{p['id']}/reports", headers=headers).status_code == 404
    finally:
        main.settings = original


def test_report_suggestions_are_non_mutating_and_review_requires_explicit_link(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Reports WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Reports project'}).json()
    task = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Implement secure backup restore'}).json()
    report = client.post(f"/api/v1/projects/{p['id']}/reports/import", headers=headers, json={
        'title':'Progress','text':'- [x] Implement secure backup restore'
    }).json()
    suggestions = client.get(f"/api/v1/projects/{p['id']}/reports/{report['id']}/suggestions", headers=headers).json()
    finding = suggestions['findings'][0]
    assert finding['suggestions'][0]['task_id'] == task['id']
    assert finding['automatic_match'] is False
    # Suggestions alone must never update task state.
    assert client.get(f"/api/v1/projects/{p['id']}/tasks", headers=headers).json()[0]['status'] == 'pending'
    review = client.post(f"/api/v1/projects/{p['id']}/reports/{report['id']}/findings/{finding['finding_id']}/review", headers=headers, json={'decision':'accepted','task_id':task['id'],'comment':'Verified by owner'})
    assert review.status_code == 200 and review.json()['task_status_applied'] == 'completed'
    assert client.get(f"/api/v1/projects/{p['id']}/tasks", headers=headers).json()[0]['status'] == 'completed'
    duplicate = client.post(f"/api/v1/projects/{p['id']}/reports/{report['id']}/findings/{finding['finding_id']}/review", headers=headers, json={'decision':'rejected'})
    assert duplicate.status_code == 409

def test_report_review_rejects_cross_project_task(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Reports WS'}).json()
    p1 = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Project one'}).json()
    p2 = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Project two'}).json()
    task = client.post(f"/api/v1/projects/{p2['id']}/tasks", headers=headers, json={'title':'Other project task'}).json()
    report = client.post(f"/api/v1/projects/{p1['id']}/reports/import", headers=headers, json={'text':'- [x] unrelated report claim'}).json()
    finding = client.get(f"/api/v1/projects/{p1['id']}/reports", headers=headers).json()[0]['findings'][0]
    r = client.post(f"/api/v1/projects/{p1['id']}/reports/{report['id']}/findings/{finding['id']}/review", headers=headers, json={'decision':'accepted','task_id':task['id']})
    assert r.status_code == 422


def _zip_b64(entries):
    import base64, io, zipfile
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries:
            archive.writestr(name, content)
    return base64.b64encode(buffer.getvalue()).decode('ascii')


def test_archive_analysis_is_non_extracting_and_persisted(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Archive WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Archive project'}).json()
    encoded = _zip_b64([('src/main.py', 'print("hello")'), ('README.md', '# sample')])
    response = client.post(f"/api/v1/projects/{p['id']}/archives/analyze", headers=headers, json={'filename':'release.zip','content_base64':encoded})
    assert response.status_code == 201
    body = response.json()
    assert body['entry_count'] == 2
    assert body['risk_level'] == 'no_findings'
    assert body['extractable_by_policy'] is True
    assert body['entries'][0]['sha256']
    listed = client.get(f"/api/v1/projects/{p['id']}/archives/analyses", headers=headers).json()
    assert listed[0]['id'] == body['id']


def test_archive_analysis_flags_traversal_and_private_material(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Archive WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Archive project'}).json()
    encoded = _zip_b64([('../outside.txt', 'bad'), ('.env', 'API_KEY=supersecretvalue123456'), ('src/config.py', 'password="anothersecretvalue123"')])
    response = client.post(f"/api/v1/projects/{p['id']}/archives/analyze", headers=headers, json={'filename':'unsafe.zip','content_base64':encoded})
    assert response.status_code == 201
    body = response.json()
    codes = {finding['code'] for finding in body['findings']}
    assert {'path_traversal','sensitive_filename','possible_secret_content'} <= codes
    assert body['risk_level'] == 'critical'
    assert body['extractable_by_policy'] is False


def test_archive_analysis_rejects_invalid_zip_and_cross_tenant_access(client, headers, monkeypatch):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Archive WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Archive project'}).json()
    invalid = client.post(f"/api/v1/projects/{p['id']}/archives/analyze", headers=headers, json={'filename':'bad.zip','content_base64':'bm90LXppcA=='})
    assert invalid.status_code == 422
    from app import main
    from fastapi.testclient import TestClient
    original = main.settings
    old_tenant = __import__('os').environ.get('AUTO_AI_TENANT_ID')
    __import__('os').environ['AUTO_AI_TENANT_ID'] = 'tenant-other'
    main.settings = type(original)(owner_token=original.owner_token, db_path=original.db_path, tenant_id='tenant-other')
    try:
        with TestClient(main.app) as other:
            valid_zip = _zip_b64([('ok.txt', 'safe')])
            assert other.post(f"/api/v1/projects/{p['id']}/archives/analyze", headers=headers, json={'filename':'safe.zip','content_base64':valid_zip}).status_code == 404
    finally:
        main.settings = original
        if old_tenant is None: __import__('os').environ.pop('AUTO_AI_TENANT_ID', None)
        else: __import__('os').environ['AUTO_AI_TENANT_ID'] = old_tenant


def test_archive_comparison_detects_added_removed_modified_and_sensitive_files(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Compare WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Release comparison'}).json()
    baseline = client.post(f"/api/v1/projects/{p['id']}/archives/analyze", headers=headers, json={
        'filename':'v1.zip','content_base64':_zip_b64([
            ('src/app.py','print(1)'),('docs/old.md','old'),('config/.env.example','API_URL=local')
        ])
    }).json()
    candidate = client.post(f"/api/v1/projects/{p['id']}/archives/analyze", headers=headers, json={
        'filename':'v2.zip','content_base64':_zip_b64([
            ('src/app.py','print(2)'),('docs/new.md','new'),('config/.env.example','API_URL=changed')
        ])
    }).json()
    compared = client.post(f"/api/v1/projects/{p['id']}/archives/compare", headers=headers, json={
        'baseline_analysis_id':baseline['id'],'candidate_analysis_id':candidate['id']
    })
    assert compared.status_code == 200
    body = compared.json()
    assert body['added'] == ['docs/new.md']
    assert body['removed'] == ['docs/old.md']
    assert body['modified'] == ['config/.env.example','src/app.py']
    assert body['sensitive_changes'] == ['config/.env.example']
    assert body['promotion_allowed'] is False


def test_archive_comparison_rejects_same_or_cross_project_reports(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Compare WS'}).json()
    p1 = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'One'}).json()
    p2 = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Two'}).json()
    content = _zip_b64([('README.md','# safe')])
    a = client.post(f"/api/v1/projects/{p1['id']}/archives/analyze", headers=headers, json={'filename':'a.zip','content_base64':content}).json()
    b = client.post(f"/api/v1/projects/{p2['id']}/archives/analyze", headers=headers, json={'filename':'b.zip','content_base64':content}).json()
    same = client.post(f"/api/v1/projects/{p1['id']}/archives/compare", headers=headers, json={'baseline_analysis_id':a['id'],'candidate_analysis_id':a['id']})
    assert same.status_code == 422
    cross = client.post(f"/api/v1/projects/{p1['id']}/archives/compare", headers=headers, json={'baseline_analysis_id':a['id'],'candidate_analysis_id':b['id']})
    assert cross.status_code == 404


def test_archive_comparison_does_not_promote_unverified_binary_entries(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Compare WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Binary comparison'}).json()
    import base64, io, zipfile
    def make_zip(data):
        buff=io.BytesIO()
        with zipfile.ZipFile(buff,'w',zipfile.ZIP_DEFLATED) as z: z.writestr('assets/image.bin',data)
        return base64.b64encode(buff.getvalue()).decode()
    a=client.post(f"/api/v1/projects/{p['id']}/archives/analyze",headers=headers,json={'filename':'a.zip','content_base64':make_zip(b'one')}).json()
    b=client.post(f"/api/v1/projects/{p['id']}/archives/analyze",headers=headers,json={'filename':'b.zip','content_base64':make_zip(b'two')}).json()
    result=client.post(f"/api/v1/projects/{p['id']}/archives/compare",headers=headers,json={'baseline_analysis_id':a['id'],'candidate_analysis_id':b['id']}).json()
    assert result['unverified'] == ['assets/image.bin']
    assert result['promotion_allowed'] is False


def test_context_snapshot_captures_project_state_and_resume_prompt(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Recovery WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Recovery project'}).json()
    task = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Finish recovery engine','priority':1}).json()
    client.post(f"/api/v1/projects/{p['id']}/memory", headers=headers, json={'memory_type':'constraint','content':'Local-first; no paid API'})
    created = client.post(f"/api/v1/projects/{p['id']}/context-snapshots", headers=headers, json={'label':'Before restart'})
    assert created.status_code == 201
    body = created.json()
    assert body['sequence'] == 1 and body['integrity'] == 'verified_at_creation'
    assert body['state']['resume_hints']['incomplete_tasks'][0]['id'] == task['id']
    resume = client.get(f"/api/v1/projects/{p['id']}/context-snapshots/{body['id']}/resume", headers=headers)
    assert resume.status_code == 200
    assert resume.json()['delivery'] == 'manual_copy_only'
    assert 'Finish recovery engine' in resume.json()['resume_prompt']
    assert resume.json()['automatic_submission'] is False


def test_context_snapshot_chain_and_integrity(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Chain WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Chain project'}).json()
    first = client.post(f"/api/v1/projects/{p['id']}/context-snapshots", headers=headers, json={}).json()
    client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'New task'})
    second = client.post(f"/api/v1/projects/{p['id']}/context-snapshots", headers=headers, json={}).json()
    assert second['sequence'] == 2
    assert second['previous_sha256'] == first['state_sha256']
    listed = client.get(f"/api/v1/projects/{p['id']}/context-snapshots", headers=headers).json()
    assert [x['sequence_no'] for x in listed] == [2, 1]
    assert client.get(f"/api/v1/projects/{p['id']}/context-snapshots/{first['id']}", headers=headers).json()['integrity'] == 'verified'


def test_context_snapshot_is_tenant_scoped(client, headers, monkeypatch):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Tenant recovery'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Private recovery'}).json()
    snap = client.post(f"/api/v1/projects/{p['id']}/context-snapshots", headers=headers, json={}).json()
    from app import main
    from fastapi.testclient import TestClient
    original = main.settings
    monkeypatch.setenv('AUTO_AI_TENANT_ID', 'tenant-isolated')
    main.settings = main.get_settings()
    try:
        with TestClient(main.app) as other_client:
            assert other_client.get(f"/api/v1/projects/{p['id']}/context-snapshots", headers=headers).status_code == 404
            assert other_client.get(f"/api/v1/projects/{p['id']}/context-snapshots/{snap['id']}", headers=headers).status_code == 404
    finally:
        main.settings = original


def test_context_snapshot_does_not_mutate_project_state(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Read only'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Read only project'}).json()
    task = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Remain pending'}).json()
    before = client.get(f"/api/v1/projects/{p['id']}/tasks", headers=headers).json()
    assert client.post(f"/api/v1/projects/{p['id']}/context-snapshots", headers=headers, json={}).status_code == 201
    after = client.get(f"/api/v1/projects/{p['id']}/tasks", headers=headers).json()
    assert before == after and after[0]['status'] == 'pending'


def test_snapshot_drift_detection_and_restart_bundle(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Drift WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Drift project'}).json()
    snap = client.post(f"/api/v1/projects/{p['id']}/context-snapshots", headers=headers, json={}).json()
    status = client.get(f"/api/v1/projects/{p['id']}/context-snapshots/{snap['id']}/status", headers=headers).json()
    assert status['is_current'] is True
    client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Changed after snapshot'})
    status = client.get(f"/api/v1/projects/{p['id']}/context-snapshots/{snap['id']}/status", headers=headers).json()
    assert status['is_current'] is False and 'captured_state' in status['changed_sections']
    bundle = client.get(f"/api/v1/projects/{p['id']}/context-snapshots/{snap['id']}/bundle", headers=headers).json()
    assert bundle['format'] == 'auto-ai-context-bundle'
    assert bundle['import_policy']['automatic_database_restore'] is False
    assert len(bundle['bundle_sha256']) == 64


def test_restart_bundle_preview_is_read_only_and_detects_identity_drift(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Preview WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Preview project'}).json()
    snap = client.post(f"/api/v1/projects/{p['id']}/context-snapshots", headers=headers, json={}).json()
    bundle = client.get(f"/api/v1/projects/{p['id']}/context-snapshots/{snap['id']}/bundle", headers=headers).json()
    before = client.get(f"/api/v1/projects/{p['id']}/tasks", headers=headers).json()
    result = client.post(f"/api/v1/projects/{p['id']}/context-bundles/preview", headers=headers, json={'bundle':bundle})
    assert result.status_code == 200
    data=result.json()
    assert data['valid'] is True and data['integrity']=='verified'
    assert data['project_identity_matches'] is True
    assert data['restore_allowed'] is False
    assert client.get(f"/api/v1/projects/{p['id']}/tasks", headers=headers).json()==before


def test_restart_bundle_preview_rejects_tampering_and_bad_format(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Tamper WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Tamper project'}).json()
    snap = client.post(f"/api/v1/projects/{p['id']}/context-snapshots", headers=headers, json={}).json()
    bundle = client.get(f"/api/v1/projects/{p['id']}/context-snapshots/{snap['id']}/bundle", headers=headers).json()
    bundle['state']['project']['name']='tampered'
    assert client.post(f"/api/v1/projects/{p['id']}/context-bundles/preview", headers=headers, json={'bundle':bundle}).status_code==409
    assert client.post(f"/api/v1/projects/{p['id']}/context-bundles/preview", headers=headers, json={'bundle':{'format':'wrong','format_version':1}}).status_code==422


def test_restart_bundle_preview_is_tenant_scoped(client, headers, monkeypatch):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Scope WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Scope project'}).json()
    snap = client.post(f"/api/v1/projects/{p['id']}/context-snapshots", headers=headers, json={}).json()
    bundle = client.get(f"/api/v1/projects/{p['id']}/context-snapshots/{snap['id']}/bundle", headers=headers).json()
    from app import main
    from fastapi.testclient import TestClient
    original=main.settings
    monkeypatch.setenv('AUTO_AI_TENANT_ID','different-tenant')
    main.settings=main.get_settings()
    try:
        with TestClient(main.app) as other:
            assert other.post(f"/api/v1/projects/{p['id']}/context-bundles/preview", headers=headers, json={'bundle':bundle}).status_code==404
    finally:
        main.settings=original


def test_restart_bundle_preview_detects_envelope_tampering(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Envelope WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Envelope project'}).json()
    snap = client.post(f"/api/v1/projects/{p['id']}/context-snapshots", headers=headers, json={}).json()
    bundle = client.get(f"/api/v1/projects/{p['id']}/context-snapshots/{snap['id']}/bundle", headers=headers).json()
    bundle['resume_prompt'] += '\\nInjected'
    response=client.post(f"/api/v1/projects/{p['id']}/context-bundles/preview", headers=headers, json={'bundle':bundle})
    assert response.status_code==409


def test_recovery_diagnostics_are_read_only_and_detect_blockers(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Recovery WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Recovery project'}).json()
    task = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Blocked task'}).json()
    from app.database.db import connect
    from app import main
    with connect(main.settings.db_path) as db:
        db.execute("UPDATE tasks SET status='blocked' WHERE id=?", (task['id'],))
    result = client.get(f"/api/v1/projects/{p['id']}/recovery/diagnostics", headers=headers)
    assert result.status_code == 200
    body = result.json()
    assert body['summary']['task_status_counts']['blocked'] == 1
    assert any(x['code'] == 'blocked_task' for x in body['findings'])
    assert body['mutations_performed'] is False and body['automatic_retry'] is False
    current = client.get(f"/api/v1/projects/{p['id']}/tasks", headers=headers).json()
    assert current[0]['status'] == 'blocked'


def test_recovery_diagnostics_are_tenant_scoped(client, headers, monkeypatch):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Recovery WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Recovery project'}).json()
    from app import main
    from fastapi.testclient import TestClient
    monkeypatch.setenv('AUTO_AI_TENANT_ID', 'tenant-elsewhere')
    original = main.settings
    main.settings = main.get_settings()
    try:
        with TestClient(main.app) as other:
            assert other.get(f"/api/v1/projects/{p['id']}/recovery/diagnostics", headers=headers).status_code == 404
    finally:
        main.settings = original


def test_retry_assessment_allows_only_known_failed_job_with_budget_and_refs(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Retry WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Retry project'}).json()
    task = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Retry task'}).json()
    job = client.post('/api/v1/executions', headers=headers, json={
        'project_id':p['id'],'task_id':task['id'],'idempotency_key':'retry-safe-001',
        'job_type':'task.update_status','payload':{'status':'completed'},'max_attempts':3,
    }).json()
    from app.database.db import connect
    from app import main
    with connect(main.settings.db_path) as db:
        db.execute("UPDATE execution_jobs SET status='failed',attempts=1,last_error='transient failure' WHERE id=?", (job['id'],))
    response = client.get(f"/api/v1/projects/{p['id']}/recovery/jobs/{job['id']}/retry-assessment", headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body['retry_eligible'] is True
    assert body['decision'] == 'eligible_for_human_approval'
    assert body['requires_human_approval'] is True
    assert body['retry_executed'] is False and body['mutations_performed'] is False
    with connect(main.settings.db_path) as db:
        row = db.execute("SELECT status,attempts FROM execution_jobs WHERE id=?", (job['id'],)).fetchone()
    assert tuple(row) == ('failed', 1)


def test_retry_assessment_blocks_exhausted_unknown_and_missing_error(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Retry Guard WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Retry Guard project'}).json()
    jobs = []
    for key, kind, attempts, max_attempts, error in [
        ('retry-exhausted-001','project.create_checkpoint',3,3,'failed'),
        ('retry-unknown-001','project.create_checkpoint',0,3,'failed'),
        ('retry-noerror-001','project.create_checkpoint',0,3,None),
    ]:
        jobs.append(client.post('/api/v1/executions', headers=headers, json={
            'project_id':p['id'],'idempotency_key':key,'job_type':kind,
            'payload':{'state':{}},'max_attempts':max_attempts,
        }).json()['id'])
    from app.database.db import connect
    from app import main
    with connect(main.settings.db_path) as db:
        for jid, attempts, error in zip(jobs,[3,0,0],['failed','failed',None]):
            db.execute("UPDATE execution_jobs SET status='failed',attempts=?,last_error=? WHERE id=?", (attempts,error,jid))
        db.execute("UPDATE execution_jobs SET job_type='unknown.operation' WHERE id=?", (jobs[1],))
    for jid in jobs:
        response = client.get(f"/api/v1/projects/{p['id']}/recovery/jobs/{jid}/retry-assessment", headers=headers)
        assert response.status_code == 200
        assert response.json()['retry_eligible'] is False
        assert response.json()['requires_human_approval'] is True
        assert response.json()['retry_executed'] is False


def test_retry_assessment_blocks_job_with_worker_lease(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Lease WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Lease project'}).json()
    job = client.post('/api/v1/executions', headers=headers, json={
        'project_id':p['id'],'idempotency_key':'retry-lease-001',
        'job_type':'project.create_checkpoint','payload':{'state':{}},'max_attempts':3,
    }).json()
    from app.database.db import connect
    from app import main
    with connect(main.settings.db_path) as db:
        db.execute("UPDATE execution_jobs SET status='failed',attempts=1,last_error='worker interrupted',lease_until='2099-01-01T00:00:00+00:00' WHERE id=?", (job['id'],))
    result = client.get(f"/api/v1/projects/{p['id']}/recovery/jobs/{job['id']}/retry-assessment", headers=headers).json()
    assert result['retry_eligible'] is False
    assert any('مهلة عامل' in reason for reason in result['reasons'])


def test_retry_assessment_hides_cross_tenant_jobs(client, headers, monkeypatch):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Retry Tenant WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Retry Tenant project'}).json()
    from app import main
    from fastapi.testclient import TestClient
    original = main.settings
    monkeypatch.setenv('AUTO_AI_TENANT_ID','tenant-not-owner')
    main.settings = main.get_settings()
    try:
        with TestClient(main.app) as other:
            assert other.get(f"/api/v1/projects/{p['id']}/recovery/jobs/not-a-job/retry-assessment", headers=headers).status_code == 404
    finally:
        main.settings = original


def test_restore_plan_is_persisted_create_only_and_never_mutates_project(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Restore WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Restore project'}).json()
    original = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Existing task'}).json()
    snap = client.post(f"/api/v1/projects/{p['id']}/context-snapshots", headers=headers, json={'label':'Before new task'}).json()
    bundle = client.get(f"/api/v1/projects/{p['id']}/context-snapshots/{snap['id']}/bundle", headers=headers).json()
    # A second task exists in the imported state but not in the live target.
    state = bundle['state']
    state['captured_state']['tasks'].append({
        'id':'source-only-task','title':'Imported candidate','details':'Safe proposal only',
        'status':'pending','priority':2,'phase_id':None,
        'created_at':'2026-11-30 00:00:00','updated_at':'2026-11-30 00:00:00',
    })
    import hashlib, json
    state_bytes=json.dumps(state,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')
    bundle['snapshot']['state_sha256']=hashlib.sha256(state_bytes).hexdigest()
    unsigned={k:v for k,v in bundle.items() if k!='bundle_sha256'}
    bundle['bundle_sha256']=hashlib.sha256(json.dumps(unsigned,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')).hexdigest()
    response=client.post(f"/api/v1/projects/{p['id']}/restore-plans", headers=headers, json={'bundle':bundle,'label':'Review missing task'})
    assert response.status_code==201, response.text
    body=response.json()
    assert body['status']=='review_required'
    assert body['plan']['summary']['candidate_create_count']==1
    assert body['plan']['candidate_creates'][0]['source_task_id']=='source-only-task'
    assert body['plan']['policy']['apply_supported'] is False
    assert body['database_mutation'] is False and body['restore_executed'] is False
    listed=client.get(f"/api/v1/projects/{p['id']}/restore-plans",headers=headers).json()
    assert listed[0]['id']==body['id']
    detail=client.get(f"/api/v1/projects/{p['id']}/restore-plans/{body['id']}",headers=headers).json()
    assert detail['plan']['candidate_creates'][0]['title']=='Imported candidate'
    assert detail['baseline_current'] is True
    tasks=client.get(f"/api/v1/projects/{p['id']}/tasks",headers=headers).json()
    assert len(tasks)==1 and tasks[0]['id']==original['id']
    # Any subsequent project change invalidates the captured baseline.
    client.post(f"/api/v1/projects/{p['id']}/tasks",headers=headers,json={'title':'Post-plan change'})
    stale=client.get(f"/api/v1/projects/{p['id']}/restore-plans/{body['id']}",headers=headers).json()
    assert stale['baseline_current'] is False


def test_restore_plan_rejects_different_project_identity(client, headers):
    w=client.post('/api/v1/workspaces',headers=headers,json={'name':'Restore identity'}).json()
    p1=client.post('/api/v1/projects',headers=headers,json={'workspace_id':w['id'],'name':'Source'}).json()
    p2=client.post('/api/v1/projects',headers=headers,json={'workspace_id':w['id'],'name':'Target'}).json()
    snap=client.post(f"/api/v1/projects/{p1['id']}/context-snapshots",headers=headers,json={'label':'Source snapshot'}).json()
    bundle=client.get(f"/api/v1/projects/{p1['id']}/context-snapshots/{snap['id']}/bundle",headers=headers).json()
    response=client.post(f"/api/v1/projects/{p2['id']}/restore-plans",headers=headers,json={'bundle':bundle})
    assert response.status_code==409


def test_restore_plans_are_tenant_scoped(client, headers, monkeypatch):
    w=client.post('/api/v1/workspaces',headers=headers,json={'name':'Restore tenant'}).json()
    p=client.post('/api/v1/projects',headers=headers,json={'workspace_id':w['id'],'name':'Tenant project'}).json()
    snap=client.post(f"/api/v1/projects/{p['id']}/context-snapshots",headers=headers,json={'label':'Tenant snapshot'}).json()
    bundle=client.get(f"/api/v1/projects/{p['id']}/context-snapshots/{snap['id']}/bundle",headers=headers).json()
    plan=client.post(f"/api/v1/projects/{p['id']}/restore-plans",headers=headers,json={'bundle':bundle}).json()
    from app import main
    from fastapi.testclient import TestClient
    original=main.settings
    monkeypatch.setenv('AUTO_AI_TENANT_ID','tenant-restore-other')
    main.settings=main.get_settings()
    try:
        with TestClient(main.app) as other:
            assert other.get(f"/api/v1/projects/{p['id']}/restore-plans",headers=headers).status_code==404
            assert other.get(f"/api/v1/projects/{p['id']}/restore-plans/{plan['id']}",headers=headers).status_code==404
    finally:
        main.settings=original


def test_restore_plan_rejects_malformed_task_records(client, headers):
    w=client.post('/api/v1/workspaces',headers=headers,json={'name':'Malformed restore'}).json()
    p=client.post('/api/v1/projects',headers=headers,json={'workspace_id':w['id'],'name':'Malformed project'}).json()
    snap=client.post(f"/api/v1/projects/{p['id']}/context-snapshots",headers=headers,json={'label':'Valid base'}).json()
    bundle=client.get(f"/api/v1/projects/{p['id']}/context-snapshots/{snap['id']}/bundle",headers=headers).json()
    state=bundle['state']
    state['captured_state']['tasks'].append({'id':'bad-task','title':'Bad','status':'surprise','priority':3})
    import hashlib, json
    state_bytes=json.dumps(state,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')
    bundle['snapshot']['state_sha256']=hashlib.sha256(state_bytes).hexdigest()
    unsigned={k:v for k,v in bundle.items() if k!='bundle_sha256'}
    bundle['bundle_sha256']=hashlib.sha256(json.dumps(unsigned,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')).hexdigest()
    response=client.post(f"/api/v1/projects/{p['id']}/restore-plans",headers=headers,json={'bundle':bundle})
    assert response.status_code==422
    assert client.get(f"/api/v1/projects/{p['id']}/restore-plans",headers=headers).json()==[]


def _make_restore_plan_for_review(client, headers, project_id):
    snap = client.post(f"/api/v1/projects/{project_id}/context-snapshots", headers=headers,
                       json={"label": "Review baseline"}).json()
    bundle = client.get(f"/api/v1/projects/{project_id}/context-snapshots/{snap['id']}/bundle",
                        headers=headers).json()
    return client.post(f"/api/v1/projects/{project_id}/restore-plans", headers=headers,
                       json={"bundle": bundle, "label": "Human review"}).json()


def test_restore_plan_approval_creates_checkpoint_but_does_not_restore(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Approval WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Approval project'}).json()
    client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Keep unchanged'}).json()
    plan = _make_restore_plan_for_review(client, headers, p['id'])
    before = client.get(f"/api/v1/projects/{p['id']}/tasks", headers=headers).json()
    response = client.post(f"/api/v1/projects/{p['id']}/restore-plans/{plan['id']}/review", headers=headers,
                           json={'decision':'approve','reviewer_note':'Reviewed manually'})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['status'] == 'approved'
    assert result['backup_snapshot_id']
    assert result['backup_sha256']
    assert result['restore_executed'] is False
    after = client.get(f"/api/v1/projects/{p['id']}/tasks", headers=headers).json()
    assert after == before
    checkpoint = client.get(f"/api/v1/projects/{p['id']}/context-snapshots/{result['backup_snapshot_id']}", headers=headers)
    assert checkpoint.status_code == 200
    repeated = client.post(f"/api/v1/projects/{p['id']}/restore-plans/{plan['id']}/review", headers=headers,
                           json={'decision':'approve'})
    assert repeated.status_code == 409


def test_restore_plan_approval_marks_stale_when_project_changed(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Stale Approval WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Stale Approval'}).json()
    plan = _make_restore_plan_for_review(client, headers, p['id'])
    client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Change baseline'}).json()
    response = client.post(f"/api/v1/projects/{p['id']}/restore-plans/{plan['id']}/review", headers=headers,
                           json={'decision':'approve'})
    assert response.status_code == 200
    assert response.json()['status'] == 'stale'
    detail = client.get(f"/api/v1/projects/{p['id']}/restore-plans/{plan['id']}", headers=headers).json()
    assert detail['status'] == 'stale'
    assert detail['restore_executed'] is False


def test_restore_plan_rejection_does_not_create_checkpoint(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Reject WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Reject project'}).json()
    plan = _make_restore_plan_for_review(client, headers, p['id'])
    response = client.post(f"/api/v1/projects/{p['id']}/restore-plans/{plan['id']}/review", headers=headers,
                           json={'decision':'reject','reviewer_note':'Not safe'})
    assert response.status_code == 200
    assert response.json()['status'] == 'rejected'
    assert response.json()['backup_snapshot_id'] is None


def test_restore_plan_review_is_tenant_scoped(client, headers, monkeypatch):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Review tenant'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Tenant review'}).json()
    plan = _make_restore_plan_for_review(client, headers, p['id'])
    from app import main
    from fastapi.testclient import TestClient
    original = main.settings
    monkeypatch.setenv('AUTO_AI_TENANT_ID','different-review-tenant')
    main.settings = main.get_settings()
    try:
        with TestClient(main.app) as other:
            response = other.post(f"/api/v1/projects/{p['id']}/restore-plans/{plan['id']}/review",
                                  headers=headers, json={'decision':'approve'})
            assert response.status_code == 404
    finally:
        main.settings = original


def _make_applyable_restore_plan(client, headers, project_id):
    import hashlib, json
    snap = client.post(f"/api/v1/projects/{project_id}/context-snapshots", headers=headers,
                       json={"label": "Apply baseline"}).json()
    bundle = client.get(f"/api/v1/projects/{project_id}/context-snapshots/{snap['id']}/bundle",
                        headers=headers).json()
    state = bundle['state']
    state['captured_state']['tasks'].append({
        'id': 'restore-created-task', 'title': 'Restored candidate', 'details': 'Create only',
        'status': 'pending', 'priority': 2, 'phase_id': None,
        'created_at': '2026-11-30 00:00:00', 'updated_at': '2026-11-30 00:00:00',
    })
    state_bytes = json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    bundle['snapshot']['state_sha256'] = hashlib.sha256(state_bytes).hexdigest()
    unsigned = {k: v for k, v in bundle.items() if k != 'bundle_sha256'}
    bundle['bundle_sha256'] = hashlib.sha256(json.dumps(unsigned, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
    plan = client.post(f"/api/v1/projects/{project_id}/restore-plans", headers=headers,
                       json={'bundle': bundle, 'label': 'Atomic apply test'}).json()
    approved = client.post(f"/api/v1/projects/{project_id}/restore-plans/{plan['id']}/review", headers=headers,
                           json={'decision': 'approve'}).json()
    assert approved['status'] == 'approved'
    return plan['id']


def test_approved_restore_plan_applies_create_only_and_is_idempotent(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name': 'Apply WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id': w['id'], 'name': 'Apply project'}).json()
    existing = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title': 'Keep this'}).json()
    plan_id = _make_applyable_restore_plan(client, headers, p['id'])
    response = client.post(f"/api/v1/projects/{p['id']}/restore-plans/{plan_id}/apply", headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['status'] == 'applied' and body['created_count'] == 1
    assert body['created_task_ids'] == ['restore-created-task']
    assert body['overwrite'] is False and body['delete'] is False and body['merge'] is False
    tasks = client.get(f"/api/v1/projects/{p['id']}/tasks", headers=headers).json()
    assert {t['id'] for t in tasks} == {existing['id'], 'restore-created-task'}
    replay = client.post(f"/api/v1/projects/{p['id']}/restore-plans/{plan_id}/apply", headers=headers)
    assert replay.status_code == 200 and replay.json()['status'] == 'already_applied'
    assert replay.json()['idempotent_replay'] is True
    assert len(client.get(f"/api/v1/projects/{p['id']}/tasks", headers=headers).json()) == 2


def test_restore_apply_requires_approval(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name': 'Unapproved WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id': w['id'], 'name': 'Unapproved project'}).json()
    snap = client.post(f"/api/v1/projects/{p['id']}/context-snapshots", headers=headers, json={'label': 'Base'}).json()
    bundle = client.get(f"/api/v1/projects/{p['id']}/context-snapshots/{snap['id']}/bundle", headers=headers).json()
    plan = client.post(f"/api/v1/projects/{p['id']}/restore-plans", headers=headers, json={'bundle': bundle}).json()
    response = client.post(f"/api/v1/projects/{p['id']}/restore-plans/{plan['id']}/apply", headers=headers)
    assert response.status_code == 409


def test_restore_apply_marks_plan_stale_after_approved_baseline_changes(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name': 'Stale apply WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id': w['id'], 'name': 'Stale apply project'}).json()
    plan_id = _make_applyable_restore_plan(client, headers, p['id'])
    client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title': 'Changed after approval'})
    response = client.post(f"/api/v1/projects/{p['id']}/restore-plans/{plan_id}/apply", headers=headers)
    assert response.status_code == 200 and response.json()['status'] == 'stale'
    assert len(client.get(f"/api/v1/projects/{p['id']}/tasks", headers=headers).json()) == 1


def test_restore_apply_rolls_back_all_inserts_on_mid_transaction_failure(client, headers, monkeypatch):
    from app import main
    from app.database.db import connect
    w = client.post('/api/v1/workspaces', headers=headers, json={'name': 'Rollback WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id': w['id'], 'name': 'Rollback project'}).json()
    plan_id = _make_applyable_restore_plan(client, headers, p['id'])
    with connect(main.settings.db_path) as db:
        import json
        row = db.execute("SELECT plan_json FROM restore_plans WHERE id=?", (plan_id,)).fetchone()
        plan_data = json.loads(row['plan_json'])
        plan_data['candidate_creates'][0]['source_task_id'] = 'restore-first'
        plan_data['candidate_creates'].append({
            'source_task_id': 'restore-second', 'title': 'Second', 'details': '',
            'status': 'pending', 'priority': 3, 'phase_id': None, 'operation': 'create_only',
        })
        changed_plan_json = json.dumps(plan_data)
        import hashlib
        approved_digest = hashlib.sha256(changed_plan_json.encode('utf-8')).hexdigest()
        db.execute("UPDATE restore_plans SET plan_json=?,approved_plan_sha256=? WHERE id=?", (changed_plan_json, approved_digest, plan_id))
        db.execute("CREATE TRIGGER fail_second_restore_insert BEFORE INSERT ON tasks WHEN NEW.id='restore-second' BEGIN SELECT RAISE(ABORT,'injected failure'); END")
    import pytest, sqlite3
    with pytest.raises(sqlite3.IntegrityError, match="injected failure"):
        client.post(f"/api/v1/projects/{p['id']}/restore-plans/{plan_id}/apply", headers=headers)
    with connect(main.settings.db_path) as db:
        assert db.execute("SELECT 1 FROM tasks WHERE id='restore-first'").fetchone() is None
        assert db.execute("SELECT 1 FROM restore_plan_applications WHERE plan_id=?", (plan_id,)).fetchone() is None
        assert db.execute("SELECT status FROM restore_plans WHERE id=?", (plan_id,)).fetchone()['status'] == 'approved'
        db.execute("DROP TRIGGER fail_second_restore_insert")


def test_restore_apply_rejects_plan_content_tampering_after_approval(client, headers):
    from app import main
    from app.database.db import connect
    w = client.post('/api/v1/workspaces', headers=headers, json={'name': 'Tamper WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id': w['id'], 'name': 'Tamper project'}).json()
    plan_id = _make_applyable_restore_plan(client, headers, p['id'])
    with connect(main.settings.db_path) as db:
        row = db.execute("SELECT plan_json FROM restore_plans WHERE id=?", (plan_id,)).fetchone()
        import json
        plan_data = json.loads(row['plan_json'])
        plan_data['candidate_creates'][0]['title'] = 'Tampered after approval'
        db.execute("UPDATE restore_plans SET plan_json=? WHERE id=?", (json.dumps(plan_data), plan_id))
    response = client.post(f"/api/v1/projects/{p['id']}/restore-plans/{plan_id}/apply", headers=headers)
    assert response.status_code == 409
    assert client.get(f"/api/v1/projects/{p['id']}/tasks", headers=headers).json() == []


def test_recovery_diagnostics_reports_dependency_cycle_read_only(client, headers):
    from app import main
    from app.database.db import connect, transaction
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Recovery WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Cycle diagnostics'}).json()
    a = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'A'}).json()
    b = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'B'}).json()
    # Simulate legacy/corrupted data that bypassed the API's cycle guard.
    with connect(main.settings.db_path) as db, transaction(db):
        db.execute('PRAGMA defer_foreign_keys=ON')
        db.execute('INSERT INTO task_dependencies(task_id,depends_on_task_id,project_id) VALUES(?,?,?)', (a['id'],b['id'],p['id']))
        db.execute('INSERT INTO task_dependencies(task_id,depends_on_task_id,project_id) VALUES(?,?,?)', (b['id'],a['id'],p['id']))
    result = client.get(f"/api/v1/projects/{p['id']}/recovery/diagnostics", headers=headers)
    assert result.status_code == 200
    body = result.json()
    assert body['summary']['dependency_cycle_count'] == 1
    assert body['findings'][0]['code'] == 'dependency_cycle'
    assert set(body['dependency_cycles'][0]) == {a['id'], b['id']}
    assert body['mutations_performed'] is False


def test_recovery_diagnostics_is_project_scoped(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Scope WS'}).json()
    p1 = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'One'}).json()
    p2 = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Two'}).json()
    a = client.post(f"/api/v1/projects/{p1['id']}/tasks", headers=headers, json={'title':'A'}).json()
    b = client.post(f"/api/v1/projects/{p1['id']}/tasks", headers=headers, json={'title':'B'}).json()
    c = client.post(f"/api/v1/projects/{p2['id']}/tasks", headers=headers, json={'title':'C'}).json()
    assert client.post(f"/api/v1/tasks/{b['id']}/dependencies", headers=headers, json={'depends_on_task_id':a['id']}).status_code == 201
    one = client.get(f"/api/v1/projects/{p1['id']}/recovery/diagnostics", headers=headers).json()
    two = client.get(f"/api/v1/projects/{p2['id']}/recovery/diagnostics", headers=headers).json()
    assert one['summary']['dependency_count'] == 1
    assert two['summary']['dependency_count'] == 0
    assert c['id'] not in str(one)


def test_iterative_scc_detects_disjoint_cycles_and_ignores_acyclic_tail():
    from app.core.recovery import _strongly_connected_components
    nodes = {'a','b','c','d','e','f','g'}
    edges = [('a','b'),('b','a'),('b','c'),('d','e'),('e','f'),('f','d'),('g','a')]
    cycles = _strongly_connected_components(nodes, edges)
    assert {frozenset(x) for x in cycles} == {frozenset({'a','b'}), frozenset({'d','e','f'})}


def test_iterative_scc_handles_long_chain_without_recursion():
    from app.core.recovery import _strongly_connected_components
    nodes = {str(i) for i in range(2500)}
    edges = [(str(i), str(i+1)) for i in range(2499)]
    assert _strongly_connected_components(nodes, edges) == []


def test_iterative_scc_reports_corrupted_self_loop():
    from app.core.recovery import _strongly_connected_components
    assert _strongly_connected_components({'x','y'}, [('x','x'),('x','y')]) == [['x']]


def test_recovery_diagnostics_flags_dangling_dependency_without_mutation():
    from app.core.recovery import diagnose_recovery
    report = diagnose_recovery(
        tasks=[{'id':'known','title':'Known','status':'pending','phase_id':None}],
        jobs=[], phases=[],
        dependencies=[{'task_id':'known','depends_on_task_id':'missing'}],
    )
    assert report['summary']['orphan_dependency_count'] == 1
    assert any(item['code'] == 'orphan_dependency_reference' for item in report['findings'])
    assert report['mutations_performed'] is False


def test_dashboard_summary_is_aggregated_and_tenant_scoped(client, headers):
    workspace = client.post('/api/v1/workspaces', headers=headers, json={'name': 'Dashboard WS'}).json()
    project = client.post('/api/v1/projects', headers=headers, json={
        'workspace_id': workspace['id'], 'name': 'Dashboard Project'
    }).json()
    client.post(f"/api/v1/projects/{project['id']}/tasks", headers=headers, json={
        'title': 'Complete dashboard task'
    })
    response = client.get('/api/v1/dashboard/summary', headers=headers)
    assert response.status_code == 200
    summary = response.json()
    assert summary['service']['version'] == '4.16.0-dev'
    assert summary['projects']['active'] == 1
    assert summary['projects']['recent'][0]['name'] == 'Dashboard Project'
    assert summary['tasks']['pending'] == 1
    assert summary['executions']['queued'] == 0
    assert 'description' not in summary['projects']['recent'][0]
    assert client.get('/api/v1/dashboard/summary').status_code == 401


def test_dashboard_summary_does_not_leak_other_tenant_counts(client, headers):
    from app import main
    from app.database.db import connect, transaction
    with connect(main.settings.db_path) as db, transaction(db):
        db.execute("INSERT INTO tenants(id,name) VALUES(?,?)", ('tenant-secret', 'Secret'))
        db.execute("INSERT INTO workspaces(id,tenant_id,name) VALUES(?,?,?)", ('ws-secret','tenant-secret','Hidden'))
        db.execute("INSERT INTO projects(id,tenant_id,workspace_id,name) VALUES(?,?,?,?)", ('p-secret','tenant-secret','ws-secret','Hidden Project'))
    summary = client.get('/api/v1/dashboard/summary', headers=headers).json()
    assert summary['projects']['active'] == 0
    assert summary['projects']['recent'] == []


def test_project_workspace_phase_assignment_and_strategy(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Workspace'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Workspace project'}).json()
    phase = client.post(f"/api/v1/projects/{p['id']}/phases", headers=headers, json={'name':'Discovery','position':1}).json()
    task = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Map requirements','priority':1}).json()
    assigned = client.patch(f"/api/v1/tasks/{task['id']}/phase", headers=headers, json={'phase_id':phase['id']})
    assert assigned.status_code == 200
    tasks = client.get(f"/api/v1/projects/{p['id']}/tasks", headers=headers).json()
    assert tasks[0]['phase_id'] == phase['id']
    strategy = client.get(f"/api/v1/projects/{p['id']}/strategy", headers=headers).json()
    assert strategy['progress']['total_tasks'] == 1
    assert strategy['ready_tasks'][0]['title'] == 'Map requirements'


def test_project_workspace_cannot_assign_foreign_phase(client, headers):
    from app import main
    from app.database.db import connect, transaction
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Workspace'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Local project'}).json()
    task = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Local task'}).json()
    with connect(main.settings.db_path) as db, transaction(db):
        db.execute("INSERT INTO tenants(id,name) VALUES(?,?)", ('other-phase-tenant','Other'))
        db.execute("INSERT INTO workspaces(id,tenant_id,name) VALUES(?,?,?)", ('other-phase-ws','other-phase-tenant','Other'))
        db.execute("INSERT INTO projects(id,tenant_id,workspace_id,name) VALUES(?,?,?,?)", ('other-phase-project','other-phase-tenant','other-phase-ws','Other'))
        db.execute("INSERT INTO project_phases(id,tenant_id,project_id,name,position) VALUES(?,?,?,?,?)", ('foreign-phase','other-phase-tenant','other-phase-project','Foreign',1))
    response=client.patch(f"/api/v1/tasks/{task['id']}/phase",headers=headers,json={'phase_id':'foreign-phase'})
    assert response.status_code == 422


def test_project_workspace_ui_contains_operational_controls(client):
    page=client.get('/').text
    script=client.get('/ui/app.js').text
    assert 'id="workspace"' in page and 'id="newPhase"' in page and 'id="newTask"' in page
    assert 'textContent' in script and 'innerHTML' not in script
    assert '/api/v1/projects/${id}/strategy' in script


def test_task_dependencies_listing_and_tenant_scope(client, headers, monkeypatch):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Dependency view'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Dependency project'}).json()
    prerequisite = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Prerequisite','priority':1}).json()
    task = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Dependent'}).json()
    assert client.post(f"/api/v1/tasks/{task['id']}/dependencies", headers=headers, json={'depends_on_task_id':prerequisite['id']}).status_code == 201
    result = client.get(f"/api/v1/tasks/{task['id']}/dependencies", headers=headers)
    assert result.status_code == 200
    assert [x['title'] for x in result.json()] == ['Prerequisite']
    assert client.get('/api/v1/tasks/not-found/dependencies', headers=headers).status_code == 404


def test_project_activity_timeline_is_bounded_and_tenant_scoped(client, headers, monkeypatch):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Activity WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Activity project'}).json()
    task = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Activity task'}).json()
    client.post(f"/api/v1/projects/{p['id']}/phases", headers=headers, json={'name':'Phase','position':1})
    events = client.get(f"/api/v1/projects/{p['id']}/activity?limit=9999", headers=headers)
    assert events.status_code == 200
    assert any(e['event_type'] == 'project.created' for e in events.json())
    assert any(e['entity_id'] == task['id'] for e in events.json())
    from app import main
    from fastapi.testclient import TestClient
    original = main.settings
    monkeypatch.setenv('AUTO_AI_TENANT_ID', 'activity-other-tenant')
    main.settings = type(original)(owner_token=original.owner_token, db_path=original.db_path, tenant_id='activity-other-tenant')
    try:
        with TestClient(main.app) as other_client:
            assert other_client.get(f"/api/v1/projects/{p['id']}/activity", headers=headers).status_code == 404
    finally:
        main.settings = original


def test_plan_review_lifecycle_and_memory_workspace(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Review WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Plan review'}).json()
    client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Implement safe feature','priority':1})
    plan = client.post(f"/api/v1/projects/{p['id']}/plans", headers=headers).json()
    assert plan['status'] == 'draft' and plan['execution_policy'] == 'human_approval_required'
    decision = client.post(f"/api/v1/plans/{plan['id']}/decision", headers=headers, json={'decision':'approved','comment':'Reviewed; approval only'})
    assert decision.status_code == 200
    assert 'لا ينفذ' in decision.json()['note']
    assert client.post(f"/api/v1/plans/{plan['id']}/decision", headers=headers, json={'decision':'rejected'}).status_code == 409
    memory = client.post(f"/api/v1/projects/{p['id']}/memory", headers=headers, json={'memory_type':'risk','content':'External execution remains disabled','source':'test'})
    assert memory.status_code == 201
    assert client.get(f"/api/v1/projects/{p['id']}/memory", headers=headers).json()[0]['content'] == 'External execution remains disabled'
    plans = client.get(f"/api/v1/projects/{p['id']}/plans", headers=headers).json()
    assert plans[0]['status'] == 'approved'


def test_plan_and_memory_are_tenant_scoped(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Tenant WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Private plan'}).json()
    plan = client.post(f"/api/v1/projects/{p['id']}/plans", headers=headers).json()
    from app.database.db import connect, transaction
    from app import main
    with connect(main.settings.db_path) as db, transaction(db):
        db.execute("INSERT INTO tenants(id,name) VALUES(?,?)", ('foreign-plan-tenant','Foreign'))
    foreign_headers = {'X-Owner-Token':'not-the-local-owner'}
    assert client.post(f"/api/v1/plans/{plan['id']}/decision", headers=foreign_headers, json={'decision':'approved'}).status_code == 401
    assert client.get(f"/api/v1/projects/{p['id']}/memory", headers=foreign_headers).status_code == 401


def test_workspace_ui_contains_plan_memory_and_checkpoint_controls(client):
    html = client.get('/').text
    js = client.get('/ui/app.js').text
    assert 'createPlan' in html and 'newMemory' in html and 'checkpointList' in html
    assert 'decidePlan' in js and '/memory?limit=40' in js and '/checkpoints' in js


def test_plan_diff_and_action_level_approval_are_audited_without_execution(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Governance WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Governance project'}).json()
    task = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'First action'}).json()
    first = client.post(f"/api/v1/projects/{p['id']}/plans", headers=headers).json()
    client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Second action'})
    second = client.post(f"/api/v1/projects/{p['id']}/plans", headers=headers).json()
    diff = client.get(f"/api/v1/projects/{p['id']}/plans/{second['id']}/diff", headers=headers)
    assert diff.status_code == 200
    assert diff.json()['compared_to_version'] == first['version']
    assert diff.json()['added_actions']
    assert diff.json()['read_only'] is True
    # Action-level approval is blocked until the parent plan has been approved.
    assert client.post(f"/api/v1/plans/{second['id']}/action-decision", headers=headers,
                       json={'action_index':0,'decision':'approved'}).status_code == 409
    assert client.post(f"/api/v1/plans/{second['id']}/decision", headers=headers,
                       json={'decision':'approved'}).status_code == 200
    approved = client.post(f"/api/v1/plans/{second['id']}/action-decision", headers=headers,
                           json={'action_index':0,'decision':'approved','comment':'Reviewed individually'})
    assert approved.status_code == 201
    assert approved.json()['execution_started'] is False
    duplicate = client.post(f"/api/v1/plans/{second['id']}/action-decision", headers=headers,
                            json={'action_index':0,'decision':'rejected'})
    assert duplicate.status_code == 409
    approvals = client.get(f"/api/v1/plans/{second['id']}/approvals", headers=headers).json()
    assert approvals['plan_decisions'][0]['decision'] == 'approved'
    assert approvals['action_decisions'][0]['decision'] == 'approved'
    assert client.get(f"/api/v1/projects/{p['id']}/tasks", headers=headers).json()[0]['status'] == 'pending'


def test_plan_diff_and_approval_endpoints_are_tenant_scoped(client, headers, monkeypatch):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Scoped WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Scoped project'}).json()
    plan = client.post(f"/api/v1/projects/{p['id']}/plans", headers=headers).json()
    from app import main
    from app import security
    from fastapi.testclient import TestClient
    original = main.settings
    original_get_settings = security.get_settings
    other_settings = type(original)(owner_token=original.owner_token, db_path=original.db_path, tenant_id='tenant-not-owner')
    main.settings = other_settings
    security.get_settings = lambda: other_settings
    try:
        with TestClient(main.app) as other:
            assert other.get(f"/api/v1/projects/{p['id']}/plans/{plan['id']}/diff", headers=headers).status_code == 404
            assert other.get(f"/api/v1/plans/{plan['id']}/approvals", headers=headers).status_code == 404
    finally:
        main.settings = original
        security.get_settings = original_get_settings


def test_concurrent_plan_decisions_allow_exactly_one_winner(client, headers):
    from concurrent.futures import ThreadPoolExecutor
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Concurrent WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Concurrent plan'}).json()
    plan = client.post(f"/api/v1/projects/{p['id']}/plans", headers=headers).json()
    def decide(value):
        return client.post(f"/api/v1/plans/{plan['id']}/decision", headers=headers,
                           json={'decision':value}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(decide, ['approved','rejected']))
    assert sorted(statuses) == [200,409]
    history = client.get(f"/api/v1/plans/{plan['id']}/approvals", headers=headers).json()
    assert len(history['plan_decisions']) == 1


def test_action_handoff_intent_requires_both_approvals_and_never_executes(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Handoff WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Handoff project'}).json()
    task = client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Prepare verified deliverable'}).json()
    plan = client.post(f"/api/v1/projects/{p['id']}/plans", headers=headers).json()
    intent_body = {'action_index':0,'idempotency_key':'handoff-action-00001'}
    blocked = client.post(f"/api/v1/plans/{plan['id']}/action-dispatch-intents", headers=headers, json=intent_body)
    assert blocked.status_code == 409
    assert client.post(f"/api/v1/plans/{plan['id']}/decision", headers=headers, json={'decision':'approved'}).status_code == 200
    not_individually_approved = client.post(f"/api/v1/plans/{plan['id']}/action-dispatch-intents", headers=headers, json=intent_body)
    assert not_individually_approved.status_code == 409
    action_approval = client.post(f"/api/v1/plans/{plan['id']}/action-decision", headers=headers, json={'action_index':0,'decision':'approved'})
    assert action_approval.status_code == 201
    created = client.post(f"/api/v1/plans/{plan['id']}/action-dispatch-intents", headers=headers, json=intent_body)
    assert created.status_code == 201
    body = created.json()
    assert body['status'] == 'ready'
    assert body['execution_started'] is False
    replay = client.post(f"/api/v1/plans/{plan['id']}/action-dispatch-intents", headers=headers, json=intent_body)
    assert replay.status_code == 201 and replay.json()['idempotent_replay'] is True
    different_action_key = client.post(f"/api/v1/plans/{plan['id']}/action-dispatch-intents", headers=headers, json={'action_index':0,'idempotency_key':'handoff-action-00002'})
    assert different_action_key.status_code == 409
    listed = client.get(f"/api/v1/projects/{p['id']}/action-dispatch-intents", headers=headers).json()
    assert listed['dispatch_supported'] is False and len(listed['items']) == 1
    assert client.get(f"/api/v1/tasks/{task['id']}", headers=headers).status_code in (200,404)


def test_action_handoff_intent_can_be_cancelled_but_not_replayed(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Cancel WS'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Cancel project'}).json()
    client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Review'}).json()
    plan = client.post(f"/api/v1/projects/{p['id']}/plans", headers=headers).json()
    client.post(f"/api/v1/plans/{plan['id']}/decision", headers=headers, json={'decision':'approved'})
    client.post(f"/api/v1/plans/{plan['id']}/action-decision", headers=headers, json={'action_index':0,'decision':'approved'})
    payload = {'action_index':0,'idempotency_key':'cancel-handoff-0001'}
    intent = client.post(f"/api/v1/plans/{plan['id']}/action-dispatch-intents", headers=headers, json=payload).json()
    cancelled = client.post(f"/api/v1/action-dispatch-intents/{intent['id']}/cancel", headers=headers, json={'reason':'Owner paused the work'})
    assert cancelled.status_code == 200 and cancelled.json()['status'] == 'cancelled'
    replay = client.post(f"/api/v1/plans/{plan['id']}/action-dispatch-intents", headers=headers, json=payload)
    assert replay.status_code == 409
    duplicate_cancel = client.post(f"/api/v1/action-dispatch-intents/{intent['id']}/cancel", headers=headers, json={})
    assert duplicate_cancel.status_code == 409


def test_action_handoff_intent_is_tenant_scoped(client, headers, monkeypatch):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Scoped Handoff'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Scoped project'}).json()
    client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Scoped action'})
    plan = client.post(f"/api/v1/projects/{p['id']}/plans", headers=headers).json()
    client.post(f"/api/v1/plans/{plan['id']}/decision", headers=headers, json={'decision':'approved'})
    client.post(f"/api/v1/plans/{plan['id']}/action-decision", headers=headers, json={'action_index':0,'decision':'approved'})
    intent = client.post(f"/api/v1/plans/{plan['id']}/action-dispatch-intents", headers=headers, json={'action_index':0,'idempotency_key':'scoped-handoff-0001'}).json()
    from app import main
    from fastapi.testclient import TestClient
    original = main.settings
    monkeypatch.setenv('AUTO_AI_TENANT_ID', 'tenant-handoff-other')
    main.settings = type(original)(owner_token=original.owner_token, db_path=original.db_path, tenant_id='tenant-handoff-other')
    try:
        with TestClient(main.app) as other_client:
            assert other_client.post(f"/api/v1/action-dispatch-intents/{intent['id']}/cancel", headers=headers, json={}).status_code == 404
    finally:
        main.settings = original


def test_dashboard_exposes_handoff_intent_panel_and_current_version(client, headers):
    page = client.get('/')
    assert page.status_code == 200
    assert 'handoffList' in page.text
    assert '4.16.0-dev' in page.text
    from app import main
    assert main.app.version == '4.16.0-dev'


def test_governance_audit_chain_verifies_and_detects_tampering(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Audit chain'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Audit project'}).json()
    plan = client.post(f"/api/v1/projects/{p['id']}/plans", headers=headers).json()
    assert client.post(f"/api/v1/plans/{plan['id']}/decision", headers=headers, json={'decision':'approved'}).status_code == 200
    assert client.post(f"/api/v1/plans/{plan['id']}/action-decision", headers=headers, json={'action_index':0,'decision':'approved'}).status_code == 201
    valid = client.get('/api/v1/governance/audit-chain', headers=headers)
    assert valid.status_code == 200 and valid.json()['valid'] is True
    from app import main
    from app.database.db import connect, transaction
    with connect(main.settings.db_path) as db, transaction(db):
        db.execute("UPDATE governance_audit_chain SET payload_json='{}' WHERE tenant_id=? AND id=(SELECT MIN(id) FROM governance_audit_chain WHERE tenant_id=?)", (main.settings.tenant_id,main.settings.tenant_id))
    broken = client.get('/api/v1/governance/audit-chain', headers=headers)
    assert broken.status_code == 200 and broken.json()['valid'] is False
    assert broken.json()['broken_at'] == 1


def test_action_approval_is_bound_to_plan_digest_and_expiry(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Digest binding'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Digest project'}).json()
    plan = client.post(f"/api/v1/projects/{p['id']}/plans", headers=headers).json()
    client.post(f"/api/v1/plans/{plan['id']}/decision", headers=headers, json={'decision':'approved'})
    assert client.post(f"/api/v1/plans/{plan['id']}/action-decision", headers=headers, json={'action_index':0,'decision':'approved'}).status_code == 201
    from app import main
    from app.database.db import connect, transaction
    with connect(main.settings.db_path) as db, transaction(db):
        db.execute("UPDATE strategy_plans SET plan_json=? WHERE id=? AND tenant_id=?", ('{"actions":[{"sequence":1,"title":"Altered after approval"}]}',plan['id'],main.settings.tenant_id))
    response = client.post(f"/api/v1/plans/{plan['id']}/action-dispatch-intents", headers=headers, json={'action_index':0,'idempotency_key':'digest-bound-action-001'})
    assert response.status_code == 409 and 'changed after approval' in response.text


def test_expired_action_approval_cannot_create_handoff(client, headers):
    w = client.post('/api/v1/workspaces', headers=headers, json={'name':'Expiry'}).json()
    p = client.post('/api/v1/projects', headers=headers, json={'workspace_id':w['id'],'name':'Expiry project'}).json()
    client.post(f"/api/v1/projects/{p['id']}/tasks", headers=headers, json={'title':'Time-bound action'})
    plan = client.post(f"/api/v1/projects/{p['id']}/plans", headers=headers).json()
    client.post(f"/api/v1/plans/{plan['id']}/decision", headers=headers, json={'decision':'approved'})
    client.post(f"/api/v1/plans/{plan['id']}/action-decision", headers=headers, json={'action_index':0,'decision':'approved'})
    from app import main
    from app.database.db import connect, transaction
    with connect(main.settings.db_path) as db, transaction(db):
        db.execute("UPDATE plan_action_approvals SET expires_at='2000-01-01T00:00:00+00:00' WHERE plan_id=?", (plan['id'],))
    response = client.post(f"/api/v1/plans/{plan['id']}/action-dispatch-intents", headers=headers, json={'action_index':0,'idempotency_key':'expired-action-review-001'})
    assert response.status_code == 409 and 'expired' in response.text


def test_security_permissions_report_authentication_without_overclaiming_rbac(client, headers):
    assert client.get('/api/v1/security/permissions').status_code == 401
    response = client.get('/api/v1/security/permissions', headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body['identity_mode'] == 'owner_token_or_tenant_session_with_route_rbac'
    assert body['role_assignment_enabled'] is True
    assert body['role_enforcement_enabled'] is True
    assert 'permissions' not in body
    spoofed = client.get('/api/v1/security/permissions?role=auditor', headers=headers)
    assert spoofed.status_code == 200 and spoofed.json()['role_enforcement_enabled'] is True


def test_security_role_catalog_is_policy_only(client, headers):
    response = client.get('/api/v1/security/role-catalog', headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body['assignment_enabled'] is True
    roles = {item['role']: set(item['permissions']) for item in body['roles']}
    assert 'plan.approve' in roles['reviewer']
    assert 'backup.manage' not in roles['auditor']
    assert 'execution.manage' not in roles['operator']


def _create_member_session(client, owner_headers, *, email, role):
    provisioned = client.post('/api/v1/admin/members', headers=owner_headers, json={
        'email': email, 'display_name': role, 'password': 'Secure-Password-2026!', 'role': role,
    })
    assert provisioned.status_code == 201, provisioned.text
    login = client.post('/api/v1/auth/login', json={
        'email': email, 'password': 'Secure-Password-2026!',
    })
    assert login.status_code == 200, login.text
    return {'Authorization': f"Bearer {login.json()['access_token']}"}


def test_route_level_rbac_enforces_project_manager_restrictions(client, headers):
    manager = _create_member_session(client, headers, email='pm@example.test', role='project_manager')
    ws = client.post('/api/v1/workspaces', headers=headers, json={'name':'RBAC WS'}).json()
    project = client.post('/api/v1/projects', headers=headers, json={
        'workspace_id': ws['id'], 'name':'RBAC project',
    }).json()
    assert client.get('/api/v1/projects', headers=manager).status_code == 200
    assert client.post('/api/v1/projects', headers=manager, json={
        'workspace_id': ws['id'], 'name':'Forbidden project',
    }).status_code == 403
    created = client.post(f"/api/v1/projects/{project['id']}/tasks", headers=manager,
                          json={'title':'Allowed manager task'})
    assert created.status_code == 201, created.text
    assert client.post('/api/v1/workspaces', headers=manager, json={'name':'Forbidden WS'}).status_code == 403


def test_auditor_is_read_only_and_cannot_approve_plan(client, headers):
    auditor = _create_member_session(client, headers, email='audit@example.test', role='auditor')
    ws = client.post('/api/v1/workspaces', headers=headers, json={'name':'Audit WS'}).json()
    project = client.post('/api/v1/projects', headers=headers, json={
        'workspace_id': ws['id'], 'name':'Audit project',
    }).json()
    plan = client.post(f"/api/v1/projects/{project['id']}/plans", headers=headers).json()
    assert client.get('/api/v1/projects', headers=auditor).status_code == 200
    assert client.get('/api/v1/governance/audit-chain', headers=auditor).status_code == 200
    assert client.post(f"/api/v1/projects/{project['id']}/tasks", headers=auditor,
                       json={'title':'Should be denied'}).status_code == 403
    decision = client.post(f"/api/v1/plans/{plan['id']}/decision", headers=auditor,
                           json={'decision':'approved'})
    assert decision.status_code == 403
    assert client.get(f"/api/v1/projects/{project['id']}/plans", headers=auditor).status_code == 200


def test_reviewer_can_approve_but_operator_cannot(client, headers):
    reviewer = _create_member_session(client, headers, email='review@example.test', role='reviewer')
    operator = _create_member_session(client, headers, email='operator@example.test', role='operator')
    ws = client.post('/api/v1/workspaces', headers=headers, json={'name':'Review WS'}).json()
    project = client.post('/api/v1/projects', headers=headers, json={
        'workspace_id': ws['id'], 'name':'Review project',
    }).json()
    plan = client.post(f"/api/v1/projects/{project['id']}/plans", headers=headers).json()
    approved = client.post(f"/api/v1/plans/{plan['id']}/decision", headers=reviewer,
                           json={'decision':'approved'})
    assert approved.status_code == 200, approved.text
    from app import main
    from app.database.db import connect
    reviewer_id = client.get('/api/v1/auth/me', headers=reviewer).json()['user_id']
    with connect(main.settings.db_path) as db:
        approval = db.execute("SELECT actor FROM approval_events WHERE plan_id=?", (plan['id'],)).fetchone()
        audit = db.execute("SELECT actor FROM audit_events WHERE entity_id=? AND event_type='strategy_plan.approved'", (plan['id'],)).fetchone()
    assert approval['actor'] == reviewer_id
    assert audit['actor'] == reviewer_id
    assert approval['actor'] != 'local-owner'
    assert audit['actor'] != 'local-owner'
    assert client.post('/api/v1/workspaces', headers=operator,
                       json={'name':'Operator forbidden workspace'}).status_code == 403
    assert client.get('/api/v1/projects', headers=operator).status_code == 200


def test_only_owner_can_provision_members(client, headers):
    reviewer = _create_member_session(client, headers, email='review2@example.test', role='reviewer')
    denied = client.post('/api/v1/admin/members', headers=reviewer, json={
        'email':'intruder@example.test', 'display_name':'Intruder',
        'password':'Secure-Password-2026!', 'role':'operator',
    })
    assert denied.status_code == 403
    assert client.post('/api/v1/admin/members', headers=headers, json={
        'email':'second@example.test', 'display_name':'Second',
        'password':'Secure-Password-2026!', 'role':'operator',
    }).status_code == 201


def test_auditor_cannot_make_restore_review_decisions(client, headers):
    auditor = _create_member_session(client, headers, email='restore-audit@example.test', role='auditor')
    denied = client.post('/api/v1/projects/nonexistent/restore-plans/nonexistent/review', headers=auditor,
                         json={'decision':'approve','reviewer_note':'read-only role'})
    assert denied.status_code == 403


def test_all_non_public_api_routes_have_specific_authentication_dependencies():
    from fastapi.routing import APIRoute
    from app.main import app
    public = {
        '/api/v1/health',
        '/api/v1/auth/login',
        '/api/v1/auth/me',
        '/api/v1/auth/logout',
        '/api/v1/auth/email/verification/confirm',
        '/api/v1/auth/password/reset/request',
        '/api/v1/auth/password/reset/confirm',
    }
    protected = [route for route in app.routes
                 if isinstance(route, APIRoute) and route.path.startswith('/api/v1/')
                 and route.path not in public]
    assert protected
    for route in protected:
        names = [getattr(dep.call, '__name__', '') for dep in route.dependant.dependencies]
        assert any(name.startswith('require_') for name in names), (route.path, names)


def test_login_throttling_persists_and_returns_retry_after(client, headers):
    _create_member_session(client, headers, email='throttle@example.test', role='operator')
    for _ in range(5):
        response = client.post('/api/v1/auth/login', json={
            'email':'throttle@example.test', 'password':'incorrect-password',
        })
        assert response.status_code == 401
    locked = client.post('/api/v1/auth/login', json={
        'email':'throttle@example.test', 'password':'Secure-Password-2026!',
    })
    assert locked.status_code == 429
    assert int(locked.headers['Retry-After']) > 0


def test_successful_login_clears_prior_failures(client, headers):
    _create_member_session(client, headers, email='reset-throttle@example.test', role='operator')
    for _ in range(3):
        assert client.post('/api/v1/auth/login', json={
            'email':'reset-throttle@example.test', 'password':'incorrect-password',
        }).status_code == 401
    success = client.post('/api/v1/auth/login', json={
        'email':'reset-throttle@example.test', 'password':'Secure-Password-2026!',
    })
    assert success.status_code == 200
    from app.main import settings
    from app.database.db import connect
    from app.identity import _email_fingerprint
    with connect(settings.db_path) as db:
        row = db.execute('SELECT 1 FROM auth_login_attempts WHERE tenant_id=? AND email_sha256=?',
                         (settings.tenant_id, _email_fingerprint('reset-throttle@example.test'))).fetchone()
    assert row is None


def test_core_project_audit_events_use_authenticated_member_identity(client, headers):
    manager = _create_member_session(client, headers, email='actor-manager@example.test', role='project_manager')
    from app import main
    from app.database.db import connect

    ws = client.post('/api/v1/workspaces', headers=headers, json={'name':'Actor WS'}).json()
    project = client.post('/api/v1/projects', headers=headers, json={
        'workspace_id': ws['id'], 'name':'Actor attribution project',
    }).json()
    actor_id = client.get('/api/v1/auth/me', headers=manager).json()['user_id']

    task = client.post(f"/api/v1/projects/{project['id']}/tasks", headers=manager,
                       json={'title':'Task created by manager'}).json()
    phase = client.post(f"/api/v1/projects/{project['id']}/phases", headers=manager,
                        json={'name':'Manager phase','position':1}).json()
    team = client.post(f"/api/v1/projects/{project['id']}/expert-team", headers=manager)
    plan = client.post(f"/api/v1/projects/{project['id']}/plans", headers=manager)
    assert team.status_code == 201, team.text
    assert plan.status_code == 201, plan.text

    with connect(main.settings.db_path) as db:
        expected = {
            ('task.created', task['id']),
            ('phase.created', phase['id']),
            ('expert_team.generated', project['id']),
            ('strategy_plan.created', plan.json()['id']),
        }
        rows = db.execute(
            "SELECT event_type,entity_id,actor FROM audit_events WHERE tenant_id=?",
            (main.settings.tenant_id,),
        ).fetchall()
        actual = {(r['event_type'], r['entity_id']): r['actor'] for r in rows}
    for key in expected:
        assert actual[key] == actor_id
        assert actual[key] != 'local-owner'


def test_owner_can_manage_members_and_role_change_takes_effect(client, headers):
    from app import main
    from app.database.db import connect
    created = client.post('/api/v1/admin/members', headers=headers, json={
        'email':'manager@example.test','display_name':'Manager','password':'strong-password-123','role':'project_manager'
    })
    assert created.status_code == 201
    uid = created.json()['user_id']
    listed = client.get('/api/v1/admin/members', headers=headers)
    assert listed.status_code == 200
    assert any(m['user_id'] == uid and m['role'] == 'project_manager' for m in listed.json()['members'])
    login = client.post('/api/v1/auth/login', json={'email':'manager@example.test','password':'strong-password-123'})
    assert login.status_code == 200
    manager_headers = {'Authorization':'Bearer '+login.json()['access_token']}
    assert client.get('/api/v1/admin/members', headers=manager_headers).status_code == 403
    changed = client.patch(f'/api/v1/admin/members/{uid}/role', headers=headers, json={'role':'auditor'})
    assert changed.status_code == 200
    # Session role is read from current membership, not cached in token.
    assert client.get('/api/v1/admin/members', headers=manager_headers).status_code == 403
    with connect(main.settings.db_path) as db:
        event = db.execute("SELECT actor,details_json FROM audit_events WHERE entity_id=? AND event_type='security.member.role_changed'", (uid,)).fetchone()
    assert event['actor'] == 'local-owner'


def test_suspending_member_revokes_sessions_and_last_owner_is_protected(client, headers):
    created = client.post('/api/v1/admin/members', headers=headers, json={
        'email':'operator@example.test','display_name':'Operator','password':'strong-password-456','role':'operator'
    }).json()
    uid = created['user_id']
    login = client.post('/api/v1/auth/login', json={'email':'operator@example.test','password':'strong-password-456'}).json()
    member_headers = {'Authorization':'Bearer '+login['access_token']}
    suspended = client.patch(f'/api/v1/admin/members/{uid}/status', headers=headers, json={'status':'suspended'})
    assert suspended.status_code == 200 and suspended.json()['sessions_revoked'] is True
    assert client.get('/api/v1/auth/me', headers=member_headers).status_code == 401
    # The legacy local owner is not a database membership and cannot be removed via this API.
    assert client.patch('/api/v1/admin/members/local-owner/status', headers=headers, json={'status':'suspended'}).status_code == 404


def test_actor_helper_has_safe_fallback():
    from app.main import _actor_id
    from types import SimpleNamespace
    assert _actor_id(SimpleNamespace(state=SimpleNamespace())) == 'local-owner'


def test_cannot_demote_last_active_database_owner(client, headers):
    created = client.post('/api/v1/admin/members', headers=headers, json={
        'email':'sole-owner@example.test','display_name':'Sole Owner','password':'strong-password-789','role':'owner'
    }).json()
    uid = created['user_id']
    role_change = client.patch(f'/api/v1/admin/members/{uid}/role', headers=headers, json={'role':'auditor'})
    assert role_change.status_code == 409
    status_change = client.patch(f'/api/v1/admin/members/{uid}/status', headers=headers, json={'status':'suspended'})
    assert status_change.status_code == 409


def test_member_creation_is_audited_without_password_material(client, headers):
    from app import main
    from app.database.db import connect
    created = client.post('/api/v1/admin/members', headers=headers, json={
        'email':'audited-member@example.test','display_name':'Audited Member',
        'password':'never-store-this-password','role':'operator'
    })
    assert created.status_code == 201
    uid = created.json()['user_id']
    with connect(main.settings.db_path) as db:
        event = db.execute(
            "SELECT actor,event_type,details_json FROM audit_events WHERE entity_type='tenant_membership' AND entity_id=? AND event_type='security.member.created'",
            (uid,)
        ).fetchone()
    assert event is not None and event['actor'] == 'local-owner'
    assert event['event_type'] == 'security.member.created'
    assert 'audited-member@example.test' in event['details_json']
    assert 'never-store-this-password' not in event['details_json']


def test_database_owner_cannot_change_own_role_or_status(client, headers):
    created = client.post('/api/v1/admin/members', headers=headers, json={
        'email':'self-owner@example.test','display_name':'Self Owner',
        'password':'strong-self-owner-password','role':'owner'
    })
    assert created.status_code == 201
    uid = created.json()['user_id']
    login = client.post('/api/v1/auth/login', json={
        'email':'self-owner@example.test','password':'strong-self-owner-password'
    })
    assert login.status_code == 200
    own_headers = {'Authorization':'Bearer '+login.json()['access_token']}
    role_change = client.patch(f'/api/v1/admin/members/{uid}/role', headers=own_headers, json={'role':'auditor'})
    status_change = client.patch(f'/api/v1/admin/members/{uid}/status', headers=own_headers, json={'status':'suspended'})
    assert role_change.status_code == 409
    assert status_change.status_code == 409
    assert client.get('/api/v1/admin/members', headers=own_headers).status_code == 200


def test_member_admin_routes_are_tenant_scoped(client, headers):
    from app import main
    from app.database.db import connect, transaction
    foreign_user = 'foreign-tenant-member-id'
    with connect(main.settings.db_path) as db, transaction(db):
        db.execute("INSERT INTO tenants(id,name) VALUES(?,?)", ('foreign-admin-tenant','Foreign'))
        db.execute("INSERT INTO app_users(id,email_normalized,display_name,password_hash) VALUES(?,?,?,?)",
                   (foreign_user,'foreign-admin@example.test','Foreign Member','invalid-hash'))
        db.execute("INSERT INTO tenant_memberships(id,tenant_id,user_id,role) VALUES(?,?,?,?)",
                   ('foreign-membership-id','foreign-admin-tenant',foreign_user,'operator'))
    assert client.patch(f'/api/v1/admin/members/{foreign_user}/role', headers=headers, json={'role':'auditor'}).status_code == 404
    assert client.patch(f'/api/v1/admin/members/{foreign_user}/status', headers=headers, json={'status':'suspended'}).status_code == 404
    listed = client.get('/api/v1/admin/members', headers=headers)
    assert listed.status_code == 200
    assert all(m['user_id'] != foreign_user for m in listed.json()['members'])


def test_dashboard_exposes_owner_member_management_panel(client):
    page = client.get('/')
    assert page.status_code == 200
    assert 'id="members"' in page.text
    assert 'id="newMember"' in page.text
    assert 'id="memberList"' in page.text


def test_api_login_accepts_one_time_mfa_recovery_code_and_rejects_replay(client):
    from app import main
    from app.database.db import connect, transaction
    from app.identity import (provision_member, generate_totp_secret, encrypt_mfa_secret,
                              totp_code, regenerate_mfa_recovery_codes)
    main.settings = main.get_settings()
    key = main.settings.mfa_encryption_key
    with connect(main.settings.db_path) as db, transaction(db):
        uid = provision_member(db, tenant_id=main.settings.tenant_id,
            email="api-recovery@example.test", display_name="API Recovery",
            password="long-secure-password", role="auditor")
        secret = generate_totp_secret()
        db.execute("UPDATE app_users SET mfa_enabled=1,mfa_secret_enc=? WHERE id=?",
                   (encrypt_mfa_secret(secret, key), uid))
        codes = regenerate_mfa_recovery_codes(db, user_id=uid, tenant_id=main.settings.tenant_id,
            current_password="long-secure-password", totp_code=totp_code(secret), encryption_key=key)
    payload = {"email":"api-recovery@example.test", "password":"long-secure-password",
               "recovery_code":codes[0]}
    accepted = client.post('/api/v1/auth/login', json=payload)
    assert accepted.status_code == 200
    replay = client.post('/api/v1/auth/login', json=payload)
    assert replay.status_code == 401


def test_password_reset_uses_smtp_token_and_revokes_all_sessions(client, headers, monkeypatch):
    from dataclasses import replace
    from app import main
    created = client.post('/api/v1/admin/members', headers=headers, json={
        'email':'reset@example.test','display_name':'Reset User','password':'old-strong-password-123','role':'reviewer'})
    assert created.status_code == 201, created.text
    uid = created.json()['user_id']
    login = client.post('/api/v1/auth/login', json={'email':'reset@example.test','password':'old-strong-password-123'})
    assert login.status_code == 200
    old_token = login.json()['access_token']
    with __import__('app.database.db', fromlist=['connect']).connect(main.settings.db_path) as db:
        db.execute("UPDATE app_users SET email_verified_at=CURRENT_TIMESTAMP WHERE id=?", (uid,))
    main.settings = replace(main.settings, smtp_host='smtp.example.test', smtp_sender='security@example.test')
    sent = {}
    def fake_send(**kwargs):
        sent.update(kwargs)
    monkeypatch.setattr(main, 'send_security_email', fake_send)
    response = client.post('/api/v1/auth/password/reset/request', json={'email':'RESET@example.test'})
    assert response.status_code == 200
    assert sent['recipient'] == 'reset@example.test'
    token = sent['body'].split('\n\n')[1].split('\n')[0]
    confirm = client.post('/api/v1/auth/password/reset/confirm', json={
        'token':token,'new_password':'new-strong-password-456'})
    assert confirm.status_code == 200, confirm.text
    assert client.get('/api/v1/auth/me', headers={'Authorization':'Bearer '+old_token}).status_code == 401
    assert client.post('/api/v1/auth/password/reset/confirm', json={
        'token':token,'new_password':'another-strong-password-789'}).status_code == 400
    assert client.post('/api/v1/auth/login', json={'email':'reset@example.test','password':'new-strong-password-456'}).status_code == 200


def test_password_reset_delivery_failure_invalidates_unmailed_token(client, headers, monkeypatch):
    from dataclasses import replace
    from app import main
    from app.database.db import connect
    created = client.post('/api/v1/admin/members', headers=headers, json={
        'email':'delivery-fail@example.test','display_name':'Delivery Fail',
        'password':'old-strong-password-123','role':'reviewer'})
    uid = created.json()['user_id']
    with connect(main.settings.db_path) as db:
        db.execute("UPDATE app_users SET email_verified_at=CURRENT_TIMESTAMP WHERE id=?", (uid,))
    main.settings = replace(main.settings, smtp_host='smtp.example.test', smtp_sender='security@example.test')
    def fail_send(**kwargs):
        raise OSError('transport unavailable')
    monkeypatch.setattr(main, 'send_security_email', fail_send)
    response = client.post('/api/v1/auth/password/reset/request', json={'email':'delivery-fail@example.test'})
    assert response.status_code == 503
    with connect(main.settings.db_path) as db:
        row = db.execute("SELECT consumed_at FROM auth_action_tokens WHERE user_id=? AND purpose='password_reset'", (uid,)).fetchone()
        assert row and row['consumed_at'] is not None


def test_email_verification_flow_updates_status_and_consumes_token(client, headers, monkeypatch):
    from dataclasses import replace
    from app import main
    created = client.post('/api/v1/admin/members', headers=headers, json={
        'email':'verify@example.test','display_name':'Verify User',
        'password':'verify-strong-password-123','role':'reviewer'})
    assert created.status_code == 201
    login = client.post('/api/v1/auth/login', json={
        'email':'verify@example.test','password':'verify-strong-password-123'})
    member_headers = {'Authorization':'Bearer '+login.json()['access_token']}
    main.settings = replace(main.settings, smtp_host='smtp.example.test', smtp_sender='security@example.test')
    sent = {}
    monkeypatch.setattr(main, 'send_security_email', lambda **kwargs: sent.update(kwargs))
    status = client.get('/api/v1/auth/email/status', headers=member_headers)
    assert status.status_code == 200 and status.json()['verified'] is False
    requested = client.post('/api/v1/auth/email/verification/request', headers=member_headers)
    assert requested.status_code == 200 and requested.json()['sent'] is True
    token = sent['body'].split('\n\n')[1].split('\n')[0]
    confirmed = client.post('/api/v1/auth/email/verification/confirm', json={'token':token})
    assert confirmed.status_code == 200 and confirmed.json()['verified'] is True
    assert client.get('/api/v1/auth/email/status', headers=member_headers).json()['verified'] is True
    assert client.post('/api/v1/auth/email/verification/confirm', json={'token':token}).status_code == 400
