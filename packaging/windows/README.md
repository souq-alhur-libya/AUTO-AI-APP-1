# Windows Companion — build instructions

This is the first Windows desktop companion milestone. It is a local control shell around the existing FastAPI engine, not yet a signed installer.

## Build on Windows 10/11

Requirements: 64-bit Python 3.11+, PowerShell, and internet access only to install the pinned Python build dependencies.

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\packaging\windows\build.ps1
.\dist\AUTO-AI-APP.exe
```

The companion:
- starts the API as a child process and binds only to `127.0.0.1:8765`;
- creates a random bootstrap owner token in memory for that desktop process;
- stores SQLite data and service logs under `%LOCALAPPDATA%\AutoAIApp`;
- shows service status, active project count, task/job counts and worker state;
- terminates the child service when the desktop window closes.

The token is intentionally not persisted by this first milestone. Restarting the desktop app creates a new bootstrap token. Existing member sessions remain in the database and continue to authenticate normally. No remote access, auto-update, Windows service installation, code signing, MSI installer, or Windows execution test is claimed by this source-only build.
