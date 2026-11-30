# AUTO AI APP 4.6.0-dev — Session management

## Scope
- Added tenant-scoped session listing for the authenticated account.
- Added revocation of one owned session by opaque session ID.
- Added revocation of all sessions for the authenticated user in the active tenant.
- Session responses expose timestamps and status only; bearer tokens and token hashes are never returned.
- Session revocation events are recorded in tenant audit events.

## Security boundaries
- These endpoints require an authenticated session and `security.read` permission.
- A user can only list or revoke sessions matching their own user ID and active tenant.
- Revoking all sessions includes the current session, so the caller must authenticate again.
- Local owner-token authentication cannot use self-session management endpoints.

## Verification
- Pytest: 134 passed.
- Python compileall: PASS.
- Node JavaScript syntax check: PASS.
- ZIP CRC and clean-extraction test are performed on the release archive.
