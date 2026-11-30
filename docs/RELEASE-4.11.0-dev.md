# AUTO AI APP 4.11.0-dev — Windows desktop companion foundation

## Delivered
- Added `app/desktop.py`, a Tkinter desktop control shell for starting and stopping the existing local API service.
- Displays health, active project count, task status counts, execution counts, and background worker state.
- Uses a random bootstrap owner token held in memory and passed through the child process environment; it is not persisted in the desktop config or logs.
- Stores database and service logs under the OS user application-data directory.
- Binds the API only to `127.0.0.1`; dashboard calls use the local authenticated API.
- Added PyInstaller spec, PowerShell build script, and Windows build documentation.
- Added tests for loopback binding, source/frozen launch command construction, safe API path validation, and data directory resolution.

## Not delivered / not verified
- No `.exe` was built in this Linux environment.
- No Windows 10/11 runtime smoke test, MSI installer, Authenticode signature, auto-update, Windows service, or firewall integration.
- The companion uses a development bootstrap token that changes each desktop launch; identity/member sessions are preserved in SQLite.
- The desktop UI is a first operational shell, not the final complete command center.
- MCP integration with ChatGPT is not included.

## Security notes
- The API is hard-bound to loopback. Do not change the bind host to `0.0.0.0` without a separate deployment security design.
- The bootstrap token exists only in memory and the child process environment for the current desktop session. Local administrators/process-inspection-capable malware can still inspect process memory/environment; this is not a defense against a compromised OS account.
- Data and logs are stored in the current user's application-data directory. OS account protection and disk encryption remain the operator's responsibility.
