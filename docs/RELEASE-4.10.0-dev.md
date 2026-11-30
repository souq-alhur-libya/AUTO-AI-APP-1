# AUTO AI APP 4.10.0-dev — account email verification and recovery

## Delivered
- Added account security UI for email verification status/request and password recovery request/confirmation.
- Added migration 23 with per-identity email verification timestamp and tenant-bound, purpose-bound, expiring account action tokens.
- Added email verification request/confirmation endpoints for authenticated member sessions.
- Added password-reset request/confirmation endpoints. Reset requests use a uniform response for unknown, unverified, throttled, and eligible email addresses.
- Account action tokens are 256-bit URL-safe random values; only SHA-256 digests are stored. Tokens are single-use, expire, and are rate-limited to one issuance per user/purpose per minute.
- Password reset changes the identity-wide password, revokes all active sessions across tenant memberships, consumes outstanding reset tokens, and writes an audit event without including token or password material.
- Added optional SMTP transport using Python standard library. STARTTLS is enabled by default; SMTP credentials are rejected when STARTTLS is disabled. No SMTP provider is bundled or required for local application startup.
- Delivery failures invalidate the newly issued token and return a generic service error. SMTP credentials are configured only through environment variables and are not part of the archive.

## Configuration
- `AUTO_AI_SMTP_HOST`
- `AUTO_AI_SMTP_PORT` (default `587`)
- `AUTO_AI_SMTP_USERNAME` and `AUTO_AI_SMTP_PASSWORD` (optional)
- `AUTO_AI_SMTP_SENDER`
- `AUTO_AI_SMTP_STARTTLS` (default `true`)
- `AUTO_AI_PUBLIC_BASE_URL` (default `http://127.0.0.1:8000`; set to the actual externally reachable base URL only in a deliberately configured deployment)

Email delivery is not operational until a valid SMTP relay is configured and tested. No real external SMTP delivery was performed as part of this build; integration tests use a controlled sender stub.

## API
- `POST /api/v1/auth/email/verification/request` — authenticated self-service request.
- `POST /api/v1/auth/email/verification/confirm` — public token confirmation.
- `POST /api/v1/auth/password/reset/request` — public request; uniform response for account eligibility.
- `POST /api/v1/auth/password/reset/confirm` — public one-time token confirmation and password update.

## Security boundaries
- Email verification is recorded but is not yet enforced as a universal login prerequisite, preserving existing provisioned accounts and local-owner workflows.
- Password reset does not disable MFA; accounts with MFA enabled still need TOTP or a valid recovery code at next login.
- SMTP transport is optional and not included as a paid dependency. A real relay, DNS, domain authentication (SPF/DKIM/DMARC), public URL, and delivery monitoring remain deployment responsibilities.
- This release is a development build, not a production deployment certification.

## Validation
- Automated tests: 148 passed.
- ZIP CRC, clean extraction, test rerun, Python compilation, and JavaScript syntax checks are required at release packaging time.
