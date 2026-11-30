# AUTO AI APP 4.13.0-dev

- Expanded the read-only MCP bridge with tenant-scoped project and task listing tools.
- Project and task tools expose metadata only; descriptions and task details are excluded.
- Caller-selected tenant scope is not accepted. Project IDs are resolved only inside the configured tenant.
- Limits are validated and capped at 100; unknown arguments are rejected.
- No write, shell, arbitrary SQL, or filesystem tools are exposed.

Verification is recorded in the release build output; remote ChatGPT transport remains unimplemented.
