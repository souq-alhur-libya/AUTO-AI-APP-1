## 4.10.0-dev — email verification and password recovery

- Added migration 23 and tenant-bound, purpose-bound, expiring one-time account action tokens. Only token SHA-256 digests are stored.
- Added authenticated email-verification request and public token-confirmation endpoints.
- Added privacy-preserving password-reset request and one-time confirmation endpoints. Password reset revokes every active session for the global identity and does not disable MFA.
- Added optional standard-library SMTP delivery with STARTTLS by default, environment-only credentials, per-purpose issuance throttling, and token invalidation on delivery failure.
- Added `.env.example`, account security UI for email verification and password recovery, and release documentation. No paid mail provider or external SMTP service is bundled.
- Real SMTP delivery is not verified; integration tests use a controlled sender stub. Email verification is recorded but not yet mandatory at login.
- Validation: 148 automated tests before final clean-extraction release verification.

## 4.7.0-dev — owner member-management dashboard

- Added an RTL dashboard panel for listing, creating, and managing tenant members.
- Connected role and membership status changes to the existing owner-only API.
- Hides the panel for non-owners; server-side authorization remains the security boundary.
- Signed-in owner controls are disabled for self role/status changes to prevent avoidable lockout.

## 4.4.0-dev — safer tenant membership governance

- Member creation now produces a tenant-scoped audit event attributed to the authenticated actor. Passwords are excluded from audit details.
- Self role/status changes are rejected to reduce accidental lockout; another owner must manage that account.
- Existing last-active-owner protection remains in place.
- Member administration is verified as tenant-scoped; cross-tenant users cannot be listed or modified.
- Validation: 132 automated tests passed; release archive checks are recorded below.

## 4.4.0-dev — tenant member administration

- Added owner-only tenant member listing, role updates, and membership status changes.
- Membership role changes take effect on existing sessions because authorization reloads the current membership role.
- Suspending/revoking a membership revokes its active sessions immediately.
- Prevented demotion or suspension of the last active owner.
- Added actor-attributed audit events and safe fallback for authenticated actor resolution.
- Validation: 129 tests passed; Python compileall and JavaScript syntax checks passed.

# AUTO AI APP — Status

Current development version: **4.16.0-dev**.

This increment adds route-level role enforcement, owner-only member provisioning, persistent login throttling, and integration tests for the principal role boundaries. Plan approvals remain governance records and do not automatically execute external actions. A source-level Windows desktop companion and PyInstaller build recipe now exist; a signed installer and native Windows smoke test remain outstanding. ChatGPT MCP integration remains unimplemented.

# AUTO AI APP — Engineering Status

**Historical baseline:** 4.10.0-dev  
**Status:** Development MVP with route-level RBAC and actor-attributed governance decisions; not production-ready.

## Verified in this build
- Local FastAPI service and dashboard shell.
- SQLite persistence with transactional numbered migrations 1–23.
- Workspaces, projects, tasks, ordered phases, task dependencies, project memory, decision records, deterministic triage, expert-role blueprints, versioned draft plans, and human approval records.
- Durable execution queue with idempotency, atomic worker claims, leases, attempt history, bounded retries, and backoff. Expired leases close interrupted attempts; checkpoint creation is idempotent across crash/retry boundaries.
- Allow-listed job handlers only; no arbitrary code execution.
- Conservative progress-report import, SHA-256, lexical task suggestions, explicit human review, and audited task-state reconciliation.
- Defensive ZIP inspection without extraction or execution, with size/count/ratio limits and suspicious path/secret indicators.
- Tenant/project-scoped ZIP analysis records and read-only manifest comparison across saved analyses.
- Project context snapshots containing tasks, phases, dependencies, memory, decisions, plan metadata, report metadata, archive metadata, and recent execution history.
- Snapshot SHA-256 integrity checks, monotonic sequence numbers, previous-snapshot hash linkage, and live-state drift detection.
- Portable JSON restart-bundle export and manual ChatGPT resume prompt generation; no automatic external submission.
- Read-only imported restart-bundle preview with envelope/state SHA-256 verification, schema/size checks, live-context comparison, project identity drift reporting, task conflict detection, and tenant isolation.
- 79 tests pass in the available Python 3.13.5 environment for build 2.6.0-dev.

