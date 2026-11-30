# AUTO AI APP 4.9.0-dev — one-time MFA recovery codes

## Delivered
- Migration 22 adds tenant-independent per-user one-time recovery-code storage, with SHA-256 digests only and per-user unused-code index.
- Generates ten cryptographically random 80-bit recovery codes. Plaintext is returned once at generation and is never persisted or written to audit logs.
- MFA login accepts either a fresh TOTP code or one unused recovery code after password verification. Recovery-code consumption is an atomic conditional update inside the login transaction.
- Codes are single-use; replays fail. Regeneration requires current password plus a fresh, non-replayed TOTP code and invalidates every prior code.
- Added a count-only status endpoint and a one-time regeneration endpoint, both under `security.self`.
- Updated Arabic RTL login and security UI to accept recovery codes and display newly generated codes once.

## Security and operational boundaries
- Recovery codes contain 80 bits of randomness each. Only SHA-256 digests are stored; login throttling remains active for invalid recovery attempts.
- Store displayed codes in a secure password manager or offline location. They cannot be retrieved later; generate a replacement set if lost, while still authenticated with TOTP.
- This is MFA fallback, not full email-based account recovery. Verified email delivery, password-reset tokens, MFA tenant-wide enforcement, and administrator-assisted recovery policy remain open.
- Email addresses are still provisioned by an owner; public signup and email verification are not enabled.

## Verification
- 143 automated tests passed from a clean ZIP extraction.
- Includes code hashing, one-time use, replay rejection, replacement invalidation, and recovery-code login tests.
- Python compilation and JavaScript syntax checks pass.
