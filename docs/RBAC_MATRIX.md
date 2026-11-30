# AUTO AI APP — RBAC Matrix (4.1.0-dev)

All protected API routes use default-deny permission dependencies. The API derives roles from the active tenant membership stored in SQLite. Client-provided role values are ignored. The legacy local owner token is mapped only to `owner`. Public signup is disabled.

| Role | Intended authority | Key restrictions |
|---|---|---|
| `owner` | Full administration, member provisioning, project and execution governance, backup/restore | Owner token or active owner membership required |
| `project_manager` | Read workspaces/projects; create/update project tasks and project content; propose plans | Cannot manage workspaces, approve plans, dispatch actions, or administer members |
| `reviewer` | Read project context and audit records; review and approve/reject plans and actions | Cannot create/update project tasks, dispatch, or administer members |
| `operator` | Read project/execution state; submit/cancel eligible dispatch intents | Cannot create projects/workspaces or approve plans/actions |
| `auditor` | Read project, plan, execution, security and audit information | Read-only; cannot mutate tasks, approve plans/actions, review restore plans, dispatch, or provision members |

## Permission families

- `workspace.read`, `workspace.manage`
- `project.read`, `project.create`, `project.update`, `project.archive`
- `task.read`, `task.create`, `task.update`
- `plan.propose`, `plan.review`, `plan.approve`, `plan.reject`
- `action.review`, `action.approve`, `action.reject`
- `dispatch.submit`, `dispatch.cancel`
- `execution.read`, `execution.manage`
- `audit.read`, `security.read`, `security.manage`, `backup.manage`

## Important boundaries

1. Plan/action/restore approval endpoints check both the route-level review permission and the specific approve/reject permission derived from the requested decision.
2. `security.manage` is owner-only and gates member provisioning.
3. Session validation checks token digest, expiry, user status, and active tenant membership on each protected request.
4. Existing application data and audit rows created before 4.0.0-dev are not rewritten. Many historical write paths still record the legacy actor label `local-owner`; comprehensive actor-attributed audit events are a remaining task.
5. Persistent per-tenant email throttling applies after five failed attempts in 15 minutes, with a 15-minute lockout. It is not a substitute for IP/network abuse controls.
6. This is not yet production-ready identity security: MFA, recovery, email verification, comprehensive actor-attributed audit events, and operational hardening remain incomplete.


## Actor attribution update (4.1.0-dev)
New governance decisions and handoff-intent lifecycle events persist authenticated session user IDs. Historical events and remaining legacy mutation endpoints retain their original actor values and are not retroactively rewritten.