## 2.6.0-dev additions
- Authenticated read-only `/api/v1/health/diagnostics`: SQLite `quick_check`, migration state, tenant-scoped queue state counts, expired/missing lease counts, and worker liveness. Uses a read-only database connection and omits project content, tenant identifiers, exception strings, and local paths.
- Migration 13 enforces one checkpoint row per execution job. A retry after the checkpoint transaction committed but before job completion returns the existing checkpoint.
- Subprocess crash injection verified recovery after abrupt process exit (`os._exit`) at the checkpoint-commit boundary: first attempt marked failed, second attempt succeeded, and exactly one checkpoint remained. This is at-least-once execution with an idempotent supported handler, not a universal exactly-once guarantee.

## Not yet verified / not implemented
- Windows-native execution on the user's device.
- Python 3.14 compatibility matrix and fully hash-pinned dependency lock.
- Tenant-wide mandatory MFA, public signup/invitations, MFA policy enforcement, and production SMTP delivery monitoring.
- Independently spawned AI agents and LLM orchestration.
- Official ChatGPT MCP integration and permissions in the user's account.
- Plan-to-execution orchestration with per-action approval and rollback.
- Source-code malware analysis, package vulnerability scanning, and safe isolated extraction.
- Restore scope is currently limited to approved create-only task insertion. Full database restore, merge/conflict resolution, phases, dependencies, memory, decisions, and external file/attachment restoration are not implemented.
- Backup restoration drills, disaster recovery targets, and multi-host/PostgreSQL stress, power-loss/kernel-crash, Windows smoke tests, and disaster-recovery drills.

## Safety
Run on loopback only. Do not expose the development server to the public internet or use it for sensitive production data. ZIP inspection is static triage, not a malware verdict or a guarantee that a release is safe. Snapshots are recovery references, not backups of original uploaded files or external artifacts.

## 1.2.0-dev update — 2026-11-30

P14 progress: restart-bundle preview is implemented as a read-only operation. It verifies envelope and snapshot hashes, checks supported format/version and bounded payload size, compares imported context with the target project's live context, reports project identity drift and task ID/content conflicts, and remains tenant-scoped. It does not restore, merge, or overwrite records. Full restore/merge remains unimplemented and requires a separate explicit approval and conflict-resolution workflow.

Validation: 37 tests passed in the available Python 3.13.5 environment; this remains a local development MVP, not a production-ready Windows installer or ChatGPT app.


## 1.2.0-dev — P15 recovery diagnostics
- Added a read-only diagnostics endpoint for blocked tasks, failed/running/queued jobs, and broken task/phase references.
- Findings include severity and conservative recommendations. No automatic retry or task mutation is performed.
- Test suite: 39 passed in the development environment.
- Still not production-ready: production authentication/RBAC, Windows validation, actual restore/rollback workflow, MCP integration, and full installer remain open.


## 1.3.0-dev update — P15 retry readiness (partial)
- Implemented a read-only retry assessment endpoint for individual execution jobs.
- Eligibility is restricted to `task.update_status` and `project.create_checkpoint`; all other job types require human review and are ineligible.
- Exhausted/malformed retry budgets, missing project/task references, missing last-error detail, non-failed states, and outstanding worker leases block eligibility.
- No retry scheduling, job mutation, task mutation, or worker invocation occurs in this endpoint.
- Automated API tests cover positive eligibility, exhaustion, unknown types, missing errors, worker leases, tenant isolation, and read-only behavior.
- P15 remains partial: no automated replanning or retry execution/approval workflow exists yet. P14 restore/merge remains incomplete.


## 1.4.0-dev update — P14 restore planning
- Persisted tenant-scoped restore review plans for validated context bundles.
- Proposal scope is create-only for absent tasks; same-ID tasks and unavailable phase references are skipped.
- Captures the current project-state SHA-256 baseline and source bundle SHA-256.
- No restore writes, overwrite, delete, merge, or execution API is implemented.
- Future apply gate: baseline freshness check, verified pre-restore backup checkpoint, explicit human approval, transactional writes, audit event, and rollback test.


Validation update for 1.4.0-dev: 47 API tests pass. Restore-plan detail checks the current live-state SHA-256 against the captured baseline and reports drift without changing the plan or project. This is still a review-only feature; no restore apply endpoint exists.


## 1.5.0-dev — P14 controlled review checkpoint
- Human approve/reject endpoint for persisted restore plans.
- Approval verifies the original project baseline inside an immediate transaction and creates a hash-linked context checkpoint atomically.
- Rejection records an audit event without project mutation.
- No imported task is created or updated; restore execution remains intentionally unsupported.

