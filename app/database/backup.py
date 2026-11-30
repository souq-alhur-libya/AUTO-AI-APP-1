"""Offline SQLite backup/restore helpers using SQLite's online backup API.

Restore is deliberately create-only: destination must not exist. The caller must
stop application workers and use a separate recovery path before switching DBs.
"""
from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path


class BackupError(ValueError):
    pass


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _integrity(path: Path) -> tuple[bool, str]:
    try:
        conn = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
        try:
            rows = conn.execute("PRAGMA integrity_check").fetchall()
            result = "; ".join(str(row[0]) for row in rows)
            return bool(rows) and all(row[0] == "ok" for row in rows), result
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return False, f"SQLite error: {exc}"


def create_backup(source: Path, destination: Path) -> dict:
    source, destination = Path(source), Path(destination)
    if not source.is_file():
        raise BackupError("Source database does not exist")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise BackupError("Backup destination already exists")
    temporary = destination.with_name(destination.name + ".partial")
    if temporary.exists():
        raise BackupError("Temporary backup path already exists")
    try:
        src = sqlite3.connect(str(source))
        dst = sqlite3.connect(str(temporary))
        try:
            src.backup(dst)
            dst.commit()
        finally:
            dst.close()
            src.close()
        ok, detail = _integrity(temporary)
        if not ok:
            raise BackupError(f"Created backup failed integrity check: {detail}")
        temporary.replace(destination)
        return {"path": str(destination), "sha256": _sha256(destination),
                "size_bytes": destination.stat().st_size, "integrity": detail}
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def verify_backup(backup: Path, expected_sha256: str | None = None) -> dict:
    backup = Path(backup)
    if not backup.is_file():
        raise BackupError("Backup file does not exist")
    actual = _sha256(backup)
    if expected_sha256 is not None and actual != expected_sha256:
        raise BackupError("Backup SHA-256 mismatch")
    ok, detail = _integrity(backup)
    if not ok:
        raise BackupError(f"Backup integrity check failed: {detail}")
    return {"valid": True, "sha256": actual, "size_bytes": backup.stat().st_size,
            "integrity": detail}


def restore_backup(backup: Path, destination: Path,
                   expected_sha256: str | None = None) -> dict:
    """Restore to a new path only; never overwrite an existing database."""
    backup, destination = Path(backup), Path(destination)
    verify_backup(backup, expected_sha256)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() or destination.is_symlink():
        raise BackupError("Restore destination must not already exist")
    temporary = destination.with_name(destination.name + ".restore-partial")
    if temporary.exists():
        raise BackupError("Temporary restore path already exists")
    try:
        src = sqlite3.connect(f"file:{backup.resolve()}?mode=ro", uri=True)
        dst = sqlite3.connect(str(temporary))
        try:
            src.backup(dst)
            dst.commit()
        finally:
            dst.close()
            src.close()
        ok, detail = _integrity(temporary)
        if not ok:
            raise BackupError(f"Restored database failed integrity check: {detail}")
        temporary.replace(destination)
        return {"path": str(destination), "sha256": _sha256(destination),
                "size_bytes": destination.stat().st_size, "integrity": detail}
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
