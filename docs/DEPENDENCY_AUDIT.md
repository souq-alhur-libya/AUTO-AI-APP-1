# Dependency and license audit — 2026-11-30

## Build environment observed
- CPython 3.13.5
- SQLite 3.46.1 (Python standard-library module `sqlite3`)
- FastAPI 0.128.2 — MIT
- Uvicorn 0.48.0 — BSD-3-Clause
- pytest 9.0.2 — MIT
- HTTPX 0.28.1 — BSD-3-Clause (test client dependency)
- Transitive dependency closure: 21 distributions; exact versions and best-effort SPDX license identifiers are recorded in `requirements-lock.txt` and `SBOM.json`.

`requirements-lock.txt` is a version-only lock generated from installed distribution metadata in this environment. It does not yet contain artifact hashes and is not a cross-platform lock for all Windows/Python targets. License identifiers are derived from installed metadata/classifiers and should be rechecked against each distribution's bundled license file before redistribution.

## Architecture decisions
- SQLite is built into Python; no database server or subscription is required.
- No Redis, hosted database, external LLM API, or paid SaaS is required by this MVP.
- MCP SDK is intentionally absent from the required dependency set; integration will remain an optional adapter and must receive a separate version/license/security review before inclusion.
- Frontend uses plain HTML/CSS/JavaScript and browser APIs only.

## License caveats
- Review the license files shipped with each exact distribution before redistribution.
- `requirements-lock.txt` includes transitive dependencies; update this audit whenever the lock changes.
- The project MIT license applies to project-authored code, not third-party dependencies.

## Free-operation boundary
The application can run locally without metered services. It still consumes the user's hardware, electricity, storage, and potentially internet bandwidth for optional integrations. ChatGPT service access and any external model provider are outside this project's free-software guarantee.
