# AUTO AI APP 4.12.0-dev — Read-only MCP bridge

## Added
- MCP-compatible JSON-RPC stdio server.
- `initialize`, `ping`, `tools/list`, and `tools/call` handling.
- Two read-only tools: tenant-scoped dashboard aggregates and health diagnostics.
- Fixed tenant scope from local configuration; caller cannot override tenant.
- No arbitrary SQL, shell, filesystem, or write tools.
- `auto-ai-mcp` console entry point.

## Security boundary
This is a local stdio bridge, not a remotely hosted MCP endpoint. It does not
establish a ChatGPT connection by itself. A supported secure MCP host/transport
is still required. The current tool catalog is intentionally read-only.