Validation update for 1.5.0-dev: 51 API tests pass. Approval is recorded only after a transactionally-created, hash-linked pre-restore context checkpoint and a fresh baseline check. A changed baseline marks the plan stale. Rejection records a decision without a checkpoint. No imported task data is applied.


## 1.6.0-dev update — P14 controlled create-only apply
- Added a transactional application ledger and an immutable-at-approval SHA-256 digest of the approved plan content.
- Added an apply endpoint gated by explicit approval, verified approval audit record, verified pre-restore context checkpoint, unchanged live baseline, and unchanged approved-plan digest.
- Only absent tasks are created; existing IDs, invalid fields, foreign phase references, and conflicting IDs are rejected. No overwrite, delete, dependency merge, or non-task import is performed.
- Task inserts, application ledger, plan closure, and audit event commit together in one `BEGIN IMMEDIATE` transaction. Fault injection confirms all-or-nothing rollback. Repeated apply calls are idempotent.
- Validation: 56 tests pass; Python compilation passes in the available Python 3.13.5 environment.
- Important limitation: the checkpoint is a project-context snapshot, not a complete SQLite backup or backup of uploaded files. Windows, MCP, production auth/RBAC, and full disaster-recovery validation remain unverified.


## P16 reliability baseline (2.2.0-dev)
- Automated tests cover concurrent claims across 12 worker instances, expired lease reclamation, and tenant-scoped claims.
- These are SQLite local-process/thread tests, not multi-host or PostgreSQL stress tests.
- Process-kill/crash injection, backup restore drills, and Windows smoke tests remain open.


## P16 reliability update (2.3.0-dev)
- Added offline SQLite backup creation using SQLite's online backup API, followed by `PRAGMA integrity_check` and SHA-256 calculation.
- Added backup verification with optional expected-hash pinning.
- Added create-only restore to a new database path; existing destinations are never overwritten. Restore validates the backup hash/integrity before copying and checks integrity again after restore.
- Added round-trip recovery, post-backup mutation, hash-mismatch, and destination-collision tests.
- Validation: 69 tests pass in Python 3.13.5. This is a tested local SQLite backup/restore primitive, not yet an automated scheduled backup service, encrypted/offsite backup, or production disaster-recovery drill. Stop application workers and keep the restored DB separate until manually validated before switching.


## P21 / P16 reliability update (2.4.0-dev)
- Added an opt-in local BackupManager over the existing SQLite online-backup primitive. It creates timestamped backups and atomic JSON sidecar manifests containing UTC creation time, source basename, caller-supplied schema version, size, SHA-256, and integrity status; no credentials are recorded.
- Added a single-run exclusive lock. Existing locks are not auto-removed because they may represent an active run; stale locks require operator review.
- Added verified backup history. Missing, malformed, path-tampered, or hash-mismatched manifests are excluded.
- Added retention planning in dry-run mode and a separate explicit-approval gate for deletion. Only verified manifest-backed backups are candidates; the newest verified backup is preserved even when older entries are removed.
- This manager is opt-in and has no background scheduler, encryption, offsite replication, automatic stale-lock recovery, or live-database cutover. Retention deletion is irreversible; keep independent copies.
- Validation: 73 tests pass in the available Python 3.13.5 environment. Windows and process-kill recovery tests remain open.


## P16 crash-recovery update (2.5.0-dev)
- Added read-only backup-lock diagnostics: clear, active, stale-candidate, malformed, or active/unverifiable. PID liveness is checked conservatively; permission/unknown OS errors are never treated as proof of a dead process.
- Added a real subprocess abrupt-exit test (`os._exit`) that bypasses context-manager cleanup, confirms the lock remains, detects the dead owner, and verifies backup startup refuses to proceed.
- Stale locks are intentionally not auto-deleted. Operator review is still required because PID reuse, clock changes, and filesystem semantics can make automated lock repair unsafe.
- Validation target: actual subprocess crash simulation on the current development host; not a power-loss, kernel crash, multi-host, or Windows crash-recovery certification.


## 2.7.0-dev — worker lifecycle hardening

