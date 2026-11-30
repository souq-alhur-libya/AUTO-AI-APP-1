# AUTO AI APP 4.7.0-dev — Password change and session revocation

## Delivered
- Authenticated members can change their password only after supplying the current password.
- Passwords retain the PBKDF2-HMAC-SHA256 salted hash policy (310,000 iterations; minimum 12 characters).
- A successful password change revokes every active session for that user in the current tenant, requiring fresh login.
- Failed current-password verification leaves the password and sessions unchanged.
- The password-change event is recorded in the tenant audit log without storing either password or password hash.
- Endpoint requires an authenticated tenant session and the `security.read` permission; the legacy owner-token principal cannot use this self-service endpoint.

## Verification
- Automated test suite: pending final clean-extraction run.
- ZIP CRC, clean extraction, Python compilation, and JavaScript syntax: pending final release checks.

## Boundaries
- Email verification, password-reset delivery, MFA/TOTP, recovery codes, and external identity providers are not implemented in this release.
- Password change is self-service only; no reset link or email is sent.
