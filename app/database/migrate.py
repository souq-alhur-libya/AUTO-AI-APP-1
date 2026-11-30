from pathlib import Path
import sqlite3
from app.database.db import connect, transaction

MIGRATIONS = [
    (1, "core_tables", """
    CREATE TABLE tenants (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE workspaces (
        id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(id, tenant_id)
    );
    CREATE TABLE projects (
        id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
        workspace_id TEXT NOT NULL,
        name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','paused','completed','archived')),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(workspace_id, tenant_id) REFERENCES workspaces(id, tenant_id) ON DELETE CASCADE,
        UNIQUE(id, tenant_id)
    );
    CREATE TABLE tasks (
        id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
        project_id TEXT NOT NULL,
        title TEXT NOT NULL,
        details TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','in_progress','blocked','completed','cancelled')),
        priority INTEGER NOT NULL DEFAULT 3 CHECK(priority BETWEEN 1 AND 5),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(project_id, tenant_id) REFERENCES projects(id, tenant_id) ON DELETE CASCADE,
        UNIQUE(id, project_id)
    );
    CREATE TABLE task_dependencies (
        task_id TEXT NOT NULL,
        depends_on_task_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        PRIMARY KEY(task_id, depends_on_task_id),
        CHECK(task_id <> depends_on_task_id),
        FOREIGN KEY(task_id, project_id) REFERENCES tasks(id, project_id) ON DELETE CASCADE,
        FOREIGN KEY(depends_on_task_id, project_id) REFERENCES tasks(id, project_id) ON DELETE CASCADE
    );
    CREATE TABLE execution_jobs (
        id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
        project_id TEXT NOT NULL,
        task_id TEXT,
        idempotency_key TEXT NOT NULL,
        job_type TEXT NOT NULL,
        payload_json TEXT NOT NULL DEFAULT '{}',
        status TEXT NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','running','succeeded','failed','cancelled')),
        attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(project_id, tenant_id) REFERENCES projects(id, tenant_id) ON DELETE CASCADE,
        FOREIGN KEY(task_id, project_id) REFERENCES tasks(id, project_id),
        UNIQUE(tenant_id, idempotency_key)
    );
    CREATE TABLE audit_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
        actor TEXT NOT NULL,
        event_type TEXT NOT NULL,
        entity_type TEXT NOT NULL,
        entity_id TEXT NOT NULL,
        details_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    CREATE INDEX idx_projects_tenant ON projects(tenant_id);
    CREATE INDEX idx_tasks_project_status ON tasks(project_id, status);
    CREATE INDEX idx_jobs_status_created ON execution_jobs(status, created_at);
    CREATE INDEX idx_audit_tenant_created ON audit_events(tenant_id, created_at);
    """),

    (2, "durable_execution_and_checkpoints", """
    ALTER TABLE execution_jobs ADD COLUMN max_attempts INTEGER NOT NULL DEFAULT 3 CHECK(max_attempts BETWEEN 1 AND 10);
    ALTER TABLE execution_jobs ADD COLUMN worker_id TEXT;
    ALTER TABLE execution_jobs ADD COLUMN lease_until TEXT;
    ALTER TABLE execution_jobs ADD COLUMN last_error TEXT;
    ALTER TABLE execution_jobs ADD COLUMN result_json TEXT;
    CREATE TABLE execution_attempts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id TEXT NOT NULL REFERENCES execution_jobs(id) ON DELETE CASCADE,
        attempt_no INTEGER NOT NULL,
        worker_id TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('running','succeeded','failed')),
        result_json TEXT,
        error_text TEXT,
        started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        finished_at TEXT,
        UNIQUE(job_id, attempt_no)
    );
    CREATE TABLE execution_checkpoints (
        id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
        project_id TEXT NOT NULL,
        job_id TEXT NOT NULL REFERENCES execution_jobs(id) ON DELETE CASCADE,
        label TEXT NOT NULL,
        state_json TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(project_id, tenant_id) REFERENCES projects(id, tenant_id) ON DELETE CASCADE
    );
    CREATE INDEX idx_jobs_claim ON execution_jobs(tenant_id,status,created_at);
    CREATE INDEX idx_attempts_job ON execution_attempts(job_id,attempt_no);
    CREATE INDEX idx_checkpoints_project ON execution_checkpoints(tenant_id,project_id,created_at);
    """),

    (3, "retry_backoff_schedule", """
    ALTER TABLE execution_jobs ADD COLUMN available_at TEXT;
    UPDATE execution_jobs SET available_at=CURRENT_TIMESTAMP WHERE available_at IS NULL;
    CREATE INDEX idx_jobs_available ON execution_jobs(tenant_id,status,available_at,created_at);
    """),

    (4, "project_memory_phases_decisions", """
    CREATE TABLE project_phases (
        id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        position INTEGER NOT NULL CHECK(position >= 1),
        status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','in_progress','completed','blocked')),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(project_id,tenant_id) REFERENCES projects(id,tenant_id) ON DELETE CASCADE,
        UNIQUE(project_id,position), UNIQUE(id,project_id)
    );
    ALTER TABLE tasks ADD COLUMN phase_id TEXT REFERENCES project_phases(id) ON DELETE SET NULL;
    CREATE TABLE project_memory (
        id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        memory_type TEXT NOT NULL CHECK(memory_type IN ('context','decision','progress','risk','constraint','lesson')),
        content TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT 'user_or_owner',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(project_id,tenant_id) REFERENCES projects(id,tenant_id) ON DELETE CASCADE
    );
    CREATE TABLE project_decisions (
        id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        title TEXT NOT NULL,
        rationale TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','superseded','reversed')),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(project_id,tenant_id) REFERENCES projects(id,tenant_id) ON DELETE CASCADE
    );
    CREATE INDEX idx_phases_project ON project_phases(tenant_id,project_id,position);
    CREATE INDEX idx_memory_project ON project_memory(tenant_id,project_id,created_at);
    CREATE INDEX idx_decisions_project ON project_decisions(tenant_id,project_id,created_at);
    """),
    (5, "strategy_plans_and_human_approvals", """
    CREATE TABLE strategy_plans (
        id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        plan_version INTEGER NOT NULL CHECK(plan_version >= 1),
        title TEXT NOT NULL,
        rationale TEXT NOT NULL DEFAULT '',
        plan_json TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','approved','rejected','superseded')),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        decided_at TEXT,
        decided_by TEXT,
        FOREIGN KEY(project_id,tenant_id) REFERENCES projects(id,tenant_id) ON DELETE CASCADE,
        UNIQUE(project_id,plan_version),
        UNIQUE(id,tenant_id)
    );
    CREATE TABLE approval_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant_id TEXT NOT NULL,
        plan_id TEXT NOT NULL,
        decision TEXT NOT NULL CHECK(decision IN ('approved','rejected')),
        actor TEXT NOT NULL,
        comment TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(plan_id,tenant_id) REFERENCES strategy_plans(id,tenant_id) ON DELETE CASCADE
    );
    CREATE TABLE expert_team_snapshots (
        id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        team_json TEXT NOT NULL,
        basis_json TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(project_id,tenant_id) REFERENCES projects(id,tenant_id) ON DELETE CASCADE
    );
    CREATE INDEX idx_plans_project ON strategy_plans(tenant_id,project_id,plan_version DESC);
    CREATE INDEX idx_approval_events_plan ON approval_events(tenant_id,plan_id,created_at);
    CREATE INDEX idx_team_project ON expert_team_snapshots(tenant_id,project_id,created_at);
    """),

    (6, "progress_report_imports", """
    CREATE TABLE progress_reports (
        id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        title TEXT NOT NULL,
        source_label TEXT NOT NULL DEFAULT 'pasted_report',
        content_sha256 TEXT NOT NULL,
        character_count INTEGER NOT NULL CHECK(character_count BETWEEN 0 AND 100000),
        raw_text TEXT NOT NULL,
        imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(project_id,tenant_id) REFERENCES projects(id,tenant_id) ON DELETE CASCADE,
        UNIQUE(id,tenant_id)
    );
    CREATE TABLE progress_report_findings (
        id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        report_id TEXT NOT NULL,
        line_content TEXT NOT NULL,
        reported_status TEXT NOT NULL CHECK(reported_status IN ('reported_completed','reported_pending','reported_blocked','unverified')),
        confidence TEXT NOT NULL CHECK(confidence IN ('low','medium')),
        review_status TEXT NOT NULL DEFAULT 'unreviewed' CHECK(review_status IN ('unreviewed','accepted','rejected')),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(report_id,tenant_id) REFERENCES progress_reports(id,tenant_id) ON DELETE CASCADE
    );
    CREATE INDEX idx_reports_project ON progress_reports(tenant_id,project_id,imported_at);
    CREATE INDEX idx_report_findings ON progress_report_findings(tenant_id,report_id,review_status);
    """),
    (7, "report_finding_review_and_task_link", """
    ALTER TABLE progress_report_findings ADD COLUMN matched_task_id TEXT;
    ALTER TABLE progress_report_findings ADD COLUMN review_comment TEXT NOT NULL DEFAULT '';
    ALTER TABLE progress_report_findings ADD COLUMN reviewed_at TEXT;
    CREATE INDEX idx_report_finding_task ON progress_report_findings(tenant_id,matched_task_id);
    """),
    (8, "archive_intelligence_reports", """
    CREATE TABLE archive_analysis_reports (
        id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        filename TEXT NOT NULL,
        archive_sha256 TEXT NOT NULL,
        compressed_bytes INTEGER NOT NULL CHECK(compressed_bytes > 0),
        entry_count INTEGER NOT NULL CHECK(entry_count >= 0),
        risk_level TEXT NOT NULL CHECK(risk_level IN ('no_findings','review','high','critical')),
        report_json TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(project_id,tenant_id) REFERENCES projects(id,tenant_id) ON DELETE CASCADE
    );
    CREATE INDEX idx_archive_reports_project ON archive_analysis_reports(tenant_id,project_id,created_at);
    """),
    (9, "project_context_snapshots", """
    CREATE TABLE project_context_snapshots (
        id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        sequence_no INTEGER NOT NULL CHECK(sequence_no >= 1),
        label TEXT NOT NULL,
        snapshot_schema INTEGER NOT NULL DEFAULT 1,
        state_json TEXT NOT NULL,
        state_sha256 TEXT NOT NULL,
        previous_sha256 TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(project_id,tenant_id) REFERENCES projects(id,tenant_id) ON DELETE CASCADE,
        UNIQUE(tenant_id,project_id,sequence_no)
    );
    CREATE INDEX idx_context_snapshots_project ON project_context_snapshots(tenant_id,project_id,sequence_no DESC);
    """),
    (10, "reviewable_restore_plans", """
    CREATE TABLE restore_plans (
        id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        source_bundle_sha256 TEXT NOT NULL,
        baseline_state_sha256 TEXT NOT NULL,
        plan_json TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'review_required' CHECK(status IN ('review_required','approved','rejected','stale','closed')),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        reviewed_at TEXT,
        reviewed_by TEXT,
        FOREIGN KEY(project_id,tenant_id) REFERENCES projects(id,tenant_id) ON DELETE CASCADE,
        UNIQUE(id,tenant_id)
    );
    CREATE INDEX idx_restore_plans_project ON restore_plans(tenant_id,project_id,created_at DESC);
    """),
    (11, "restore_plan_application_ledger", """
    CREATE TABLE restore_plan_applications (
        plan_id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        backup_snapshot_id TEXT NOT NULL,
        baseline_state_sha256 TEXT NOT NULL,
        created_task_ids_json TEXT NOT NULL,
        applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(plan_id,tenant_id) REFERENCES restore_plans(id,tenant_id) ON DELETE CASCADE,
        FOREIGN KEY(project_id,tenant_id) REFERENCES projects(id,tenant_id) ON DELETE CASCADE
    );
    CREATE INDEX idx_restore_applications_project ON restore_plan_applications(tenant_id,project_id,applied_at DESC);
    """),
    (12, "approved_restore_plan_digest", """
    ALTER TABLE restore_plans ADD COLUMN approved_plan_sha256 TEXT;
    """),
    (13, "idempotent_checkpoint_effects", """
    CREATE UNIQUE INDEX idx_checkpoints_job_unique ON execution_checkpoints(job_id);
    """),
    (14, "plan_action_approval_ledger", """
    CREATE TABLE plan_action_approvals (
        id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        plan_id TEXT NOT NULL,
        action_key TEXT NOT NULL,
        action_index INTEGER NOT NULL CHECK(action_index >= 0),
        decision TEXT NOT NULL CHECK(decision IN ('approved','rejected')),
        actor TEXT NOT NULL,
        comment TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(plan_id,tenant_id) REFERENCES strategy_plans(id,tenant_id) ON DELETE CASCADE,
        FOREIGN KEY(project_id,tenant_id) REFERENCES projects(id,tenant_id) ON DELETE CASCADE,
        UNIQUE(tenant_id,plan_id,action_key)
    );
    CREATE INDEX idx_plan_action_approvals ON plan_action_approvals(tenant_id,plan_id,created_at);
    """),
    (15, "approved_action_dispatch_intents", """
    CREATE TABLE plan_action_dispatch_intents (
        id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        plan_id TEXT NOT NULL,
        action_key TEXT NOT NULL,
        action_index INTEGER NOT NULL CHECK(action_index >= 0),
        idempotency_key TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'ready' CHECK(status IN ('ready','cancelled')),
        requested_by TEXT NOT NULL,
        cancelled_by TEXT,
        cancellation_reason TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        cancelled_at TEXT,
        FOREIGN KEY(plan_id,tenant_id) REFERENCES strategy_plans(id,tenant_id) ON DELETE CASCADE,
        FOREIGN KEY(project_id,tenant_id) REFERENCES projects(id,tenant_id) ON DELETE CASCADE,
        UNIQUE(tenant_id,idempotency_key),
        UNIQUE(tenant_id,plan_id,action_key)
    );
    CREATE INDEX idx_action_dispatch_project ON plan_action_dispatch_intents(tenant_id,project_id,status,created_at);
    """),
    (16, "approval_integrity_and_audit_chain", """
    ALTER TABLE plan_action_approvals ADD COLUMN plan_sha256 TEXT NOT NULL DEFAULT '';
    ALTER TABLE plan_action_approvals ADD COLUMN expires_at TEXT;
    ALTER TABLE plan_action_dispatch_intents ADD COLUMN plan_sha256 TEXT NOT NULL DEFAULT '';
    ALTER TABLE plan_action_dispatch_intents ADD COLUMN invalidated_at TEXT;
    ALTER TABLE plan_action_dispatch_intents ADD COLUMN invalidation_reason TEXT NOT NULL DEFAULT '';
    CREATE TABLE governance_audit_chain (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant_id TEXT NOT NULL,
        event_type TEXT NOT NULL,
        entity_id TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        previous_hash TEXT NOT NULL,
        event_hash TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(tenant_id) REFERENCES tenants(id) ON DELETE CASCADE,
        UNIQUE(tenant_id,event_hash)
    );
    CREATE INDEX idx_governance_chain_tenant_id ON governance_audit_chain(tenant_id,id);
    """)


    ,(17, "tenant_identity_memberships_and_sessions", """
    CREATE TABLE app_users (
        id TEXT PRIMARY KEY,
        email_normalized TEXT NOT NULL UNIQUE,
        display_name TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','disabled')),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE tenant_memberships (
        id TEXT PRIMARY KEY,
        tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
        user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        role TEXT NOT NULL CHECK(role IN ('owner','project_manager','reviewer','operator','auditor')),
        status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','suspended','revoked')),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(tenant_id,user_id)
    );
    CREATE TABLE user_sessions (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
        token_sha256 TEXT NOT NULL UNIQUE,
        expires_at TEXT NOT NULL,
        revoked_at TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(tenant_id,user_id) REFERENCES tenant_memberships(tenant_id,user_id) ON DELETE CASCADE
    );
    CREATE INDEX idx_memberships_user ON tenant_memberships(user_id,status);
    CREATE INDEX idx_sessions_user_expiry ON user_sessions(user_id,expires_at);
    """),
    (18, "persistent_login_throttling", """
    CREATE TABLE auth_login_attempts (
        tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
        email_sha256 TEXT NOT NULL,
        failure_count INTEGER NOT NULL DEFAULT 0 CHECK(failure_count >= 0),
        window_started_at TEXT NOT NULL,
        locked_until TEXT,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(tenant_id,email_sha256)
    );
    CREATE INDEX idx_login_attempts_locked ON auth_login_attempts(tenant_id,locked_until);
    """)
    ,(19, "execution_job_requester_identity", """
    ALTER TABLE execution_jobs ADD COLUMN requested_by TEXT NOT NULL DEFAULT 'local-owner';
    CREATE INDEX idx_execution_jobs_requester ON execution_jobs(tenant_id,requested_by,created_at);
    """)

    ,(20, "totp_multi_factor_authentication", """
    ALTER TABLE app_users ADD COLUMN mfa_secret_enc TEXT;
    ALTER TABLE app_users ADD COLUMN mfa_pending_secret_enc TEXT;
    ALTER TABLE app_users ADD COLUMN mfa_enabled INTEGER NOT NULL DEFAULT 0 CHECK(mfa_enabled IN (0,1));
    CREATE INDEX idx_app_users_mfa ON app_users(mfa_enabled,status);
    """)
    ,(21, "totp_replay_protection", """
    ALTER TABLE app_users ADD COLUMN mfa_last_counter INTEGER NOT NULL DEFAULT -1;
    """)
    ,(22, "one_time_mfa_recovery_codes", """
    CREATE TABLE mfa_recovery_codes (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        code_sha256 TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        used_at TEXT,
        UNIQUE(user_id,code_sha256)
    );
    CREATE INDEX idx_mfa_recovery_user_unused ON mfa_recovery_codes(user_id,used_at);
    """)
    ,(23, "verified_email_and_single_use_account_tokens", """
    ALTER TABLE app_users ADD COLUMN email_verified_at TEXT;
    CREATE TABLE auth_action_tokens (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
        purpose TEXT NOT NULL CHECK(purpose IN ('verify_email','password_reset')),
        token_sha256 TEXT NOT NULL UNIQUE,
        expires_at TEXT NOT NULL,
        consumed_at TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(tenant_id,user_id) REFERENCES tenant_memberships(tenant_id,user_id) ON DELETE CASCADE
    );
    CREATE INDEX idx_auth_action_user_purpose ON auth_action_tokens(user_id,purpose,created_at);
    CREATE INDEX idx_auth_action_expiry ON auth_action_tokens(expires_at,consumed_at);
    """)


]


def migrate(db_path: Path, tenant_id: str = "local-owner") -> None:
    conn = connect(db_path)
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        applied = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
        for version, name, sql in MIGRATIONS:
            if version in applied:
                continue
            with transaction(conn):
                for statement in (s.strip() for s in sql.split(';')):
                    if statement:
                        conn.execute(statement)
                conn.execute("INSERT INTO schema_migrations(version, name) VALUES (?, ?)", (version, name))
        with transaction(conn):
            conn.execute("INSERT OR IGNORE INTO tenants(id, name) VALUES (?, ?)", (tenant_id, "Local owner workspace"))
    finally:
        conn.close()
