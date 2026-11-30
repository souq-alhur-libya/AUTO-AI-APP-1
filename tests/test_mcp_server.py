import io
import json
from pathlib import Path

from app.mcp_server import dispatch, serve, dashboard_summary
from app.config import Settings
from app.database.migrate import migrate


def _settings(tmp_path: Path):
    return Settings(owner_token="", db_path=tmp_path / "mcp.sqlite3", tenant_id="tenant-a")


def test_mcp_initialize_and_tool_catalog():
    init = dispatch({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init["result"]["protocolVersion"] == "2025-03-26"
    listed = dispatch({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert {x["name"] for x in listed["result"]["tools"]} == {"get_dashboard_summary", "get_health_diagnostics", "list_projects", "list_project_tasks", "list_project_activity", "list_project_reports", "get_plan_action_governance", "get_governance_audit_chain_status"}


def test_mcp_dashboard_is_tenant_scoped_and_read_only(tmp_path):
    settings = _settings(tmp_path)
    migrate(settings.db_path, settings.tenant_id)
    before = dashboard_summary(settings)
    response = dispatch({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_dashboard_summary", "arguments": {}}}, settings)
    payload = json.loads(response["result"]["content"][0]["text"])
    assert payload["tenant_scope"] == "configured_tenant"
    assert payload["projects"]["active"] == before["projects"]["active"]
    assert "description" not in json.dumps(payload)


def test_mcp_rejects_arguments_and_unknown_tool():
    bad_args = dispatch({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "get_dashboard_summary", "arguments": {"tenant_id": "other"}}})
    assert bad_args["result"]["isError"] is True
    unknown = dispatch({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "execute_shell", "arguments": {}}})
    assert unknown["result"]["isError"] is True


def test_stdio_server_emits_jsonrpc_and_ignores_notification(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    monkeypatch.setattr("app.mcp_server.get_settings", lambda: settings)
    source = io.StringIO(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n" + json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}) + "\n")
    output = io.StringIO()
    serve(source, output)
    lines = output.getvalue().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["id"] == 7


def test_mcp_project_and_task_lists_are_scoped_and_minimal(tmp_path):
    settings = _settings(tmp_path)
    migrate(settings.db_path, settings.tenant_id)
    with __import__("app.database.db", fromlist=["connect"]).connect(settings.db_path) as db:
        db.execute("INSERT INTO workspaces(id,tenant_id,name) VALUES('ws-a','tenant-a','Workspace A')")
        db.execute("INSERT INTO projects(id,tenant_id,workspace_id,name,description) VALUES('p-a','tenant-a','ws-a','Project A','PRIVATE DESCRIPTION')")
        db.execute("INSERT INTO tenants(id,name) VALUES('tenant-b','Tenant B')")
        db.execute("INSERT INTO workspaces(id,tenant_id,name) VALUES('ws-b','tenant-b','Workspace B')")
        db.execute("INSERT INTO projects(id,tenant_id,workspace_id,name) VALUES('p-b','tenant-b','ws-b','Secret Project')")
        db.execute("INSERT INTO tasks(id,tenant_id,project_id,title,details) VALUES('t-a','tenant-a','p-a','Task A','PRIVATE TASK DETAILS')")
        db.execute("INSERT INTO tasks(id,tenant_id,project_id,title) VALUES('t-b','tenant-b','p-b','Secret Task')")
    projects = dispatch({"jsonrpc":"2.0","id":10,"method":"tools/call","params":{"name":"list_projects","arguments":{"limit":10}}}, settings)
    payload = json.loads(projects["result"]["content"][0]["text"])
    assert [p["id"] for p in payload["projects"]] == ["p-a"]
    assert "PRIVATE DESCRIPTION" not in json.dumps(payload)
    tasks = dispatch({"jsonrpc":"2.0","id":11,"method":"tools/call","params":{"name":"list_project_tasks","arguments":{"project_id":"p-a"}}}, settings)
    task_payload = json.loads(tasks["result"]["content"][0]["text"])
    assert [x["id"] for x in task_payload["tasks"]] == ["t-a"]
    assert "PRIVATE TASK DETAILS" not in json.dumps(task_payload)
    foreign = dispatch({"jsonrpc":"2.0","id":12,"method":"tools/call","params":{"name":"list_project_tasks","arguments":{"project_id":"p-b"}}}, settings)
    assert json.loads(foreign["result"]["content"][0]["text"])["tasks"] == []


def test_mcp_rejects_tenant_override_and_unbounded_limits():
    response = dispatch({"jsonrpc":"2.0","id":13,"method":"tools/call","params":{"name":"list_projects","arguments":{"tenant_id":"tenant-b"}}})
    assert response["result"]["isError"] is True
    response = dispatch({"jsonrpc":"2.0","id":14,"method":"tools/call","params":{"name":"list_projects","arguments":{"limit":1000}}})
    assert response["result"]["isError"] is True


def test_mcp_activity_and_reports_are_tenant_scoped_and_minimal(tmp_path):
    from app.database.db import connect
    settings = _settings(tmp_path)
    migrate(settings.db_path, settings.tenant_id)
    with connect(settings.db_path) as db:
        db.execute("INSERT INTO workspaces(id,tenant_id,name) VALUES('ws-a','tenant-a','Workspace A')")
        db.execute("INSERT INTO projects(id,tenant_id,workspace_id,name) VALUES('p-a','tenant-a','ws-a','Project A')")
        db.execute("INSERT INTO tenants(id,name) VALUES('tenant-b','Tenant B')")
        db.execute("INSERT INTO workspaces(id,tenant_id,name) VALUES('ws-b','tenant-b','Workspace B')")
        db.execute("INSERT INTO projects(id,tenant_id,workspace_id,name) VALUES('p-b','tenant-b','ws-b','Project B')")
        db.execute("INSERT INTO tasks(id,tenant_id,project_id,title) VALUES('t-a','tenant-a','p-a','Task A')")
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",
                   ('tenant-a','private-actor','task.updated','task','t-a','{"secret":"DO NOT LEAK"}'))
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",
                   ('tenant-b','other-actor','project.secret','project','p-b','{"secret":"FOREIGN SECRET"}'))
        db.execute("INSERT INTO progress_reports(id,tenant_id,project_id,title,source_label,content_sha256,character_count,raw_text) VALUES(?,?,?,?,?,?,?,?)",
                   ('r-a','tenant-a','p-a','Weekly report','upload','abc123',30,'PRIVATE RAW REPORT TEXT'))
        db.execute("INSERT INTO progress_report_findings(id,tenant_id,report_id,line_content,reported_status,confidence) VALUES(?,?,?,?,?,?)",
                   ('f-a','tenant-a','r-a','PRIVATE FINDING CONTENT','reported_completed','low'))
        db.execute("INSERT INTO progress_reports(id,tenant_id,project_id,title,source_label,content_sha256,character_count,raw_text) VALUES(?,?,?,?,?,?,?,?)",
                   ('r-b','tenant-b','p-b','Foreign report','upload','def456',20,'FOREIGN RAW TEXT'))

    def call(name, args, req_id):
        return dispatch({"jsonrpc":"2.0","id":req_id,"method":"tools/call","params":{"name":name,"arguments":args}}, settings)

    activity = json.loads(call('list_project_activity', {'project_id':'p-a'}, 21)['result']['content'][0]['text'])
    assert [x['event_type'] for x in activity['activity']] == ['task.updated']
    assert 'actor' not in json.dumps(activity)
    assert 'DO NOT LEAK' not in json.dumps(activity)
    assert 'FOREIGN SECRET' not in json.dumps(activity)

    reports = json.loads(call('list_project_reports', {'project_id':'p-a'}, 22)['result']['content'][0]['text'])
    assert [x['id'] for x in reports['reports']] == ['r-a']
    assert reports['reports'][0]['findings_count'] == 1
    serialized = json.dumps(reports)
    assert 'PRIVATE RAW REPORT TEXT' not in serialized
    assert 'PRIVATE FINDING CONTENT' not in serialized
    assert 'FOREIGN RAW TEXT' not in serialized

    missing = json.loads(call('list_project_reports', {'project_id':'p-b'}, 23)['result']['content'][0]['text'])
    assert missing['reports'] == []


def test_mcp_activity_and_report_tools_reject_invalid_arguments(tmp_path):
    settings = _settings(tmp_path)
    for name in ('list_project_activity', 'list_project_reports'):
        for args in ({}, {'project_id':'p','tenant_id':'tenant-b'}, {'project_id':'p','limit':0}, {'project_id':'p','limit':101}):
            response = dispatch({'jsonrpc':'2.0','id':30,'method':'tools/call','params':{'name':name,'arguments':args}}, settings)
            assert response['result']['isError'] is True


def test_mcp_new_tool_catalog_is_read_only():
    response = dispatch({'jsonrpc':'2.0','id':31,'method':'tools/list'})
    tools = {item['name']: item for item in response['result']['tools']}
    assert {'list_project_activity','list_project_reports'} <= set(tools)
    for name in ('list_project_activity','list_project_reports'):
        assert tools[name]['annotations']['readOnlyHint'] is True
        assert tools[name]['annotations']['destructiveHint'] is False


def test_mcp_plan_governance_is_read_only_scoped_and_hides_private_fields(tmp_path):
    from app.database.db import connect
    import hashlib
    settings = _settings(tmp_path)
    migrate(settings.db_path, settings.tenant_id)
    action = {"sequence": 1, "kind": "review_task", "task_id": "t-a", "title": "Review task", "priority": 2, "acceptance": "private acceptance details"}
    plan_json = json.dumps({"project_id": "p-a", "actions": [action], "execution_policy": "human_approval_required"}, ensure_ascii=False)
    canonical = json.dumps(json.loads(plan_json), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    action_key = hashlib.sha256(json.dumps(action, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    with connect(settings.db_path) as db:
        db.execute("INSERT INTO workspaces(id,tenant_id,name) VALUES('ws-a','tenant-a','Workspace A')")
        db.execute("INSERT INTO projects(id,tenant_id,workspace_id,name) VALUES('p-a','tenant-a','ws-a','Project A')")
        db.execute("INSERT INTO tenants(id,name) VALUES('tenant-b','Tenant B')")
        db.execute("INSERT INTO workspaces(id,tenant_id,name) VALUES('ws-b','tenant-b','Workspace B')")
        db.execute("INSERT INTO projects(id,tenant_id,workspace_id,name) VALUES('p-b','tenant-b','ws-b','Project B')")
        db.execute("INSERT INTO strategy_plans(id,tenant_id,project_id,plan_version,title,plan_json,status) VALUES(?,?,?,?,?,?,?)", ('plan-a','tenant-a','p-a',1,'Plan',plan_json,'approved'))
        db.execute("INSERT INTO strategy_plans(id,tenant_id,project_id,plan_version,title,plan_json,status) VALUES(?,?,?,?,?,?,?)", ('plan-b','tenant-b','p-b',1,'Foreign Plan','{}','approved'))
        db.execute("INSERT INTO plan_action_approvals(id,tenant_id,project_id,plan_id,action_key,action_index,decision,actor,comment,plan_sha256,expires_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)", ('approval-a','tenant-a','p-a','plan-a',action_key,0,'approved','PRIVATE ACTOR','PRIVATE COMMENT',digest,'2999-01-01T00:00:00+00:00'))
        db.execute("INSERT INTO plan_action_dispatch_intents(id,tenant_id,project_id,plan_id,action_key,action_index,idempotency_key,status,requested_by,plan_sha256) VALUES(?,?,?,?,?,?,?,?,?,?)", ('intent-a','tenant-a','p-a','plan-a',action_key,0,'PRIVATE IDEMPOTENCY','ready','PRIVATE REQUESTER',digest))
    def call(args, req_id):
        return dispatch({'jsonrpc':'2.0','id':req_id,'method':'tools/call','params':{'name':'get_plan_action_governance','arguments':args}}, settings)
    response = call({'plan_id':'plan-a'}, 71)
    payload = json.loads(response['result']['content'][0]['text'])
    assert payload['actions'][0]['approval_state'] == 'approved_current'
    assert payload['actions'][0]['dispatch_intent_state'] == 'ready'
    assert payload['read_only'] is True and payload['execution_started'] is False
    serialized = json.dumps(payload)
    for private in ('PRIVATE ACTOR','PRIVATE COMMENT','PRIVATE IDEMPOTENCY','PRIVATE REQUESTER','private acceptance details'):
        assert private not in serialized
    foreign = json.loads(call({'plan_id':'plan-b'}, 72)['result']['content'][0]['text'])
    assert foreign['found'] is False and foreign['actions'] == []
    invalid = call({'plan_id':'plan-a','tenant_id':'tenant-b'}, 73)
    assert invalid['result']['isError'] is True

def test_mcp_governance_tool_is_annotated_read_only():
    response = dispatch({'jsonrpc':'2.0','id':74,'method':'tools/list'})
    tool = next(x for x in response['result']['tools'] if x['name']=='get_plan_action_governance')
    assert tool['annotations']['readOnlyHint'] is True
    assert tool['annotations']['destructiveHint'] is False


def test_mcp_governance_chain_verification_is_read_only_and_hides_payload(tmp_path):
    from app.database.db import connect
    settings = _settings(tmp_path)
    migrate(settings.db_path, settings.tenant_id)
    # Seed a valid chain entry using the same canonical hash construction as the API.
    import hashlib
    payload = json.dumps({"actor_id": "PRIVATE ACTOR", "comment": "PRIVATE COMMENT"}, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    previous = "0" * 64
    material = "\n".join((settings.tenant_id, "plan.approved", "plan-secret", payload, previous))
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()
    with connect(settings.db_path) as db:
        db.execute("INSERT INTO governance_audit_chain(tenant_id,event_type,entity_id,payload_json,previous_hash,event_hash) VALUES(?,?,?,?,?,?)", (settings.tenant_id, "plan.approved", "plan-secret", payload, previous, digest))
        db.execute("INSERT INTO tenants(id,name) VALUES('tenant-b','Tenant B')")
        db.execute("INSERT INTO governance_audit_chain(tenant_id,event_type,entity_id,payload_json,previous_hash,event_hash) VALUES(?,?,?,?,?,?)", ('tenant-b','secret.event','foreign-id','{}','0'*64,'f'*64))
    def call():
        return dispatch({"jsonrpc":"2.0","id":90,"method":"tools/call","params":{"name":"get_governance_audit_chain_status","arguments":{}}}, settings)
    response = call()
    body = json.loads(response["result"]["content"][0]["text"])
    assert body["valid"] is True and body["checked_events"] == 1
    assert "PRIVATE ACTOR" not in json.dumps(body) and "PRIVATE COMMENT" not in json.dumps(body)
    assert "plan-secret" not in json.dumps(body)
    with connect(settings.db_path) as db:
        db.execute("UPDATE governance_audit_chain SET payload_json='{}' WHERE tenant_id=?", (settings.tenant_id,))
    broken = json.loads(call()["result"]["content"][0]["text"])
    assert broken["valid"] is False and broken["broken_at"] == 1 and broken["checked_events"] == 0
    assert broken["read_only"] is True


def test_mcp_governance_chain_tool_rejects_arguments_and_is_annotated():
    catalog = dispatch({"jsonrpc":"2.0","id":91,"method":"tools/list"})["result"]["tools"]
    tool = next(item for item in catalog if item["name"] == "get_governance_audit_chain_status")
    assert tool["annotations"]["readOnlyHint"] is True
    assert tool["annotations"]["destructiveHint"] is False
    bad = dispatch({"jsonrpc":"2.0","id":92,"method":"tools/call","params":{"name":"get_governance_audit_chain_status","arguments":{"tenant_id":"tenant-b"}}})
    assert bad["result"]["isError"] is True