Validation: 81 tests passed; Python compilation passed in the available Python 3.13.5 environment.
- Cooperative shutdown now reports whether the worker thread actually exited before the timeout; diagnostics distinguish running/stopping/stopped and expose bounded, non-sensitive lifecycle metadata.
- Application shutdown uses a 10-second bounded wait and logs if the worker remains active; it does not claim that an in-flight handler was cancelled. Lease expiry/recovery remains the durable fallback.
- Finalization is fenced by the current worker ID and running state. A stale worker cannot finalize a reclaimed job or write a false completion audit event.
- Validation target: local Python 3.13.5 tests; this does not certify Windows service shutdown, forced process termination, or multi-process host supervision.

## 2.8.0-dev — conservative startup recovery and shutdown admission gate
- Added startup reconciliation before the worker starts. It preserves unexpired leases, reports eligible expired leases for normal worker reclamation, and terminalizes only expired jobs whose retry budget is exhausted.
- Reconciliation is tenant-scoped and updates exhausted running attempts and jobs transactionally. It does not steal valid leases, replay handlers, or infer exactly-once execution.
- Added an owner-protected runtime recovery summary endpoint with bounded counts and worker lifecycle state; no payloads, secrets, or local paths are exposed.
- Application lifespan now closes the job-admission gate before worker shutdown. New execution requests are rejected with HTTP 503 while shutdown is in progress.
- Validation: 83 tests passed on the available Python 3.13.5 host. Windows execution, power-loss recovery, and multi-process supervision remain unverified.

## 3.0.0-dev — command-center dashboard aggregation

Implemented:
- Authenticated tenant-scoped dashboard summary endpoint.
- Aggregated active project, task-state, and execution-state counters.
- Recent project summaries and worker state surfaced to the existing Arabic RTL dashboard.
- Runtime panel distinguishes job admission state and displays running/failed executions plus blocked/completed tasks.
- API coverage for authorization and cross-tenant isolation.

Verification: 85 tests passed in the source tree and the same suite is rerun after clean extraction. The UI remains a lightweight local dashboard, not yet the final desktop command-center experience.

## 3.1.0-dev — project workspace UI
- Implemented project selection and detail workspace, phase/task creation, task-to-phase assignment, strategy progress summary, and display of deterministic expert-team role suggestions.
- Extended the task-list response with `phase_id`; no schema migration was needed.
- Added API/UI tests for phase assignment, rejection of a foreign project's phase, and served workspace controls.
- UI uses safe DOM text insertion for database-derived strings and keeps the owner token in memory only.
- Remaining: dependency editing, plan approval UI, memory/checkpoint browser, robust login/RBAC, Windows packaging/testing, ChatGPT MCP integration, dynamic LLM agents, and production multi-tenant authentication.


## 3.4.0-dev update
- Plan version comparison is read-only and compares action fingerprints with the immediately preceding version.
- Parent-plan decisions and individual action decisions are separately recorded. Individual action review is allowed only after the parent plan is approved.
- Action decisions are immutable per plan/action fingerprint and tenant-scoped. They do not enqueue or execute work.
- Plan decision writes use a conditional state transition inside a write transaction to reject duplicate concurrent decisions.
- UI exposes diff summaries and approval history.
- Validation in this environment: 95 automated tests passed. Windows packaging, ChatGPT MCP integration, production identity/RBAC, and real multi-user tenant authentication remain unimplemented.


## 3.5.0-dev update
- Introduced a persistent handoff-intent ledger for approved plan actions.
- Handoff intent state is limited to `ready` and `cancelled`; it is not an executable queue.
- Creation requires parent-plan approval and an approved action-level decision.
- Idempotency and unique constraints prevent duplicate handoff records; cancellation is terminal.
- No dispatch worker, shell execution, arbitrary code execution, or external side effect is enabled.


## 3.6.0-dev update
- Action approvals are bound to the canonical plan digest and expire after 30 days.
- Handoff creation checks the current plan digest and approval expiry before creating a non-executable intent.
- Governance decisions and handoff lifecycle events are linked in a tenant-scoped SHA-256 audit chain with an integrity-verification endpoint.
- The audit chain is tamper-evident, not cryptographically protected against a privileged database operator; no external immutable archive is configured.
- Verified scope remains local SQLite and the available Python test environment. Windows packaging, production identity/RBAC, PostgreSQL deployment, and ChatGPT MCP integration remain incomplete.


## 3.8.0-dev authorization boundary
The application now contains a tested default-deny role policy catalog and separation-of-duties decision primitive. The current security model still authenticates one local owner token only. No role can be assigned to another person, and no client-supplied role is trusted. Production RBAC requires a real identity provider, principal records, membership/assignment management, revocation, and authorization integration on every protected operation.


