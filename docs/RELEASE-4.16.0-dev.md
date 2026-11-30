# AUTO AI APP 4.16.0-dev

## Scope
Read-only verification of the tenant-scoped governance audit hash chain, plus a correctness fix to audit verification sequence counters.

## Added
- MCP tool `get_governance_audit_chain_status` verifies each event hash and previous-hash link for the configured tenant.
- The tool returns only validity, checked event count, failure sequence/event ID when applicable, and the current head hash on success.
- No event payload, actor identity, review comment, or raw audit record is exposed.
- The tool is annotated read-only, non-destructive, idempotent, and closed-world.
- API verifier now reports the broken event's sequence position instead of assuming database row IDs are contiguous.

## Security and integrity limitations
- Caller-supplied tenant arguments are rejected; all reads use the server-configured tenant.
- The verifier detects modified payloads, modified hashes, and broken previous-hash links.
- A local hash chain alone cannot prove that a privileged database operator did not delete tail records or rewrite the entire chain. Independent immutable anchoring or externally retained signed checkpoints are not implemented.
- No repair, truncation, re-hashing, approval, handoff, or execution action is exposed.

## Validation
- Automated tests: 169 passed.
- Python compileall: PASS.
- UI JavaScript syntax: PASS.
- SBOM JSON parse: PASS.
- ZIP CRC and clean-extraction retest: PASS; extracted test suite: 169 passed.

## Not included
Remote hosted MCP transport, ChatGPT account connection, signed Windows EXE/MSI, Windows runtime validation, external immutable audit anchoring, and production penetration testing.
