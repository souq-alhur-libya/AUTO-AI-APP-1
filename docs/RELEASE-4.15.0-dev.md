# AUTO AI APP 4.15.0-dev

## Scope
Read-only governance visibility for approved strategy-plan actions through the local MCP bridge.

## Added
- `get_plan_action_governance(plan_id)` reports plan identity/version/status and canonical SHA-256 digest.
- Per-action state indicates whether parent approval is missing, the action is unreviewed/rejected, its approval digest is stale, its approval expired, or its approval is current.
- Existing dispatch-intent state is visible without exposing requester identity, idempotency key, or internal comments.
- Tool metadata declares read-only, non-destructive, idempotent, closed-world behavior.

## Security boundaries
- All lookups are constrained to `AUTO_AI_TENANT_ID` from server settings; callers cannot override tenant scope.
- Unknown arguments are rejected.
- No MCP approval, rejection, handoff submission, cancellation, or execution tool was added.
- Actor identities, review comments, idempotency keys, raw plan JSON, and action acceptance details are not returned.
- The tool does not start execution; dispatch intents remain records only.

## Validation
- Automated tests: 167 passed.
- ZIP CRC: PASS; clean extraction: PASS; extracted test suite: 167 passed.
- Python compilation: PASS; UI JavaScript syntax check: PASS; SBOM JSON parse: PASS.

## Not included
Remote MCP hosting, ChatGPT account connection, real action execution, Windows EXE/MSI packaging, and Windows runtime testing.
