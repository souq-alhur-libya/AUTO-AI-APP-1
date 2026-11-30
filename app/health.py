"""Read-only operational diagnostics; never returns project content or filesystem paths."""
from __future__ import annotations
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

from app.database.db import connect
from app.database.migrate import MIGRATIONS


def collect_diagnostics(db_path: Path, tenant_id: str, worker_running: bool = False, worker_status: dict | None = None) -> dict:
    checked_at = datetime.now(timezone.utc).isoformat()
    result = {
        "status": "ok", "checked_at": checked_at,
        "database": {"status": "unknown", "quick_check": "not_run", "schema": {"current": 0, "expected": len(MIGRATIONS), "pending": len(MIGRATIONS)}},
        "queue": {"queued": 0, "running": 0, "succeeded": 0, "failed": 0, "cancelled": 0, "expired_leases": 0, "leases_without_expiry": 0},
        "worker": ({"status": "running" if worker_running else "stopped"} | (worker_status or {})),
    }
    try:
        # Read-only connection: diagnostics must never create a missing DB or alter journal state.
        uri = db_path.resolve().as_uri() + "?mode=ro"
        with sqlite3.connect(uri, uri=True, timeout=5) as db:
            db.row_factory = sqlite3.Row
            check_rows = [r[0] for r in db.execute("PRAGMA quick_check").fetchall()]
            quick_ok = bool(check_rows) and check_rows == ["ok"]
            result["database"]["quick_check"] = "ok" if quick_ok else "failed"
            result["database"]["status"] = "ok" if quick_ok else "degraded"
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "schema_migrations" not in tables:
                result["database"]["schema"] = {"current": 0, "expected": len(MIGRATIONS), "pending": len(MIGRATIONS)}
                result["database"]["status"] = "degraded"
            else:
                versions = {int(r[0]) for r in db.execute("SELECT version FROM schema_migrations")}
                current = max(versions, default=0)
                expected_versions = {version for version, _name, _sql in MIGRATIONS}
                expected = len(expected_versions)
                pending = len(expected_versions - versions)
                result["database"]["schema"] = {"current": current, "expected": expected, "pending": pending}
                if pending or versions - expected_versions:
                    result["database"]["status"] = "degraded"
            if "execution_jobs" in tables:
                counts = db.execute("SELECT status,COUNT(*) AS n FROM execution_jobs WHERE tenant_id=? GROUP BY status", (tenant_id,)).fetchall()
                for row in counts:
                    if row["status"] in result["queue"]:
                        result["queue"][row["status"]] = int(row["n"])
                now = datetime.now(timezone.utc).isoformat()
                result["queue"]["expired_leases"] = int(db.execute("SELECT COUNT(*) FROM execution_jobs WHERE tenant_id=? AND status='running' AND lease_until IS NOT NULL AND lease_until < ?", (tenant_id, now)).fetchone()[0])
                result["queue"]["leases_without_expiry"] = int(db.execute("SELECT COUNT(*) FROM execution_jobs WHERE tenant_id=? AND status='running' AND lease_until IS NULL", (tenant_id,)).fetchone()[0])
                if result["queue"]["expired_leases"] or result["queue"]["leases_without_expiry"]:
                    result["status"] = "degraded"
            if result["database"]["status"] != "ok":
                result["status"] = "degraded"
    except (sqlite3.Error, OSError):
        # Deliberately suppress exception text, SQL, and local paths from API output.
        result["database"]["status"] = "unavailable"
        result["database"]["quick_check"] = "unavailable"
        result["status"] = "degraded"
    if not worker_running:
        result["status"] = "degraded"
    return result
