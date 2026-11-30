# AUTO AI APP 4.14.0-dev

## Scope
Read-only MCP access to project activity and imported progress-report metadata.

## Changes
- Added `list_project_activity(project_id, limit)` for tenant-scoped project timelines. Returned fields are limited to event ID, event type, entity type/ID, and timestamp. Actor identities and `details_json` are excluded.
- Added `list_project_reports(project_id, limit)` for report metadata and finding counts. Raw report text and finding contents are excluded.
- Both tools verify that the project belongs to the configured tenant, reject unknown arguments, and enforce limits from 1 through 100.
- Added read-only MCP annotations and regression tests for tenant isolation and data minimization.

## Verification
See the release verification record in the final delivery response.

## Limitations
The MCP bridge remains local `stdio`. A secure remote transport and a live ChatGPT connection are not included. No MCP write tools or autonomous approval actions are exposed. Windows executable packaging and Windows runtime validation are not included.
