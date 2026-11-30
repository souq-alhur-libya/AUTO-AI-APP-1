"""Request authentication and default-deny, route-level authorization."""
from __future__ import annotations

import secrets
from fastapi import Header, HTTPException, Request, status

from app.config import get_settings
from app.database.db import connect
from app.identity import validate_session
from app.authz.policy import authorize


def require_permission(permission: str):
    """Build a FastAPI dependency that authenticates and enforces one permission.

    The legacy local owner token is deliberately mapped to the owner role only.
    Session roles are read from the database; client-supplied role claims are ignored.
    """
    def dependency(
        request: Request,
        x_owner_token: str | None = Header(default=None),
        authorization: str | None = Header(default=None),
    ) -> str:
        settings = get_settings()
        principal = None
        if authorization and authorization.startswith("Bearer "):
            token = authorization[7:].strip()
            if not token or len(token) > 256:
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")
            with connect(settings.db_path) as db:
                principal = validate_session(db, token)
            if not principal:
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired session")
            principal = {**principal, "auth_method": "session"}
        else:
            expected = settings.owner_token
            if len(expected) < 32:
                raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                                    detail="Configure AUTO_AI_OWNER_TOKEN with at least 32 characters")
            if not x_owner_token or not secrets.compare_digest(x_owner_token, expected):
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")
            principal = {"user_id": "local-owner", "tenant_id": settings.tenant_id,
                         "role": "owner", "auth_method": "owner_token"}

        decision = authorize(str(principal.get("role", "")), permission)
        if not decision.allowed:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                detail={"code": decision.reason, "required_permission": permission})
        request.state.principal = principal
        return str(principal["tenant_id"])
    dependency.__name__ = f"require_{permission.replace('.', '_').replace('-', '_')}"
    return dependency


def require_owner_token(
    request: Request,
    x_owner_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> str:
    """Backward-compatible alias for owner-only operations."""
    return require_permission("security.read")(request, x_owner_token, authorization)
