"""Local backup catalog, single-run guard, and conservative retention.

The manager is opt-in and never schedules itself. Callers decide when to run it.
Retention is dry-run by default and only considers verified, manifest-backed files.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import uuid

from app.database.backup import BackupError, create_backup, verify_backup


class BackupManagerError(RuntimeError):
    pass


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _atomic_json(path: Path, payload: dict) -> None:
    temporary = path.with_name(path.name + f".{uuid.uuid4().hex}.partial")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, sort_keys=True, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


class BackupManager:
    def __init__(self, source_db: Path, backup_dir: Path, *, schema_version: str = "unknown"):
        self.source_db = Path(source_db)
        self.backup_dir = Path(backup_dir)
        self.schema_version = str(schema_version)
        self.lock_path = self.backup_dir / ".backup-run.lock"

    @contextmanager
    def _run_lock(self):
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as exc:
            raise BackupManagerError("A backup run is already active or a stale lock needs review") from exc
        try:
            with os.fdopen(fd, "w", encoding="ascii") as stream:
                stream.write(f"pid={os.getpid()}\nstarted={_utc_now()}\n")
                stream.flush()
                os.fsync(stream.fileno())
            yield
        finally:
            self.lock_path.unlink(missing_ok=True)

    def lock_status(self) -> dict:
        """Read-only inspection of the run lock; never removes or repairs it."""
        try:
            stat = self.lock_path.stat()
        except FileNotFoundError:
            return {"exists": False, "state": "clear", "path": str(self.lock_path)}

        details = {"exists": True, "state": "manual_review", "path": str(self.lock_path),
                   "age_seconds": max(0.0, __import__("time").time() - stat.st_mtime)}
        try:
            raw = self.lock_path.read_text(encoding="ascii")
            fields = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
            pid = int(fields["pid"])
            started = fields.get("started")
            details.update({"pid": pid, "started": started})
            if pid <= 0:
                details["state"] = "malformed"
                return details
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                details["process_alive"] = False
                details["state"] = "stale_candidate"
            except PermissionError:
                details["process_alive"] = True
                details["state"] = "active_or_unverifiable"
            except OSError:
                # Unknown OS errors are not proof that the owner is dead.
                details["process_alive"] = None
                details["state"] = "active_or_unverifiable"
            else:
                details["process_alive"] = True
                details["state"] = "active"
        except (OSError, ValueError, KeyError):
            details["state"] = "malformed"
        return details

    def backup_now(self) -> dict:
        with self._run_lock():
            if not self.source_db.is_file():
                raise BackupManagerError("Source database does not exist")
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            backup = self.backup_dir / f"auto-ai-{stamp}.sqlite3"
            result = create_backup(self.source_db, backup)
            try:
                checked = verify_backup(backup, result["sha256"])
                manifest = {
                    "format": "auto-ai-backup-manifest", "format_version": 1,
                    "created_at": _utc_now(), "backup_file": backup.name,
                    "source_database": self.source_db.name,
                    "schema_version": self.schema_version,
                    "size_bytes": checked["size_bytes"], "sha256": checked["sha256"],
                    "integrity": checked["integrity"], "verified": True,
                }
                manifest_path = backup.with_suffix(backup.suffix + ".json")
                _atomic_json(manifest_path, manifest)
            except Exception:
                backup.unlink(missing_ok=True)
                raise
            return {**manifest, "path": str(backup), "manifest_path": str(manifest_path)}

    def history(self) -> list[dict]:
        entries = []
        for manifest_path in sorted(self.backup_dir.glob("*.sqlite3.json"), reverse=True):
            try:
                data = json.loads(manifest_path.read_text(encoding="utf-8"))
                if data.get("format") != "auto-ai-backup-manifest" or data.get("format_version") != 1:
                    continue
                name = data.get("backup_file")
                if not isinstance(name, str) or Path(name).name != name:
                    continue
                backup = self.backup_dir / name
                if not backup.is_file() or backup.with_suffix(backup.suffix + ".json") != manifest_path:
                    continue
                checked = verify_backup(backup, data.get("sha256"))
                entries.append({**data, "path": str(backup), "manifest_path": str(manifest_path),
                                "verified_now": checked["valid"]})
            except (OSError, ValueError, TypeError, BackupError, json.JSONDecodeError):
                continue
        return entries

    def retention_plan(self, keep: int = 7) -> dict:
        if not isinstance(keep, int) or isinstance(keep, bool) or keep < 1:
            raise BackupManagerError("keep must be a positive integer")
        valid = self.history()
        retained = valid[:keep]
        retained_paths = {entry["path"] for entry in retained}
        deletions = [entry for entry in valid if entry["path"] not in retained_paths]
        return {"dry_run": True, "keep": keep, "verified_count": len(valid),
                "retain": [entry["path"] for entry in retained],
                "delete_candidates": [entry["path"] for entry in deletions]}

    def apply_retention(self, keep: int = 7, *, approved: bool = False) -> dict:
        if not approved:
            raise BackupManagerError("Retention deletion requires explicit approval")
        with self._run_lock():
            plan = self.retention_plan(keep)
            deleted = []
            for path_text in plan["delete_candidates"]:
                backup = Path(path_text)
                manifest = backup.with_suffix(backup.suffix + ".json")
                # Re-verify immediately before deletion; never delete unverified files.
                try:
                    data = json.loads(manifest.read_text(encoding="utf-8"))
                    verify_backup(backup, data.get("sha256"))
                except (OSError, ValueError, TypeError, BackupError, json.JSONDecodeError):
                    continue
                backup.unlink()
                manifest.unlink(missing_ok=True)
                deleted.append(str(backup))
            return {"dry_run": False, "deleted": deleted, "preserved": self.history()}