## 3.8.0-dev identity foundation boundary
Migration 17 adds `app_users`, `tenant_memberships`, and `user_sessions`. Passwords use salted PBKDF2-HMAC-SHA256 (310,000 iterations); session bearer tokens are stored only as SHA-256 digests, expire within 1–30 days, and can be revoked. Session validation requires an active user and active membership in the requested tenant.

This was an identity-storage and session-primitive foundation. In 3.9.0-dev, protected API routes began accepting tenant-bound bearer sessions as well as the legacy owner token. Per-role authorization was subsequently implemented in 4.0.0-dev.


## 4.0.0-dev — route-level RBAC and controlled member provisioning
- Added default-deny permission dependencies to all protected API routes; public health and explicit authentication endpoints remain separately scoped.
- Authenticated session roles are loaded from the database. Client-provided role values are ignored. The legacy local owner token maps only to the owner role.
- Enforced read/write/review/approval/dispatch/execution/audit/security/backup permissions by route, including decision-specific approval/rejection checks.
- Added owner-only member provisioning through `POST /api/v1/admin/members`; public signup remains disabled.
- Added migration 18 for persistent login throttling keyed by a SHA-256 email fingerprint and tenant. Five failed attempts within 15 minutes trigger a 15-minute lockout; a successful login clears failures.
- Added API tests proving project-manager limits, reviewer approvals, operator restrictions, auditor read-only behavior, owner-only provisioning, denial of restore approvals by auditors, persistent login throttling, and lockout expiry.
- Validation: 124 tests pass; Python compilation and JavaScript syntax checks pass.
- Remaining: MFA, account recovery, email verification, robust actor-attributed audit events, full tenant administration/invitation flows, IP/network-level abuse controls, and production hardening. Do not expose the development server publicly or treat this release as production-ready.


## 4.3.0-dev — governance actor attribution
- Plan approvals, action approvals, handoff-intent creation, and handoff-intent cancellation now record the server-authenticated user ID in their actor/requester/canceller fields and corresponding general audit events.
- Governance-chain payloads for these operations include the authenticated actor ID, binding the actor identity into the event hash.
- The local owner-token path remains explicitly represented as `local-owner`; bearer-session roles are never inferred from client-supplied identity fields.
- Added an integration assertion proving reviewer approval records the authenticated membership user ID rather than `local-owner`.
- Remaining: actor attribution for legacy project/task/report/archive/restore writes, worker/system actor separation, MFA, recovery, email verification, and production hardening.

## 4.3.0-dev update
Core API audit writes now derive the actor from the server-authenticated request principal for workspace/project/task/phase creation, job enqueue, expert-team and plan creation, report/archive workflows, context snapshots, and restore-plan review/apply lifecycle. Background worker events remain explicitly attributed to `local-worker`, distinguishing automated execution from the human requester. Remaining review: propagate a durable requester identity into execution job records and worker audit events, then review non-core audit writes and route coverage.
- Migration 19 adds `execution_jobs.requested_by`; queued jobs retain the authenticated principal ID, while worker lifecycle audit events remain attributed to `local-worker` and include the requester ID plus worker ID in structured details.

## 4.7.0-dev — self-service session management
- Added tenant-scoped session listing, single-session revocation, and revoke-all.
- Responses do not expose bearer tokens or token hashes.
- Audit events record self-service revocation.
- Revoke-all invalidates the caller's current session as well.

## 4.7.0-dev — self-service password change
- Added authenticated password change with current-password re-verification.
- Successful change revokes all tenant-scoped sessions for the account; user must sign in again.
- Added audit event without password material; added unit and API integration coverage.
- Email verification, email-based recovery, MFA/TOTP, and recovery codes remain unimplemented.

## 4.10.0-dev security notes
- The MFA encryption key is an operator-managed secret, not generated or persisted by the app. Set `AUTO_AI_MFA_ENCRYPTION_KEY` to a stable high-entropy value of at least 32 characters before enabling MFA.
- Losing the key makes encrypted TOTP secrets unavailable. Back up the key separately from the database and do not rotate it without a planned re-encryption migration.
- Recovery codes, account recovery, verified email delivery, and mandatory tenant-wide MFA policy are still open.

