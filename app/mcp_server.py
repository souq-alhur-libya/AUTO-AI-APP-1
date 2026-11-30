"""Read-only MCP stdio server for AUTO AI APP.

This first MCP bridge intentionally exposes only tenant-scoped diagnostics and
aggregates. It does not expose arbitrary SQL, shell, file access, or write tools.
"""
from __future__ import annotations

import json
import sys
import hashlib
from datetime import datetime, timezone
from typing import Any

from app.config import get_settings
from app.database.db import connect
from app.database.migrate import migrate
from app.health import collect_diagnostics

PROTOCOL_VERSION = "2025-03-26"
SERVER_INFO = {"name": "auto-ai-app", "version": "4.16.0-dev"}
TOOLS = [
    {
        "name": "get_dashboard_summary",
        "description": "Read a tenant-scoped summary of projects, tasks, executions and worker state. No project descriptions or secrets are returned.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "get_health_diagnostics",
        "description": "Read local service health diagnostics for the configured tenant. Sensitive values are excluded.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "list_projects",
        "description": "List basic project metadata for the configured tenant. Descriptions and private notes are excluded.",
        "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 100}}, "additionalProperties": False},
    },
    {
        "name": "list_project_tasks",
        "description": "List basic task metadata for one project in the configured tenant. Task details are excluded.",
        "inputSchema": {"type": "object", "properties": {"project_id": {"type": "string", "minLength": 1, "maxLength": 128}, "limit": {"type": "integer", "minimum": 1, "maximum": 100}}, "required": ["project_id"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "list_project_activity",
        "description": "List a project's tenant-scoped activity timeline. Actor identities and private event details are excluded.",
        "inputSchema": {"type": "object", "properties": {"project_id": {"type": "string", "minLength": 1, "maxLength": 128}, "limit": {"type": "integer", "minimum": 1, "maximum": 100}}, "required": ["project_id"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "list_project_reports",
        "description": "List safe metadata for progress reports imported into a project. Raw report text and finding contents are excluded.",
        "inputSchema": {"type": "object", "properties": {"project_id": {"type": "string", "minLength": 1, "maxLength": 128}, "limit": {"type": "integer", "minimum": 1, "maximum": 100}}, "required": ["project_id"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "get_governance_audit_chain_status",
        "description": "Verify the configured tenant's governance hash chain and return integrity status only. Event payloads, actor identities, and private details are never returned; this detects content edits or broken links but cannot prove that privileged deletion never occurred.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "get_plan_action_governance",
        "description": "Read plan action approval freshness and internal handoff-intent status for a plan in the configured tenant. Never approves, submits, cancels, or executes actions; actor identities, comments, and idempotency keys are excluded.",
        "inputSchema": {"type": "object", "properties": {"plan_id": {"type": "string", "minLength": 1, "maxLength": 128}}, "required": ["plan_id"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
]


def dashboard_summary(settings=None) -> dict[str, Any]:
    settings = settings or get_settings()
    migrate(settings.db_path, settings.tenant_id)
    tenant_id = settings.tenant_id
    with connect(settings.db_path) as db:
        projects = int(db.execute("SELECT COUNT(*) FROM projects WHERE tenant_id=? AND status='active'", (tenant_id,)).fetchone()[0])
        task_counts = {"pending": 0, "in_progress": 0, "blocked": 0, "completed": 0, "cancelled": 0}
        for row in db.execute("SELECT status,COUNT(*) AS n FROM tasks WHERE tenant_id=? GROUP BY status", (tenant_id,)):
            if row["status"] in task_counts:
                task_counts[row["status"]] = int(row["n"])
        job_counts = {"queued": 0, "running": 0, "succeeded": 0, "failed": 0, "cancelled": 0}
        for row in db.execute("SELECT status,COUNT(*) AS n FROM execution_jobs WHERE tenant_id=? GROUP BY status", (tenant_id,)):
            if row["status"] in job_counts:
                job_counts[row["status"]] = int(row["n"])
    return {"tenant_scope": "configured_tenant", "projects": {"active": projects}, "tasks": task_counts, "executions": job_counts}


def health_diagnostics(settings=None) -> dict[str, Any]:
    settings = settings or get_settings()
    migrate(settings.db_path, settings.tenant_id)
    return collect_diagnostics(settings.db_path, settings.tenant_id, worker_running=False, worker_status={"state": "mcp_standalone"})


def list_projects(limit: int = 50, settings=None) -> dict[str, Any]:
    settings = settings or get_settings()
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer between 1 and 100")
    migrate(settings.db_path, settings.tenant_id)
    with connect(settings.db_path) as db:
        rows = db.execute(
            "SELECT id,name,status,workspace_id,created_at FROM projects WHERE tenant_id=? ORDER BY created_at DESC,id LIMIT ?",
            (settings.tenant_id, limit),
        ).fetchall()
    return {"tenant_scope": "configured_tenant", "projects": [dict(row) for row in rows]}


def list_project_tasks(project_id: str, limit: int = 50, settings=None) -> dict[str, Any]:
    settings = settings or get_settings()
    if not isinstance(project_id, str) or not project_id.strip() or len(project_id) > 128:
        raise ValueError("project_id is invalid")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer between 1 and 100")
    migrate(settings.db_path, settings.tenant_id)
    with connect(settings.db_path) as db:
        project = db.execute("SELECT id FROM projects WHERE id=? AND tenant_id=?", (project_id, settings.tenant_id)).fetchone()
        if project is None:
            return {"tenant_scope": "configured_tenant", "project_id": project_id, "tasks": []}
        rows = db.execute(
            "SELECT id,title,status,priority,created_at,updated_at FROM tasks WHERE project_id=? AND tenant_id=? ORDER BY created_at DESC,id LIMIT ?",
            (project_id, settings.tenant_id, limit),
        ).fetchall()
    return {"tenant_scope": "configured_tenant", "project_id": project_id, "tasks": [dict(row) for row in rows]}



def _validate_project_query(project_id: str, limit: int) -> None:
    if not isinstance(project_id, str) or not project_id.strip() or len(project_id) > 128:
        raise ValueError("project_id is invalid")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer between 1 and 100")


def list_project_activity(project_id: str, limit: int = 50, settings=None) -> dict[str, Any]:
    """Return minimal event metadata; never expose actor or details_json."""
    settings = settings or get_settings()
    _validate_project_query(project_id, limit)
    migrate(settings.db_path, settings.tenant_id)
    with connect(settings.db_path) as db:
        exists = db.execute("SELECT 1 FROM projects WHERE id=? AND tenant_id=?", (project_id, settings.tenant_id)).fetchone()
        if exists is None:
            return {"tenant_scope": "configured_tenant", "project_id": project_id, "activity": []}
        rows = db.execute("""SELECT id,event_type,entity_type,entity_id,created_at
            FROM audit_events WHERE tenant_id=? AND (
              (entity_type='project' AND entity_id=?) OR
              entity_id IN (SELECT id FROM tasks WHERE project_id=? AND tenant_id=?) OR
              entity_id IN (SELECT id FROM project_phases WHERE project_id=? AND tenant_id=?) OR
              entity_id IN (SELECT id FROM strategy_plans WHERE project_id=? AND tenant_id=?) OR
              entity_id IN (SELECT id FROM execution_jobs WHERE project_id=? AND tenant_id=?) OR
              entity_id IN (SELECT id FROM progress_reports WHERE project_id=? AND tenant_id=?)
            ) ORDER BY created_at DESC,id DESC LIMIT ?""",
            (settings.tenant_id, project_id, project_id, settings.tenant_id, project_id, settings.tenant_id,
             project_id, settings.tenant_id, project_id, settings.tenant_id, project_id, settings.tenant_id, limit)).fetchall()
    return {"tenant_scope": "configured_tenant", "project_id": project_id, "activity": [dict(row) for row in rows]}


def list_project_reports(project_id: str, limit: int = 50, settings=None) -> dict[str, Any]:
    """Return report metadata only; omit raw text and individual finding content."""
    settings = settings or get_settings()
    _validate_project_query(project_id, limit)
    migrate(settings.db_path, settings.tenant_id)
    with connect(settings.db_path) as db:
        exists = db.execute("SELECT 1 FROM projects WHERE id=? AND tenant_id=?", (project_id, settings.tenant_id)).fetchone()
        if exists is None:
            return {"tenant_scope": "configured_tenant", "project_id": project_id, "reports": []}
        rows = db.execute("""SELECT r.id,r.title,r.source_label,r.content_sha256,r.character_count,r.imported_at,
            COUNT(f.id) AS findings_count
            FROM progress_reports r LEFT JOIN progress_report_findings f
              ON f.report_id=r.id AND f.tenant_id=r.tenant_id
            WHERE r.project_id=? AND r.tenant_id=?
            GROUP BY r.id,r.title,r.source_label,r.content_sha256,r.character_count,r.imported_at
            ORDER BY r.imported_at DESC,r.id LIMIT ?""",
            (project_id, settings.tenant_id, limit)).fetchall()
    return {"tenant_scope": "configured_tenant", "project_id": project_id, "reports": [dict(row) for row in rows]}


def get_governance_audit_chain_status(settings=None) -> dict[str, Any]:
    """Verify hash links without exposing event payloads or actor metadata."""
    settings = settings or get_settings()
    migrate(settings.db_path, settings.tenant_id)
    with connect(settings.db_path) as db:
        rows = db.execute(
            "SELECT id,event_type,entity_id,payload_json,previous_hash,event_hash "
            "FROM governance_audit_chain WHERE tenant_id=? ORDER BY id",
            (settings.tenant_id,),
        ).fetchall()
    previous = "0" * 64
    for sequence, row in enumerate(rows, start=1):
        material = "\n".join((settings.tenant_id, row["event_type"], row["entity_id"], row["payload_json"], previous))
        expected = hashlib.sha256(material.encode("utf-8")).hexdigest()
        if row["previous_hash"] != previous or row["event_hash"] != expected:
            return {
                "tenant_scope": "configured_tenant", "valid": False,
                "checked_events": sequence - 1, "broken_at": sequence,
                "event_id": int(row["id"]), "read_only": True,
                "limitation": "Detects edits and broken links; cannot prove privileged deletion did not occur.",
            }
        previous = row["event_hash"]
    return {
        "tenant_scope": "configured_tenant", "valid": True,
        "checked_events": len(rows), "head_hash": previous,
        "read_only": True,
        "limitation": "Detects edits and broken links; cannot prove privileged deletion did not occur.",
    }


def get_plan_action_governance(plan_id: str, settings=None) -> dict[str, Any]:
    """Expose minimal approval state; never expose actors, comments, or dispatch keys."""
    settings = settings or get_settings()
    if not isinstance(plan_id, str) or not plan_id.strip() or len(plan_id) > 128:
        raise ValueError("plan_id is invalid")
    migrate(settings.db_path, settings.tenant_id)
    with connect(settings.db_path) as db:
        plan = db.execute("SELECT id,project_id,plan_version,status,plan_json,created_at FROM strategy_plans WHERE id=? AND tenant_id=?", (plan_id, settings.tenant_id)).fetchone()
        if plan is None:
            return {"tenant_scope": "configured_tenant", "plan_id": plan_id, "found": False, "actions": []}
        parsed = json.loads(plan["plan_json"])
        canonical = json.dumps(parsed, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        actions = parsed.get("actions", [])
        approval_rows = db.execute("SELECT action_key,action_index,decision,plan_sha256,expires_at FROM plan_action_approvals WHERE tenant_id=? AND plan_id=?", (settings.tenant_id, plan_id)).fetchall()
        approvals = {row["action_key"]: row for row in approval_rows}
        intent_rows = db.execute("SELECT action_key,status,plan_sha256,invalidated_at FROM plan_action_dispatch_intents WHERE tenant_id=? AND plan_id=?", (settings.tenant_id, plan_id)).fetchall()
        intents = {row["action_key"]: row for row in intent_rows}
    now = datetime.now(timezone.utc)
    safe_actions = []
    for index, action in enumerate(actions):
        action_key = hashlib.sha256(json.dumps(action, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
        approval = approvals.get(action_key)
        intent = intents.get(action_key)
        expiry = approval["expires_at"] if approval else None
        expired = True
        if expiry:
            try:
                parsed_expiry = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
                if parsed_expiry.tzinfo is None:
                    parsed_expiry = parsed_expiry.replace(tzinfo=timezone.utc)
                expired = parsed_expiry <= now
            except ValueError:
                expired = True
        digest_matches = bool(approval and approval["plan_sha256"] == digest)
        if plan["status"] != "approved":
            approval_state = "parent_plan_not_approved"
        elif not approval:
            approval_state = "not_reviewed"
        elif not digest_matches:
            approval_state = "stale_plan_digest"
        elif approval["decision"] != "approved":
            approval_state = "rejected"
        elif expired:
            approval_state = "expired"
        else:
            approval_state = "approved_current"
        intent_state = None
        if intent:
            intent_state = "invalidated" if intent["invalidated_at"] else intent["status"]
            if intent["plan_sha256"] != digest:
                intent_state = "stale_plan_digest"
        safe_actions.append({
            "action_index": index,
            "kind": str(action.get("kind", "unknown"))[:80] if isinstance(action, dict) else "unknown",
            "title": str(action.get("title", ""))[:240] if isinstance(action, dict) else "",
            "approval_state": approval_state,
            "approval_expires_at": expiry,
            "dispatch_intent_state": intent_state,
        })
    return {"tenant_scope": "configured_tenant", "plan_id": plan_id, "found": True,
            "project_id": plan["project_id"], "plan_version": plan["plan_version"],
            "plan_status": plan["status"], "plan_sha256": digest, "actions": safe_actions,
            "execution_started": False, "read_only": True}

def dispatch(message: dict[str, Any], settings=None) -> dict[str, Any] | None:
    method = message.get("method")
    request_id = message.get("id")
    if method == "notifications/initialized" or method == "notifications/cancelled":
        return None
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": request_id, "result": {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
            "instructions": "Read-only local MCP bridge. Tools are limited to the configured tenant and cannot modify data.",
        }}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": request_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = message.get("params") or {}
        name = params.get("name")
        arguments = params.get("arguments") or {}
        try:
            if name in {"get_dashboard_summary", "get_health_diagnostics"} and arguments:
                raise ValueError("This tool accepts no arguments.")
            if name == "get_dashboard_summary":
                payload = dashboard_summary(settings)
            elif name == "get_health_diagnostics":
                payload = health_diagnostics(settings)
            elif name == "list_projects":
                if set(arguments) - {"limit"}:
                    raise ValueError("Unsupported arguments.")
                payload = list_projects(arguments.get("limit", 50), settings)
            elif name == "list_project_tasks":
                if set(arguments) - {"project_id", "limit"} or "project_id" not in arguments:
                    raise ValueError("project_id is required; unsupported arguments are rejected.")
                payload = list_project_tasks(arguments["project_id"], arguments.get("limit", 50), settings)
            elif name == "list_project_activity":
                if set(arguments) - {"project_id", "limit"} or "project_id" not in arguments:
                    raise ValueError("project_id is required; unsupported arguments are rejected.")
                payload = list_project_activity(arguments["project_id"], arguments.get("limit", 50), settings)
            elif name == "list_project_reports":
                if set(arguments) - {"project_id", "limit"} or "project_id" not in arguments:
                    raise ValueError("project_id is required; unsupported arguments are rejected.")
                payload = list_project_reports(arguments["project_id"], arguments.get("limit", 50), settings)
            elif name == "get_governance_audit_chain_status":
                if arguments:
                    raise ValueError("This tool accepts no arguments.")
                payload = get_governance_audit_chain_status(settings)
            elif name == "get_plan_action_governance":
                if set(arguments) != {"plan_id"}:
                    raise ValueError("plan_id is required; unsupported arguments are rejected.")
                payload = get_plan_action_governance(arguments["plan_id"], settings)
            else:
                raise LookupError("Unknown tool.")
            result = {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]}
        except LookupError:
            result = {"isError": True, "content": [{"type": "text", "text": "Unknown tool."}]}
        except (ValueError, TypeError):
            result = {"isError": True, "content": [{"type": "text", "text": "Invalid arguments."}]}
        return {"jsonrpc": "2.0", "id": request_id, "result": result}
    if request_id is not None:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "Method not found"}}
    return None


def serve(input_stream=None, output_stream=None) -> None:
    input_stream = input_stream or sys.stdin
    output_stream = output_stream or sys.stdout
    settings = get_settings()
    for line in input_stream:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
            if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                raise ValueError("Invalid JSON-RPC message")
            response = dispatch(message, settings)
        except Exception as exc:
            response = {"jsonrpc": "2.0", "id": message.get("id") if isinstance(message, dict) else None,
                        "error": {"code": -32603, "message": "Internal error", "data": type(exc).__name__}}
        if response is not None:
            output_stream.write(json.dumps(response, ensure_ascii=False) + "\n")
            output_stream.flush()


if __name__ == "__main__":
    serve()
