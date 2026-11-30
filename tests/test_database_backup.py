import sqlite3
from pathlib import Path
import pytest

from app.database.backup import BackupError, create_backup, restore_backup, verify_backup


def _database(path):
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE records(id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("INSERT INTO records(value) VALUES('before-backup')")
    conn.commit()
    conn.close()


def test_backup_verify_and_restore_round_trip(tmp_path):
    source, backup, restored = (tmp_path / name for name in ("live.sqlite3", "backup.sqlite3", "recovered.sqlite3"))
    _database(source)
    created = create_backup(source, backup)
    assert verify_backup(backup, created["sha256"])["valid"] is True
    conn = sqlite3.connect(source)
    conn.execute("UPDATE records SET value='after-backup'")
    conn.commit()
    conn.close()
    result = restore_backup(backup, restored, created["sha256"])
    assert result["integrity"] == "ok"
    conn = sqlite3.connect(restored)
    assert conn.execute("SELECT value FROM records").fetchone()[0] == "before-backup"
    conn.close()


def test_restore_never_overwrites_existing_destination(tmp_path):
    source, backup, destination = (tmp_path / name for name in ("live.sqlite3", "backup.sqlite3", "existing.sqlite3"))
    _database(source)
    create_backup(source, backup)
    destination.write_bytes(b"keep-me")
    with pytest.raises(BackupError, match="must not already exist"):
        restore_backup(backup, destination)
    assert destination.read_bytes() == b"keep-me"


def test_backup_hash_mismatch_is_rejected(tmp_path):
    source, backup = tmp_path / "live.sqlite3", tmp_path / "backup.sqlite3"
    _database(source)
    create_backup(source, backup)
    with pytest.raises(BackupError, match="SHA-256 mismatch"):
        verify_backup(backup, "0" * 64)


def test_backup_destination_collision_is_rejected(tmp_path):
    source, backup = tmp_path / "live.sqlite3", tmp_path / "backup.sqlite3"
    _database(source)
    backup.write_bytes(b"existing")
    with pytest.raises(BackupError, match="already exists"):
        create_backup(source, backup)
    assert backup.read_bytes() == b"existing"

from app.database.backup_manager import BackupManager, BackupManagerError


def test_manager_writes_verified_manifest_and_history(tmp_path):
    source = tmp_path / "live.sqlite3"
    _database(source)
    manager = BackupManager(source, tmp_path / "backups", schema_version="12")
    created = manager.backup_now()
    assert created["verified"] is True
    assert created["schema_version"] == "12"
    assert created["source_database"] == source.name
    history = manager.history()
    assert len(history) == 1 and history[0]["verified_now"] is True


def test_manifest_tampering_excludes_backup_from_history_and_retention(tmp_path):
    source = tmp_path / "live.sqlite3"
    _database(source)
    manager = BackupManager(source, tmp_path / "backups")
    created = manager.backup_now()
    manifest = __import__("pathlib").Path(created["manifest_path"])
    payload = __import__("json").loads(manifest.read_text())
    payload["sha256"] = "0" * 64
    manifest.write_text(__import__("json").dumps(payload))
    assert manager.history() == []
    assert manager.retention_plan(keep=1)["delete_candidates"] == []


def test_retention_dry_run_and_preserves_latest_verified(tmp_path):
    source = tmp_path / "live.sqlite3"
    _database(source)
    manager = BackupManager(source, tmp_path / "backups")
    first = manager.backup_now()
    second = manager.backup_now()
    third = manager.backup_now()
    plan = manager.retention_plan(keep=1)
    assert plan["dry_run"] is True
    assert plan["retain"] == [third["path"]]
    assert len(plan["delete_candidates"]) == 2
    with pytest.raises(BackupManagerError, match="explicit approval"):
        manager.apply_retention(keep=1)
    result = manager.apply_retention(keep=1, approved=True)
    assert len(result["deleted"]) == 2
    assert [entry["path"] for entry in manager.history()] == [third["path"]]
    assert __import__("pathlib").Path(first["path"]).exists() is False
    assert __import__("pathlib").Path(second["path"]).exists() is False


def test_manager_rejects_concurrent_run_lock(tmp_path):
    source = tmp_path / "live.sqlite3"
    _database(source)
    manager = BackupManager(source, tmp_path / "backups")
    manager.backup_dir.mkdir()
    manager.lock_path.write_text("active")
    with pytest.raises(BackupManagerError, match="already active"):
        manager.backup_now()
    assert manager.lock_path.exists()


def test_lock_status_reports_clear_active_and_malformed_states(tmp_path):
    source = tmp_path / "live.sqlite3"
    _database(source)
    manager = BackupManager(source, tmp_path / "backups")
    assert manager.lock_status()["state"] == "clear"
    manager.backup_dir.mkdir()
    manager.lock_path.write_text(f"pid={__import__('os').getpid()}\nstarted=2026-11-30T00:00:00Z\n")
    assert manager.lock_status()["state"] == "active"
    manager.lock_path.write_text("not-a-valid-lock")
    assert manager.lock_status()["state"] == "malformed"


def test_abrupt_process_exit_leaves_detectable_stale_lock(tmp_path):
    import os
    import subprocess
    import sys

    source = tmp_path / "live.sqlite3"
    _database(source)
    backup_dir = tmp_path / "backups"
    code = (
        "import os, sys; from pathlib import Path; "
        "from app.database.backup_manager import BackupManager; "
        "m=BackupManager(Path(sys.argv[1]), Path(sys.argv[2])); "
        "ctx=m._run_lock(); ctx.__enter__(); os._exit(23)"
    )
    result = subprocess.run([sys.executable, "-c", code, str(source), str(backup_dir)],
                            cwd=Path(__file__).resolve().parents[1], check=False)
    assert result.returncode == 23
    manager = BackupManager(source, backup_dir)
    status = manager.lock_status()
    assert status["exists"] is True
    assert status["state"] == "stale_candidate"
    assert status["process_alive"] is False
    # The manager deliberately does not auto-delete even a detected stale lock.
    with pytest.raises(BackupManagerError, match="stale lock needs review"):
        manager.backup_now()
    assert manager.lock_path.exists()
