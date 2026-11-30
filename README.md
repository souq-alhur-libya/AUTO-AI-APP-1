# AUTO AI APP

**Version:** 4.16.0-dev

Local-first autonomous project command center (development MVP).

## Current scope
- Local FastAPI service with a server-configured single-tenant boundary.
- SQLite persistence and numbered, transactional migrations.
- Workspaces, projects, tasks, dependencies, ordered phases, persistent project memory, decision records, deterministic project triage, expert-role blueprints, versioned strategy plans, plan/action-level approval records, read-only plan diffs, progress-report imports, durable execution jobs, idempotency keys, and audit events.
- API-key protection for non-health endpoints.
- No paid APIs, hosted services, or mandatory cloud dependencies.

This is an early development MVP, not a production-ready multi-tenant service. Do not expose it to the public internet. The configured local owner token is an administrative bootstrap, not a substitute for production identity hardening, MFA, recovery, email verification, network-level abuse controls, or hardened deployment.

## Requirements
- Python 3.11+ (tested in this build environment with Python 3.13.5).
- Install dependencies: `python -m pip install -r requirements.txt`

## Run
Set a strong local token before starting:

- PowerShell: `$env:AUTO_AI_OWNER_TOKEN = 'replace-with-a-long-random-secret'`
- CMD: `set AUTO_AI_OWNER_TOKEN=replace-with-a-long-random-secret`

Then run: `python -m uvicorn app.main:app --host 127.0.0.1 --port 8765`

Open `http://127.0.0.1:8765/docs`. Send `X-Owner-Token` with API requests. Health check is public and reveals no secrets.

Database defaults to `./data/auto_ai.sqlite3`; override with `AUTO_AI_DB_PATH`.

## Strategy governance
- `POST /api/v1/projects/{project_id}/expert-team` creates a deterministic expert-role blueprint from current project state. It does not spawn LLM agents.
- `POST /api/v1/projects/{project_id}/plans` creates a versioned draft plan from ready tasks and blockers.
- `GET /api/v1/projects/{project_id}/plans` lists plan history.
- `GET /api/v1/projects/{project_id}/plans/{plan_id}/diff` compares a plan with its immediately preceding version (read-only).
- `POST /api/v1/plans/{plan_id}/decision` records an owner approval or rejection using a conditional state transition.
- `POST /api/v1/plans/{plan_id}/action-decision` records an immutable individual action decision, and only after the parent plan is approved.
- `GET /api/v1/plans/{plan_id}/approvals` returns the plan and action approval history.
- Plan/action approval records consent only; they do not execute actions, enqueue jobs, run shell commands, or send prompts to ChatGPT.

## Authorization policy foundation (3.7.0-dev)
- `GET /api/v1/security/permissions` returns the effective permissions of the authenticated local owner; client-supplied role values are ignored.
- `GET /api/v1/security/role-catalog` exposes the default-deny policy catalog for owner, project manager, reviewer, operator, and auditor.
- The policy primitive supports separation-of-duties checks when distinct, authenticated actor/requester identities are provided.
- **Not production RBAC:** role assignment is disabled. The current authenticator still provides one local owner token only; additional users, identity lifecycle, tenant membership, and enforcement of assigned roles require a future identity provider and membership store.

## Progress report ingestion
- `POST /api/v1/projects/{project_id}/reports/import` stores a pasted Markdown-style report and conservatively extracts checklist/bullet claims.
- `GET /api/v1/projects/{project_id}/reports` returns the imported reports and extracted findings.
- Reports are untrusted evidence: extracted statuses are not verified facts and never update task status or project progress automatically. A 100,000-character input limit applies.

## Recovery diagnostics (2.1.0-dev)
- `GET /api/v1/projects/{project_id}/recovery/diagnostics` provides a read-only integrity report for task phases, execution references, and dependency links.
- Detects dependency cycles with an iterative graph algorithm, dangling dependency references, and tasks progressing while prerequisites remain incomplete.
- Findings include severity and manual recommendations. This endpoint never repairs data, changes task status, or retries jobs.
- Dependency findings are scoped to the requested project and authenticated tenant.

## Windows desktop companion (4.16.0-dev)

A first local desktop companion is available at `app/desktop.py`. On Windows, build it with `packaging/windows/build.ps1`; details and limitations are in `packaging/windows/README.md`. The companion binds the engine to loopback only, generates its bootstrap owner token in memory, and stores data/logs under the user application-data directory. A signed installer and Windows runtime validation are not included in this development archive.

## Test
`python -m pytest -q`

## Safety boundaries
- Bind only to loopback (`127.0.0.1`) unless a security review explicitly approves another deployment.
- Never commit `.env`, database files, tokens, private reports, or user project data.
- A local background worker processes only two allow-listed job types: task status updates and project checkpoints. It records attempts, uses bounded retries with backoff, and recovers expired worker leases. It never executes arbitrary shell commands, browses websites, or sends prompts to other ChatGPT conversations.
- Multi-tenant schema groundwork exists, but user identity, tenant membership authorization, and cross-tenant penetration testing remain future work.

## Progress report reconciliation (0.7.0-dev)

