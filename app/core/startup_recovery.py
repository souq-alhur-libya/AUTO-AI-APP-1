"""Conservative startup reconciliation for durable execution jobs.

Only expired leases that have exhausted their retry budget are terminalized here.
Eligible expired leases remain running until the worker atomically reclaims them;
valid leases are never stolen merely because the application restarted.
"""
from __future__ import annotations
from datetime import datetime, timezone
from pathlib import Path
from app.database.db import connect, transaction


def reconcile_startup(db_path: Path, tenant_id: str) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    with connect(db_path) as db, transaction(db):
        exhausted_attempts = db.execute(
            """UPDATE execution_attempts
               SET status='failed',
                   error_text=COALESCE(error_text,'Lease expired before startup recovery; retry budget exhausted'),
                   finished_at=CURRENT_TIMESTAMP
               WHERE status='running' AND job_id IN (
                 SELECT id FROM execution_jobs
                 WHERE tenant_id=? AND status='running' AND attempts>=max_attempts
                   AND lease_until IS NOT NULL AND lease_until<?
               )""", (tenant_id, now)
        ).rowcount
        exhausted_jobs = db.execute(
            """UPDATE execution_jobs
               SET status='failed',
                   last_error=COALESCE(last_error,'Lease expired; retry budget exhausted'),
                   worker_id=NULL, lease_until=NULL, updated_at=CURRENT_TIMESTAMP
               WHERE tenant_id=? AND status='running' AND attempts>=max_attempts
                 AND lease_until IS NOT NULL AND lease_until<?""", (tenant_id, now)
        ).rowcount
        counts = db.execute(
            """SELECT
                 SUM(CASE WHEN status='queued' THEN 1 ELSE 0 END) queued,
                 SUM(CASE WHEN status='running' AND lease_until>=? THEN 1 ELSE 0 END) valid_leases,
                 SUM(CASE WHEN status='running' AND (lease_until IS NULL OR lease_until<?) AND attempts<max_attempts THEN 1 ELSE 0 END) reclaimable,
                 SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) failed
               FROM execution_jobs WHERE tenant_id=?""", (now, now, tenant_id)
        ).fetchone()
    return {
        "checked_at": now,
        "queued": int(counts["queued"] or 0),
        "valid_leases_preserved": int(counts["valid_leases"] or 0),
        "expired_leases_ready_for_worker_reclaim": int(counts["reclaimable"] or 0),
        "failed_jobs": int(counts["failed"] or 0),
        "retry_exhausted_jobs_terminalized": int(exhausted_jobs),
        "retry_exhausted_attempts_terminalized": int(exhausted_attempts),
        "policy": "preserve_valid_leases_reclaim_expired_leases_with_worker",
    }