## 4.10.0-dev — one-time MFA recovery codes
- Migration 22 adds per-user recovery-code digests; plaintext is never persisted.
- Ten 80-bit codes can be generated after current-password and fresh-TOTP verification. Each code is atomically consumed once at login; replay is rejected.
- Regeneration invalidates all previous codes. Login throttling applies to recovery-code attempts.
- Arabic RTL UI now supports recovery-code login and one-time display of newly generated codes.
- Verified from clean ZIP extraction: 143 automated tests, Python compileall, and JavaScript syntax check pass.
- Still open: verified email delivery and password-reset flow, public signup, tenant-wide mandatory MFA policy, Windows packaging, and ChatGPT MCP integration.


## 4.13.0-dev — Windows desktop companion foundation

- Added a Tkinter desktop shell that starts/stops the local FastAPI engine, shows service health and authenticated dashboard metrics, and writes service logs under the user data directory.
- Generates a random bootstrap owner token in memory; it is passed only to the child process environment and is not written to disk.
- Server binds explicitly to `127.0.0.1`; the desktop shell rejects unsafe API paths and uses bounded local HTTP requests.
- Added Windows PyInstaller spec and PowerShell build script. This is a source/build foundation only: no Windows executable was produced or executed in this Linux build environment, and no code signing/MSI installer is included.

## 4.13.0-dev — read-only MCP bridge
- Added a minimal MCP JSON-RPC stdio server and two tenant-scoped read-only tools.
- Caller-supplied tenant overrides and arbitrary tool arguments are rejected.
- No write, shell, arbitrary SQL, or arbitrary filesystem capabilities are exposed.
- ChatGPT remote connectivity and a secure hosted transport remain unimplemented.


## 4.13.0-dev — scoped MCP project and task reads
- Added tenant-scoped `list_projects` and `list_project_tasks` read-only tools.
- Excludes project descriptions and task details; validates arguments and caps result sets at 100.
- Added cross-tenant isolation and argument-rejection tests.
- No remote transport, write tools, or ChatGPT connection is claimed.

## 4.15.0-dev — scoped MCP activity and report reads
- Added `list_project_activity` with project existence checks and tenant-scoped event joins. Actor identifiers and private `details_json` are never returned.
- Added `list_project_reports` with safe metadata and finding counts only; raw report text and finding contents are excluded.
- Both tools reject unknown arguments, require a project ID, cap limits at 100, and carry read-only MCP annotations.
- Added cross-tenant, sensitive-data exclusion, catalog, and invalid-argument tests.
- Remote ChatGPT MCP transport and write/approval tools remain out of scope and are not claimed.


## 4.15.0-dev — read-only plan action governance via MCP

- Added `get_plan_action_governance(plan_id)` to the local MCP catalog.
- Reports the configured-tenant plan version/status and canonical SHA-256 digest.
- Reports per-action approval state: parent plan not approved, not reviewed, rejected, stale digest, expired, or approved and current.
- Reports internal dispatch-intent state only; it never creates, approves, cancels, submits, or executes an action.
- Excludes reviewer/requester identities, comments, idempotency keys, private action acceptance details, and raw plan JSON.
- Tenant scoping is enforced in SQL; unknown arguments are rejected; tool is annotated read-only and non-destructive.
- Validation: 167 automated tests passed; clean extraction, ZIP CRC, Python compilation, and UI JavaScript syntax checks are required for release.
- Limitations remain: MCP is local stdio only; remote hosted transport and real ChatGPT connection are not implemented. No Windows EXE/MSI or Windows runtime validation is claimed.


## 4.16.0-dev — read-only governance audit-chain verification
- Added `get_governance_audit_chain_status` to the local MCP tool catalog. It verifies tenant-scoped SHA-256 event links and returns integrity status without event payloads, actor identities, or comments.
- The response explicitly documents the limitation: hash-chain verification detects edits and broken links, but cannot prove that a privileged database operator did not delete the tail or rewrite the entire chain.
- Fixed API verification counters to use event sequence position rather than assuming SQLite row IDs are contiguous; includes the underlying event ID separately.
- Added tests for valid chain verification, payload privacy, tamper detection, tenant isolation, and read-only tool annotations.
- Validation: 169 automated tests passed; clean extraction, archive CRC, Python compilation, and UI JavaScript syntax checks passed.
- Remaining publication blockers: no signed Windows installer or Windows runtime test, no remote MCP transport/ChatGPT connection, no independent external immutable audit anchor, and no production deployment penetration test.
