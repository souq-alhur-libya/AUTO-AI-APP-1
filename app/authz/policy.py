"""Default-deny role policy catalog enforced by protected API dependencies.

Roles are loaded from the authenticated tenant membership. Client-supplied role
claims are never trusted; the local owner token maps only to the owner role.
"""
from __future__ import annotations

from dataclasses import dataclass


ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "owner": frozenset({
        "workspace.read", "workspace.manage",
        "project.read", "project.create", "project.update", "project.archive",
        "task.read", "task.create", "task.update",
        "plan.propose", "plan.review", "plan.approve", "plan.reject",
        "action.review", "action.approve", "action.reject", "dispatch.submit", "dispatch.cancel",
        "execution.read", "execution.manage",
        "audit.read", "security.read", "security.self", "security.manage", "backup.manage",
    }),
    "project_manager": frozenset({
        "workspace.read", "project.read", "project.update",
        "task.read", "task.create", "task.update", "plan.propose", "execution.read", "security.self",
    }),
    "reviewer": frozenset({
        "workspace.read", "project.read", "task.read", "plan.review",
        "plan.approve", "plan.reject", "action.review", "action.approve", "action.reject",
        "execution.read", "audit.read", "security.self",
    }),
    "operator": frozenset({
        "workspace.read", "project.read", "task.read", "execution.read",
        "dispatch.submit", "dispatch.cancel", "security.self",
    }),
    "auditor": frozenset({
        "workspace.read", "project.read", "task.read", "plan.review",
        "action.review", "execution.read", "audit.read", "security.read", "security.self",
    }),
}

ROLE_DESCRIPTIONS = {
    "owner": "مالك النظام وصاحب الصلاحيات العليا",
    "project_manager": "إدارة المشاريع والمهام دون اعتماد قراراته الحساسة منفرداً",
    "reviewer": "مراجعة الخطط والإجراءات واعتمادها أو رفضها",
    "operator": "تسليم الإجراءات المعتمدة وإدارة التنفيذ المسموح",
    "auditor": "قراءة السجلات والتدقيق دون تعديل أو تنفيذ",
}


@dataclass(frozen=True)
class AuthorizationDecision:
    allowed: bool
    reason: str


def permissions_for(role: str) -> frozenset[str]:
    """Unknown roles receive no permissions (default deny)."""
    return ROLE_PERMISSIONS.get(role, frozenset())


def authorize(role: str, permission: str, *, actor_id: str | None = None,
              requester_id: str | None = None, require_separation: bool = False) -> AuthorizationDecision:
    if permission not in permissions_for(role):
        return AuthorizationDecision(False, "permission_denied")
    if require_separation and actor_id and requester_id and actor_id == requester_id:
        return AuthorizationDecision(False, "separation_of_duties_required")
    if require_separation and (not actor_id or not requester_id):
        return AuthorizationDecision(False, "identity_context_required")
    return AuthorizationDecision(True, "allowed")


def public_role_catalog() -> list[dict[str, object]]:
    return [
        {"role": role, "description": ROLE_DESCRIPTIONS[role],
         "permissions": sorted(ROLE_PERMISSIONS[role])}
        for role in ROLE_PERMISSIONS
    ]