Imported report claims can be compared with project tasks using the deterministic suggestions endpoint:

`GET /api/v1/projects/{project_id}/reports/{report_id}/suggestions`

Suggestions are advisory only. To accept or reject a finding, use:

`POST /api/v1/projects/{project_id}/reports/{report_id}/findings/{finding_id}/review`

Example body:

```json
{"decision":"accepted","task_id":"<same-project-task-id>","comment":"Verified by owner"}
```

A reported task status is applied only after an explicit accepted review with a same-project task ID. Cross-project links, duplicate reviews, and implicit status changes are rejected. The matcher is lexical and is not semantic AI.

## Archive intelligence (0.8.0-dev)
- `POST /api/v1/projects/{project_id}/archives/analyze` accepts a ZIP as base64 and performs static inspection without extracting or executing entries.
- `GET /api/v1/projects/{project_id}/archives/analyses` lists persisted analysis metadata.
- The inspector enforces compressed-size, entry-count, total-uncompressed-size, and compression-ratio limits; detects unsafe paths, duplicate paths, symlinks, likely secret filenames, and selected credential patterns in small text files.
- Only the analysis report and hashes are persisted; archive bytes are not stored.
- A clean result is not proof of safety. No automatic extraction, installation, execution, or release approval is performed.


## Release comparison (0.9.0-dev)
Analyze two ZIP archives for the same project, then compare their saved analysis manifests:

- `POST /api/v1/projects/{project_id}/archives/compare` with `baseline_analysis_id` and `candidate_analysis_id`.
- The comparison reports added, removed, modified, unchanged, and unverified paths.
- Sensitive-path changes and candidate findings prevent a positive promotion recommendation.
- This is a conservative manifest comparison, not a malware verdict or binary-equivalence proof.
- Archives are never extracted or executed by this feature.


## Project context recovery (1.2.0-dev)
- `POST /api/v1/projects/{project_id}/context-snapshots` captures a deterministic, tenant-scoped snapshot of project metadata, tasks, phases, dependencies, memory, decisions, plans, report metadata, archive-analysis metadata, and recent execution history.
- Snapshots are size-bounded to 2 MiB, SHA-256 verified, sequenced, and linked to the previous snapshot hash.
- `GET /api/v1/projects/{project_id}/context-snapshots` lists the snapshot chain; the detail endpoint verifies the stored snapshot hash.
- `GET .../{snapshot_id}/status` detects drift between a saved snapshot and current database state.
- `GET .../{snapshot_id}/bundle` exports a portable JSON restart bundle with a checksum and a manual ChatGPT resume prompt.
- `GET .../{snapshot_id}/resume` returns the state and copy-ready continuation prompt. The app does not send prompts to ChatGPT or automatically restore/overwrite project state. Imported bundle validation is available; controlled restore remains unimplemented and is tracked through review-only restore plans.


### Recovery diagnostics (1.2.0-dev)
`GET /api/v1/projects/{project_id}/recovery/diagnostics` returns a read-only assessment of blocked tasks, failed or possibly stale executions, queued jobs, and broken task/phase references. It never retries jobs or mutates project state.


### Recovery and retry assessment (1.3.0-dev)
The read-only endpoint `GET /api/v1/projects/{project_id}/recovery/jobs/{job_id}/retry-assessment` evaluates whether a failed job may be considered for a human-approved retry. It rejects unknown job types, exhausted or malformed retry budgets, missing project/task references, missing error details, and records that still carry a worker lease. It does not enqueue or execute retries.


### Restore review plans (1.4.0-dev)
Imported context bundles can now be converted into persisted, tenant-scoped review plans. The current implementation only proposes creation of missing tasks, skips existing IDs and unavailable phase references, and records a hash of the target baseline. It does not apply, overwrite, merge, or delete project data. No restore execution endpoint exists yet; a future implementation must verify baseline freshness, create and verify a backup checkpoint, and require explicit approval before a transactional apply.


### 1.5.0-dev
Controlled restore-plan review: explicit approval/rejection, baseline revalidation, and atomic pre-restore checkpoint creation. This version still does not apply imported records.


### Restore-plan human review (1.5.0-dev)
`POST /api/v1/projects/{project_id}/restore-plans/{plan_id}/review` accepts `{"decision":"approve"}` or `{"decision":"reject"}`. Approval revalidates the project baseline and creates a hash-linked context checkpoint in the same SQLite transaction before recording approval. If the baseline drifted, the plan is marked stale. This endpoint does **not** apply imported tasks or perform a restore.

### Controlled create-only restore apply (1.6.0-dev)
A restore plan can now be applied only after explicit approval. `POST /api/v1/projects/{project_id}/restore-plans/{plan_id}/apply` verifies the approved-plan SHA-256 digest, approval audit event, pre-restore context snapshot and its digest, and unchanged live project baseline. It then creates only the missing candidate tasks in one SQLite `BEGIN IMMEDIATE` transaction. The transaction includes all task inserts, a unique application-ledger row, plan closure, and audit event; any exception rolls back all of them. Repeated calls are idempotent. Existing records are never overwritten or deleted, and dependencies, phases, memory, decisions, external files, and attachments are not restored. The checkpoint is a project-context snapshot, not a full database or file backup.

