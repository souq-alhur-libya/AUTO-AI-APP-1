# AUTO AI APP 4.4.0-dev — Release verification

## Scope
- Audit member provisioning with authenticated actor attribution and no password material in audit details.
- Prevent an owner from changing their own membership role or status through the member-administration API.
- Preserve last-active-owner protections and tenant-scoped member administration.

## Automated validation
- Pytest: 132 passed.
- Python compileall: passed.
- JavaScript syntax (`node --check app/ui/app.js`): passed.
- ZIP CRC and clean extraction: verified separately against the final archive.

## Boundaries
- This is a local development build, not a production deployment.
- Windows desktop packaging and the official ChatGPT MCP integration are not implemented.
- MFA, account recovery, email verification, and external deployment hardening remain open.
