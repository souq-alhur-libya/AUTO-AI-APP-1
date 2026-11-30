# AUTO AI APP 4.8.0-dev — TOTP multi-factor authentication

## Delivered
- Added RFC 6238 TOTP enrollment, confirmation, login verification, and authenticated disable flow.
- MFA secrets are encrypted at rest using AES-256-GCM via the `cryptography` package. The key is supplied out-of-band using `AUTO_AI_MFA_ENCRYPTION_KEY` and must be at least 32 characters.
- Enrollment requires current-password re-authentication and a valid confirmation code before MFA becomes active.
- MFA-enabled login requires the six-digit TOTP code in the login request.
- Added ±1 time-step clock tolerance and persistent counter tracking to reject replay of a previously accepted code.
- MFA self-service is available to all active member roles through the dedicated `security.self` permission; it does not grant access to audit or administration functions.
- MFA disable requires both the current password and a valid TOTP code.
- Password changes and MFA disable revoke sessions across all tenant memberships because the identity password/MFA state is global.
- Dashboard includes enrollment, confirmation, disable, and login-code inputs.

## Operational requirements and limitations
- Configure a stable, high-entropy `AUTO_AI_MFA_ENCRYPTION_KEY` outside the repository and back it up securely. Losing or rotating this key without a migration plan makes stored MFA secrets undecryptable.
- No email delivery, account recovery, or MFA recovery codes are included in this release. An account with MFA enabled that loses its authenticator currently requires a separately designed administrator-assisted recovery process.
- MFA is optional per account; tenant-wide enforcement policy is not implemented.
- TOTP depends on reasonably accurate system time.

## Verification
- Automated tests include RFC 6238 vector, encrypted-secret roundtrip, password re-authentication, enrollment confirmation, login enforcement, replay rejection, and cross-tenant session revocation.