## Worker reliability tests (2.2.0-dev)
The P16 test suite exercises concurrent job claims across 12 local worker instances, expired-lease reclamation with a new worker identity, and tenant-scoped claim isolation. These tests validate local SQLite transaction behavior; they do not substitute for multi-host PostgreSQL stress testing or Windows deployment validation.


## Identity foundation (3.8.0-dev)
- Added tenant-scoped user identities, memberships, and revocable session storage (migration 17).
- Passwords are stored as salted PBKDF2-HMAC-SHA256 hashes; raw passwords and session tokens are never persisted.
- Session helpers enforce active user and active tenant membership, bounded session lifetime, hashed bearer tokens, and revocation.
- Important boundary: these identity primitives are not yet wired into the general API authentication dependency. Existing API access remains the single local owner token; multi-user login and role-enforced endpoint authorization are not production-ready.


## Authentication and route-level authorization (4.0.0-dev)
The API accepts either the configured local-owner token or a tenant-bound bearer session. Members authenticate through `POST /api/v1/auth/login`, inspect the session with `GET /api/v1/auth/me`, and revoke it with `POST /api/v1/auth/logout`. Protected API routes now enforce an explicit permission from the role stored in the tenant membership; client-supplied roles are ignored. The local owner token maps only to the owner role. Owner-only member provisioning is available at `POST /api/v1/admin/members`; public signup remains disabled. See `docs/RBAC_MATRIX.md` for the permission boundary.

This is a verified local development RBAC milestone, not production identity hardening. MFA, account recovery, email verification, comprehensive actor-attributed audit events across all write operations, IP/network-level abuse controls, and external deployment hardening remain open. Persistent per-tenant email throttling blocks login after five failures in a 15-minute window for 15 minutes; a successful login resets the counter.


## Governance actor attribution (4.3.0-dev)
Plan and action approval decisions, plus handoff-intent creation/cancellation, record the authenticated membership user ID rather than a shared local-owner label. The governance hash-chain payload includes this actor ID. Legacy mutation routes are not yet fully converted; see `docs/STATUS.md`.


## Membership governance hardening (4.4.0-dev)
Member creation is now recorded in the tenant audit log with the authenticated actor, normalized email, and assigned role; passwords are never included. An owner cannot change their own role or membership status through member administration, reducing accidental lockout. Last-active-owner protections remain enforced, and member administration is covered by tenant-isolation tests.


## Owner member-management dashboard (4.7.0-dev)
The dark RTL dashboard now includes an owner-only member panel for member provisioning, listing, role changes, and membership suspension/revocation. Non-owners do not see the panel. The API remains authoritative and enforces tenant scope, owner authorization, last-active-owner protection, and self-change restrictions.

## Self-service session management (4.7.0-dev)
Authenticated members can inspect their own session metadata at `GET /api/v1/auth/sessions`, revoke one session with `DELETE /api/v1/auth/sessions/{session_id}`, or revoke all their tenant sessions with `DELETE /api/v1/auth/sessions`. The API never returns bearer tokens or token hashes. Revoking all sessions also ends the current session.


## TOTP multi-factor authentication (4.10.0-dev)
Active members can enroll an authenticator app from the security panel. Setup requires current-password verification and confirmation of a valid six-digit TOTP code. Once enabled, login requires `totp_code` in addition to email and password. MFA secrets are encrypted at rest with AES-256-GCM; configure a stable, high-entropy `AUTO_AI_MFA_ENCRYPTION_KEY` (at least 32 characters) through the runtime environment, never commit it, and back it up securely. Losing this key prevents decryption of enrolled MFA secrets. MFA is optional and recovery codes/email recovery are not implemented. Replayed TOTP counters are rejected.

## One-time MFA recovery codes (4.10.0-dev)
Members with TOTP enabled can generate ten 80-bit recovery codes after confirming their current password and a fresh authenticator code. The application stores only SHA-256 digests. Each recovery code can be used once in place of TOTP at login; regeneration invalidates all previous codes. The codes are displayed once and must be stored securely by the user. This is not email-based account recovery: verified email delivery and password-reset flows are not yet implemented.

## MCP bridge (4.16.0-dev)

A local, read-only MCP stdio server is included for MCP-capable clients:

```bash
python -m app.mcp_server
# or, after installing the package:
auto-ai-mcp
```

Configure `AUTO_AI_DB_PATH` and `AUTO_AI_TENANT_ID` exactly as for the local
application. The bridge exposes `get_dashboard_summary`, `get_health_diagnostics`,
`list_projects`, `list_project_tasks`, `list_project_activity`, and
`list_project_reports`. Project/task/activity/report tools return only minimal
metadata, cap result limits at 100, and scope every lookup to the configured
tenant. Activity omits actor identities and private event details; report reads
omit raw text and individual finding contents. It does not expose write operations, arbitrary SQL, shell
execution, arbitrary file access, or caller-selectable tenant IDs.
For ChatGPT connectivity, this local stdio process still needs a supported,
secure MCP host/transport arrangement; this release does not publish a remote
server or claim a working ChatGPT connection.
