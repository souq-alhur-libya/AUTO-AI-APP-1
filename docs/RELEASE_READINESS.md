# Release readiness — AUTO AI APP

**Reviewed build:** 4.16.0-dev  
**Decision:** Verified development package; **not approved for public production deployment**.

## Verified in this build

- 169 automated tests pass from a clean extraction of the release ZIP.
- ZIP CRC validation and clean extraction pass.
- Python compilation, frontend JavaScript syntax, and SBOM JSON parsing pass.
- Runtime dependencies have a concise pinned `requirements.txt`; the fuller environment closure is recorded in `requirements-lock.txt`.
- The local MCP server exposes only explicitly catalogued tools; current additions are read-only and tenant-scoped.
- The Windows companion source binds its API to loopback and keeps its bootstrap token in process memory.

## Production release blockers

| Area | Current evidence | Required before public release |
|---|---|---|
| Windows distribution | PyInstaller spec and PowerShell build script only | Build on supported Windows versions, test install/upgrade/uninstall, sign executable, produce and test installer |
| MCP / ChatGPT | Local stdio server only | Implement authenticated remote transport, origin/access controls, deployment hardening, and a real ChatGPT connection test |
| Tenant isolation | Tenant predicates and automated tests | Independent cross-tenant security review and penetration tests across every API, worker, backup, and restore path |
| Database | Local SQLite migrations | Define supported production database topology, concurrency policy, backup/restore RPO/RTO, and tested migration/rollback plan |
| Identity | Local owner bootstrap and tenant sessions/MFA primitives | Production identity lifecycle, enrollment/recovery operations, MFA enforcement policy, secure secret rotation, and abuse controls |
| Audit integrity | Tenant-scoped SHA-256 hash chain | External immutable checkpoints/signatures and operational monitoring; local hash chains alone cannot prove privileged deletion did not occur |
| Operations | Local health and logs | Structured production logs, metrics, alerting, incident runbooks, retention policy, and tested recovery procedures |
| Email | Optional SMTP implementation | Verify real delivery, TLS configuration, sender/domain authentication, bounce handling, and reset/verification workflows |
| Supply chain | Version-pinned lock and CycloneDX SBOM | Add artifact hashes/platform-specific locks, dependency vulnerability scanning, license review, and signed release provenance |
| UX / accessibility | Local HTML/JS UI with syntax checks | Browser/device QA, RTL/LTR review, keyboard/screen-reader checks, and usability testing |

## Safe release posture

- Suitable for continued local development and controlled local evaluation with a strong owner token.
- Keep the API bound to `127.0.0.1`; do not expose the development server directly to the public internet.
- Do not describe this package as a production-ready multi-tenant SaaS, a connected ChatGPT app, or a signed Windows installer.
- Do not store real customer data until backup, restore, access control, encryption, and operational controls are independently validated.

## Release acceptance rule

A production release requires closure and evidence for every blocker above, or a formally approved scope-specific exception with documented risk ownership. A passing unit/integration test suite alone is not production certification.
