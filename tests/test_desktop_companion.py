import os
import sys
from pathlib import Path
import pytest

from app.desktop import _request, server_command, user_data_dir, BASE_URL, HOST, PORT


def test_desktop_server_is_loopback_only():
    assert HOST == "127.0.0.1"
    assert BASE_URL == f"http://127.0.0.1:{PORT}"


def test_source_server_command_uses_current_python():
    command = server_command(frozen=False)
    assert command == [sys.executable, "-m", "app.desktop", "--run-server"]


def test_frozen_server_command_reuses_desktop_executable(monkeypatch):
    monkeypatch.setattr(sys, "executable", "C:/Program Files/AUTO-AI-APP.exe")
    assert server_command(frozen=True) == ["C:/Program Files/AUTO-AI-APP.exe", "--run-server"]


@pytest.mark.parametrize("path", ["", "api/v1/health", "//evil.test/path", "//127.0.0.1/path"])
def test_local_api_rejects_unsafe_paths(path):
    with pytest.raises(ValueError):
        _request(path)


def test_data_directory_is_app_scoped(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(os, "name", "posix")
    assert user_data_dir() == tmp_path / "AutoAIApp"
