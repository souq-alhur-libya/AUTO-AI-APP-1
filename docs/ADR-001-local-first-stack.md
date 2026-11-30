# ADR-001: Local-first MVP stack

- Status: Accepted for MVP, subject to Windows verification.
- Python 3.11+ with the current build tested on 3.13.5.
- FastAPI + Uvicorn for a local HTTP API.
- SQLite from Python standard library for durable local state.
- pytest + HTTPX for automated API tests.
- MCP adapter remains optional and is not imported by the core runtime.
- No paid API, cloud database, Redis service, or expiring free-tier service is required.

## Security boundary
The current MVP is a single-owner local deployment. The tenant ID is server configuration, never accepted from a request. This reduces accidental tenant spoofing but is not full multi-tenant identity authorization. Public hosting is prohibited until authentication, membership policy, rate limits, CSRF/origin strategy, secret rotation, and security testing are implemented.
