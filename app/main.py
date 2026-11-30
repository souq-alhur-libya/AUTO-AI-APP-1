from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, HTTPException, Header, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
import json
import uuid
import hashlib
from datetime import datetime, timedelta, timezone
import logging
import re
from difflib import SequenceMatcher

from app.config import get_settings
from app.database.db import connect, transaction
from app.database.migrate import migrate
from app.security import require_owner_token, require_permission
from app.identity import issue_account_action_token, consume_account_action_token, invalidate_account_action_token, hash_password, regenerate_mfa_recovery_codes, mfa_recovery_code_status, authenticate_member, validate_session, revoke_session, revoke_session_by_id, revoke_all_user_sessions, list_user_sessions, provision_member, login_lock_status, record_login_failure, clear_login_failures, change_member_password, begin_totp_enrollment, confirm_totp_enrollment, disable_totp
from app.authz.policy import authorize, public_role_catalog
from app.execution.worker import JobWorker
from app.reports.parser import parse_progress_report, MAX_REPORT_CHARS
from app.files_intel import analyze_zip_base64
from app.core.recovery import diagnose_recovery, assess_retry_readiness
from app.health import collect_diagnostics
from app.mailer import send_security_email
from app.core.startup_recovery import reconcile_startup

settings = get_settings()
log = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    migrate(settings.db_path, settings.tenant_id)
    app.state.accepting_jobs = False
    app.state.startup_recovery = reconcile_startup(settings.db_path, settings.tenant_id)
    worker = JobWorker(settings.db_path, settings.tenant_id)
    app.state.job_worker = worker
    app.state.accepting_jobs = True
    worker.start()
    try:
        yield
    finally:
        app.state.accepting_jobs = False
        if not worker.stop(timeout=10):
            log.error("Background worker did not stop before shutdown deadline; in-flight work remains lease-protected")

app = FastAPI(title="AUTO AI APP", version="4.16.0-dev", lifespan=lifespan)

def _actor_id(request: Request) -> str:
    """Return the server-authenticated actor; never accept actor identity from request data."""
    principal = getattr(request.state, "principal", None) or {}
    return str(principal.get("user_id") or "local-owner")

class MemberProvisionIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    display_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=12, max_length=1024)
    role: str = Field(pattern="^(owner|project_manager|reviewer|operator|auditor)$")

class MemberRoleIn(BaseModel):
    role: str = Field(pattern="^(owner|project_manager|reviewer|operator|auditor)$")

class MemberStatusIn(BaseModel):
    status: str = Field(pattern="^(active|suspended|revoked)$")

class LoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=1024)
    totp_code: str | None = Field(default=None, pattern="^[0-9]{6}$")
    recovery_code: str | None = Field(default=None, max_length=32)

class MFASetupIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=1024)

class MFAConfirmIn(BaseModel):
    code: str = Field(pattern="^[0-9]{6}$")

class MFADisableIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=1024)
    code: str = Field(pattern="^[0-9]{6}$")

class MFARecoveryCodesIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=1024)
    code: str = Field(pattern="^[0-9]{6}$")

class PasswordResetRequestIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)

class AccountTokenIn(BaseModel):
    token: str = Field(min_length=20, max_length=256)

class PasswordResetConfirmIn(AccountTokenIn):
    new_password: str = Field(min_length=12, max_length=1024)

class PasswordChangeIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(min_length=12, max_length=1024)

class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)

class ProjectIn(BaseModel):
    workspace_id: str
    name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=4000)

class TaskIn(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    details: str = Field(default="", max_length=8000)
    priority: int = Field(default=3, ge=1, le=5)

class PhaseIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=4000)
    position: int = Field(ge=1)

class TaskPhaseIn(BaseModel):
    phase_id: str | None = None

class DependencyIn(BaseModel):
    depends_on_task_id: str

class MemoryIn(BaseModel):
    memory_type: str = Field(pattern="^(context|decision|progress|risk|constraint|lesson)$")
    content: str = Field(min_length=1, max_length=12000)
    source: str = Field(default="owner", max_length=80)

class DecisionIn(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    rationale: str = Field(default="", max_length=8000)

class JobIn(BaseModel):
    project_id: str
    task_id: str | None = None
    idempotency_key: str = Field(min_length=8, max_length=160)
    job_type: str = Field(min_length=1, max_length=100)
    payload: dict = Field(default_factory=dict)
    max_attempts: int = Field(default=3, ge=1, le=10)

@app.get("/", include_in_schema=False)
def dashboard():
    return FileResponse("app/ui/index.html")

@app.get("/ui/{asset}", include_in_schema=False)
def dashboard_asset(asset: str):
    if asset not in {"style.css", "app.js"}:
        raise HTTPException(404, "Asset not found")
    return FileResponse(f"app/ui/{asset}")

@app.post("/api/v1/auth/login")
def login(body: LoginIn):
    """Issue a tenant-scoped bearer session for an active member."""
    locked = False
    retry_after = 0
    with connect(settings.db_path) as db:
        with transaction(db):
            locked, retry_after = login_lock_status(db, tenant_id=settings.tenant_id, email=body.email)
            if not locked:
                result = authenticate_member(db, email=body.email, password=body.password, tenant_id=settings.tenant_id, totp_code=body.totp_code, recovery_code=body.recovery_code, encryption_key=settings.mfa_encryption_key)
                if result:
                    clear_login_failures(db, tenant_id=settings.tenant_id, email=body.email)
                else:
                    record_login_failure(db, tenant_id=settings.tenant_id, email=body.email)
    if locked:
        raise HTTPException(status_code=429, detail="Too many login attempts; try again later",
                            headers={"Retry-After": str(retry_after)})
    if not result:
        raise HTTPException(status_code=401, detail="Invalid email, password, or membership")
    token, principal = result
    return {"access_token": token, "token_type": "bearer", "expires_in_days": 7, "principal": principal}

@app.get("/api/v1/auth/me")
def auth_me(authorization: str | None = Header(default=None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Bearer session required")
    with connect(settings.db_path) as db:
        principal = validate_session(db, authorization[7:].strip())
    if not principal:
        raise HTTPException(status_code=401, detail="Invalid or expired session")
    return principal

@app.post("/api/v1/auth/logout")
def auth_logout(authorization: str | None = Header(default=None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Bearer session required")
    with connect(settings.db_path) as db:
        with transaction(db):
            revoked = revoke_session(db, authorization[7:].strip())
    if not revoked:
        raise HTTPException(status_code=401, detail="Invalid or already revoked session")
    return {"revoked": True}

@app.get("/api/v1/auth/mfa/status")
def auth_mfa_status(request: Request, tenant_id: str = Depends(require_permission("security.self"))):
    principal = request.state.principal
    if principal.get("auth_method") != "session":
        raise HTTPException(status_code=400, detail="session_authentication_required")
    with connect(settings.db_path) as db:
        row = db.execute("SELECT mfa_enabled FROM app_users WHERE id=?", (principal["user_id"],)).fetchone()
    return {"mfa_enabled": bool(row and row["mfa_enabled"])}

@app.post("/api/v1/auth/mfa/totp/begin")
def auth_mfa_begin(body: MFASetupIn, request: Request, tenant_id: str = Depends(require_permission("security.self"))):
    principal = request.state.principal
    if principal.get("auth_method") != "session":
        raise HTTPException(status_code=400, detail="session_authentication_required")
    try:
        with connect(settings.db_path) as db, transaction(db):
            secret = begin_totp_enrollment(db, user_id=principal["user_id"], tenant_id=tenant_id,
                current_password=body.current_password, encryption_key=settings.mfa_encryption_key)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="mfa_encryption_key_not_configured") from exc
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail="Current password is incorrect") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    import urllib.parse
    label = urllib.parse.quote(f"AUTO AI APP:{principal.get('user_id')}")
    issuer = urllib.parse.quote("AUTO AI APP")
    return {"secret": secret, "otpauth_uri": f"otpauth://totp/{label}?secret={secret}&issuer={issuer}&algorithm=SHA1&digits=6&period=30",
            "confirmed": False, "warning": "Store the secret in an authenticator app; MFA is not active until confirmation."}

@app.post("/api/v1/auth/mfa/totp/confirm")
def auth_mfa_confirm(body: MFAConfirmIn, request: Request, tenant_id: str = Depends(require_permission("security.self"))):
    principal = request.state.principal
    if principal.get("auth_method") != "session":
        raise HTTPException(status_code=400, detail="session_authentication_required")
    with connect(settings.db_path) as db, transaction(db):
        enabled = confirm_totp_enrollment(db, user_id=principal["user_id"], tenant_id=tenant_id,
            code=body.code, encryption_key=settings.mfa_encryption_key)
        if enabled:
            db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",
                (tenant_id, principal["user_id"], "security.mfa.enabled", "app_user", principal["user_id"], "{}"))
    if not enabled:
        raise HTTPException(status_code=400, detail="Invalid code or no pending enrollment")
    return {"mfa_enabled": True, "login_requires_totp": True}


@app.get("/api/v1/auth/mfa/recovery-codes/status")
def auth_mfa_recovery_status(request: Request, tenant_id: str = Depends(require_permission("security.self"))):
    principal = request.state.principal
    with connect(settings.db_path) as db:
        return mfa_recovery_code_status(db, user_id=principal["user_id"])


@app.post("/api/v1/auth/mfa/recovery-codes/regenerate")
def auth_mfa_recovery_regenerate(body: MFARecoveryCodesIn, request: Request,
                                tenant_id: str = Depends(require_permission("security.self"))):
    principal = request.state.principal
    if principal.get("auth_method") != "session":
        raise HTTPException(status_code=400, detail="session_authentication_required")
    try:
        with connect(settings.db_path) as db, transaction(db):
            codes = regenerate_mfa_recovery_codes(
                db, user_id=principal["user_id"], tenant_id=tenant_id,
                current_password=body.current_password, totp_code=body.code,
                encryption_key=settings.mfa_encryption_key)
            db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",
                (tenant_id, principal["user_id"], "security.mfa.recovery_codes.regenerated",
                 "app_user", principal["user_id"], '{\"count\":10}'))
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"codes": codes, "count": len(codes),
            "warning": "These codes are shown once. Store them securely; generating new codes invalidates all previous codes."}

@app.post("/api/v1/auth/mfa/totp/disable")
def auth_mfa_disable(body: MFADisableIn, request: Request, tenant_id: str = Depends(require_permission("security.self"))):
    principal = request.state.principal
    if principal.get("auth_method") != "session":
        raise HTTPException(status_code=400, detail="session_authentication_required")
    try:
        with connect(settings.db_path) as db, transaction(db):
            disabled = disable_totp(db, user_id=principal["user_id"], tenant_id=tenant_id,
                current_password=body.current_password, code=body.code, encryption_key=settings.mfa_encryption_key)
            if disabled:
                db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",
                    (tenant_id, principal["user_id"], "security.mfa.disabled", "app_user", principal["user_id"], "{}"))
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail="Current password is incorrect") from exc
    if not disabled:
        raise HTTPException(status_code=400, detail="Invalid code or MFA is not enabled")
    return {"mfa_enabled": False, "revoked_sessions": "all"}

@app.get("/api/v1/auth/email/status")
def auth_email_status(request: Request, tenant_id: str = Depends(require_permission("security.self"))):
    principal = request.state.principal
    if principal.get("auth_method") != "session":
        raise HTTPException(status_code=400, detail="session_authentication_required")
    with connect(settings.db_path) as db:
        row = db.execute("SELECT email_normalized,email_verified_at FROM app_users WHERE id=?", (principal["user_id"],)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="account_not_found")
    return {"email": row["email_normalized"], "verified": bool(row["email_verified_at"])}

@app.post("/api/v1/auth/email/verification/request")
def auth_email_verification_request(request: Request, tenant_id: str = Depends(require_permission("security.self"))):
    principal = request.state.principal
    if principal.get("auth_method") != "session":
        raise HTTPException(status_code=400, detail="session_authentication_required")
    if not settings.smtp_host or not settings.smtp_sender:
        raise HTTPException(status_code=503, detail="smtp_not_configured")
    with connect(settings.db_path) as db, transaction(db):
        row = db.execute("SELECT email_normalized,email_verified_at FROM app_users WHERE id=?", (principal["user_id"],)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="account_not_found")
        if row["email_verified_at"]:
            return {"accepted": True, "already_verified": True}
        token = issue_account_action_token(db, user_id=principal["user_id"], tenant_id=tenant_id, purpose="verify_email")
    if token:
        link = f"{settings.public_base_url}/api/v1/auth/email/verification/confirm"
        try:
            send_security_email(host=settings.smtp_host, port=settings.smtp_port, username=settings.smtp_username,
                password=settings.smtp_password, sender=settings.smtp_sender, recipient=row["email_normalized"],
                subject="Verify your AUTO AI APP email", body=f"Open {settings.public_base_url} and paste this one-time token into the email verification form: \n\n{token}\n\nIt expires in 30 minutes.", starttls=settings.smtp_starttls)
        except Exception as exc:
            with connect(settings.db_path) as db, transaction(db):
                invalidate_account_action_token(db, token=token)
            log.warning("Email verification delivery failed (%s)", type(exc).__name__)
            raise HTTPException(status_code=503, detail="email_delivery_failed") from None
    return {"accepted": True, "sent": bool(token)}

@app.post("/api/v1/auth/email/verification/confirm")
def auth_email_verification_confirm(body: AccountTokenIn):
    with connect(settings.db_path) as db, transaction(db):
        consumed = consume_account_action_token(db, token=body.token, purpose="verify_email")
        if not consumed:
            raise HTTPException(status_code=400, detail="invalid_or_expired_token")
        user_id, tenant_id = consumed
        db.execute("UPDATE app_users SET email_verified_at=? WHERE id=?", (datetime.now(timezone.utc).isoformat(), user_id))
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",
            (tenant_id, user_id, "security.email.verified", "app_user", user_id, "{}"))
    return {"verified": True}

@app.post("/api/v1/auth/password/reset/request")
def auth_password_reset_request(body: PasswordResetRequestIn):
    # SMTP availability is checked before account lookup to avoid account enumeration by service state.
    if not settings.smtp_host or not settings.smtp_sender:
        raise HTTPException(status_code=503, detail="smtp_not_configured")
    from app.identity import normalize_email
    with connect(settings.db_path) as db, transaction(db):
        row = db.execute("SELECT u.id,u.email_normalized,m.tenant_id FROM app_users u JOIN tenant_memberships m ON m.user_id=u.id "
            "WHERE u.email_normalized=? AND u.status='active' AND m.status='active' AND m.tenant_id=? AND u.email_verified_at IS NOT NULL LIMIT 1",
            (normalize_email(body.email), settings.tenant_id)).fetchone()
        token = issue_account_action_token(db, user_id=row["id"], tenant_id=row["tenant_id"], purpose="password_reset", lifetime_minutes=20) if row else None
    if row and token:
        link = f"{settings.public_base_url}/api/v1/auth/password/reset/confirm"
        try:
            send_security_email(host=settings.smtp_host, port=settings.smtp_port, username=settings.smtp_username,
                password=settings.smtp_password, sender=settings.smtp_sender, recipient=row["email_normalized"],
                subject="AUTO AI APP password reset", body=f"Open {settings.public_base_url} and paste this one-time token into the password recovery form: \n\n{token}\n\nIt expires in 20 minutes. If you did not request this, ignore this email.", starttls=settings.smtp_starttls)
        except Exception as exc:
            with connect(settings.db_path) as db, transaction(db):
                invalidate_account_action_token(db, token=token)
            log.warning("Password reset delivery failed (%s)", type(exc).__name__)
            raise HTTPException(status_code=503, detail="email_delivery_failed") from None
    # Same response for unknown, unverified, throttled, and eligible addresses.
    return {"accepted": True, "message": "If the account is eligible, a reset email will be sent."}

@app.post("/api/v1/auth/password/reset/confirm")
def auth_password_reset_confirm(body: PasswordResetConfirmIn):
    with connect(settings.db_path) as db, transaction(db):
        consumed = consume_account_action_token(db, token=body.token, purpose="password_reset")
        if not consumed:
            raise HTTPException(status_code=400, detail="invalid_or_expired_token")
        user_id, _tenant_id = consumed
        db.execute("UPDATE app_users SET password_hash=? WHERE id=?", (hash_password(body.new_password), user_id))
        now = datetime.now(timezone.utc).isoformat()
        db.execute("UPDATE user_sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL", (now, user_id))
        db.execute("UPDATE auth_action_tokens SET consumed_at=? WHERE user_id=? AND purpose='password_reset' AND consumed_at IS NULL", (now, user_id))
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",
            (_tenant_id, user_id, "security.password.reset", "app_user", user_id, "{}"))
    return {"password_reset": True, "sessions_revoked": True, "login_required": True}

@app.post("/api/v1/auth/password/change")
def auth_change_password(body: PasswordChangeIn, request: Request,
                        tenant_id: str = Depends(require_permission("security.self"))):
    principal = request.state.principal
    if principal.get("auth_method") != "session":
        raise HTTPException(status_code=400, detail="session_authentication_required")
    try:
        with connect(settings.db_path) as db, transaction(db):
            revoked_count = change_member_password(
                db, user_id=principal["user_id"], tenant_id=tenant_id,
                current_password=body.current_password, new_password=body.new_password,
            )
            db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",
                       (tenant_id, principal["user_id"], "security.password.changed", "app_user",
                        principal["user_id"], json.dumps({"revoked_sessions":revoked_count})))
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail="Current password is incorrect") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"password_changed": True, "revoked_sessions": revoked_count,
            "reauthentication_required": True}

@app.get("/api/v1/auth/sessions")
def auth_list_sessions(request: Request, tenant_id: str = Depends(require_permission("security.self"))):
    principal = request.state.principal
    if principal.get("auth_method") != "session":
        raise HTTPException(status_code=400, detail="session_authentication_required")
    with connect(settings.db_path) as db:
        sessions = list_user_sessions(db, user_id=principal["user_id"], tenant_id=tenant_id)
    return {"sessions": sessions, "current_session_id": principal.get("session_id")}

@app.delete("/api/v1/auth/sessions/{session_id}")
def auth_revoke_one_session(session_id: str, request: Request,
                            tenant_id: str = Depends(require_permission("security.self"))):
    principal = request.state.principal
    if principal.get("auth_method") != "session":
        raise HTTPException(status_code=400, detail="session_authentication_required")
    with connect(settings.db_path) as db, transaction(db):
        revoked = revoke_session_by_id(db, session_id=session_id, user_id=principal["user_id"], tenant_id=tenant_id)
        if revoked:
            db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",
                       (tenant_id, principal["user_id"], "security.session.revoked", "user_session", session_id,
                        json.dumps({"scope":"self"})))
    if not revoked:
        raise HTTPException(status_code=404, detail="Active session not found")
    return {"session_id": session_id, "revoked": True}

@app.delete("/api/v1/auth/sessions")
def auth_revoke_all_sessions(request: Request,
                             tenant_id: str = Depends(require_permission("security.self"))):
    principal = request.state.principal
    if principal.get("auth_method") != "session":
        raise HTTPException(status_code=400, detail="session_authentication_required")
    with connect(settings.db_path) as db, transaction(db):
        count = revoke_all_user_sessions(db, user_id=principal["user_id"], tenant_id=tenant_id)
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",
                   (tenant_id, principal["user_id"], "security.sessions.revoked_all", "app_user", principal["user_id"],
                    json.dumps({"revoked_count":count,"scope":"self"})))
    return {"revoked_count": count, "revoked": True}

@app.post("/api/v1/admin/members", status_code=201)
def admin_provision_member(body: MemberProvisionIn, request: Request,
                          tenant_id: str = Depends(require_permission("security.manage"))):
    """Closed-by-default member provisioning; only the owner permission can create members."""
    principal = request.state.principal
    if principal.get("role") != "owner":
        raise HTTPException(status_code=403, detail="owner_role_required")
    with connect(settings.db_path) as db, transaction(db):
        try:
            user_id = provision_member(db, tenant_id=tenant_id, email=body.email,
                                       display_name=body.display_name, password=body.password, role=body.role)
            db.execute(
                "INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",
                (tenant_id, _actor_id(request), "security.member.created", "tenant_membership", user_id,
                 json.dumps({"email": body.email.strip().casefold(), "role": body.role}, ensure_ascii=False)),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise HTTPException(status_code=409, detail="Email already exists")
            raise
    return {"user_id": user_id, "email": body.email.strip().casefold(),
            "display_name": body.display_name.strip(), "role": body.role, "status": "active"}

@app.get("/api/v1/admin/members")
def admin_list_members(request: Request, tenant_id: str = Depends(require_permission("security.manage"))):
    if request.state.principal.get("role") != "owner":
        raise HTTPException(status_code=403, detail="owner_role_required")
    with connect(settings.db_path) as db:
        rows = db.execute(
            "SELECT u.id AS user_id,u.email_normalized AS email,u.display_name,u.status AS user_status,"
            "m.role,m.status AS membership_status,m.created_at,"
            "(SELECT COUNT(*) FROM user_sessions s WHERE s.user_id=u.id AND s.tenant_id=m.tenant_id "
            "AND s.revoked_at IS NULL AND s.expires_at>?) AS active_sessions "
            "FROM tenant_memberships m JOIN app_users u ON u.id=m.user_id "
            "WHERE m.tenant_id=? ORDER BY m.created_at,u.email_normalized",
            (datetime.now(timezone.utc).isoformat(), tenant_id),
        ).fetchall()
    return {"members": [dict(row) for row in rows]}


@app.patch("/api/v1/admin/members/{user_id}/role")
def admin_update_member_role(user_id: str, body: MemberRoleIn, request: Request,
                             tenant_id: str = Depends(require_permission("security.manage"))):
    if request.state.principal.get("role") != "owner":
        raise HTTPException(status_code=403, detail="owner_role_required")
    actor_id = _actor_id(request)
    with connect(settings.db_path) as db, transaction(db):
        member = db.execute("SELECT role,status FROM tenant_memberships WHERE tenant_id=? AND user_id=?", (tenant_id,user_id)).fetchone()
        if not member:
            raise HTTPException(status_code=404, detail="Member not found")
        if user_id == actor_id and body.role != member["role"]:
            raise HTTPException(status_code=409, detail="cannot_change_own_role; assign another owner first")
        if member["role"] == "owner" and body.role != "owner":
            owners = db.execute("SELECT COUNT(*) FROM tenant_memberships WHERE tenant_id=? AND role='owner' AND status='active'", (tenant_id,)).fetchone()[0]
            if member["status"] == "active" and owners <= 1:
                raise HTTPException(status_code=409, detail="cannot_remove_last_active_owner")
        db.execute("UPDATE tenant_memberships SET role=? WHERE tenant_id=? AND user_id=?", (body.role,tenant_id,user_id))
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",
                   (tenant_id,actor_id,"security.member.role_changed","tenant_membership",user_id,json.dumps({"old_role":member["role"],"new_role":body.role})))
    return {"user_id":user_id,"role":body.role,"updated":True}


@app.patch("/api/v1/admin/members/{user_id}/status")
def admin_update_member_status(user_id: str, body: MemberStatusIn, request: Request,
                               tenant_id: str = Depends(require_permission("security.manage"))):
    if request.state.principal.get("role") != "owner":
        raise HTTPException(status_code=403, detail="owner_role_required")
    actor_id = _actor_id(request)
    with connect(settings.db_path) as db, transaction(db):
        member = db.execute("SELECT role,status FROM tenant_memberships WHERE tenant_id=? AND user_id=?", (tenant_id,user_id)).fetchone()
        if not member:
            raise HTTPException(status_code=404, detail="Member not found")
        if user_id == actor_id and body.status != member["status"]:
            raise HTTPException(status_code=409, detail="cannot_change_own_status; another owner must manage this account")
        if member["role"] == "owner" and member["status"] == "active" and body.status != "active":
            owners = db.execute("SELECT COUNT(*) FROM tenant_memberships WHERE tenant_id=? AND role='owner' AND status='active'", (tenant_id,)).fetchone()[0]
            if owners <= 1:
                raise HTTPException(status_code=409, detail="cannot_suspend_last_active_owner")
        db.execute("UPDATE tenant_memberships SET status=? WHERE tenant_id=? AND user_id=?", (body.status,tenant_id,user_id))
        if body.status != "active":
            db.execute("UPDATE user_sessions SET revoked_at=? WHERE tenant_id=? AND user_id=? AND revoked_at IS NULL",
                       (datetime.now(timezone.utc).isoformat(),tenant_id,user_id))
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",
                   (tenant_id,actor_id,"security.member.status_changed","tenant_membership",user_id,json.dumps({"old_status":member["status"],"new_status":body.status})))
    return {"user_id":user_id,"status":body.status,"sessions_revoked":body.status != "active"}

@app.get("/api/v1/health")
def health():
    return {"status": "ok", "service": "AUTO AI APP", "version": app.version}

@app.get("/api/v1/runtime/recovery")
def runtime_recovery(tenant_id: str = Depends(require_permission("execution.read"))):
    if tenant_id != settings.tenant_id:
        raise HTTPException(403, "Tenant access denied")
    return {
        "accepting_jobs": bool(getattr(app.state, "accepting_jobs", False)),
        "startup_recovery": getattr(app.state, "startup_recovery", None),
        "worker": app.state.job_worker.status() if getattr(app.state, "job_worker", None) else {"state": "not_started"},
    }

@app.get("/api/v1/security/permissions")
def current_security_permissions(tenant_id: str = Depends(require_permission("security.read"))):
    """Report the active authentication and route-authorization boundary."""
    return {
        "principal": "authenticated",
        "tenant_id": tenant_id,
        "role_assignment_enabled": True,
        "role_enforcement_enabled": True,
        "identity_mode": "owner_token_or_tenant_session_with_route_rbac",
        "notice": "يتم فرض صلاحية محددة على كل مسار محمي؛ رمز المالك المحلي يعامل كمالك، والجلسات تستخدم الدور المحفوظ في قاعدة البيانات.",
    }

@app.get("/api/v1/security/role-catalog")
def security_role_catalog(tenant_id: str = Depends(require_permission("security.read"))):
    return {
        "roles": public_role_catalog(),
        "assignment_enabled": True,
        "notice": "الكتالوج مرجعي؛ تعيين الأدوار يتم عبر مسار إدارة الأعضاء المحمي بصلاحية المالك.",
    }

@app.get("/api/v1/health/diagnostics")
def health_diagnostics(tenant_id: str = Depends(require_permission("security.read"))):
    worker = getattr(app.state, "job_worker", None)
    running = bool(worker and worker.is_running())
    return collect_diagnostics(settings.db_path, tenant_id, worker_running=running, worker_status=worker.status() if worker else {"state": "not_started"})

@app.get("/api/v1/dashboard/summary")
def dashboard_summary(tenant_id: str = Depends(require_permission("project.read"))):
    """Aggregated, tenant-scoped command-center data; excludes project content and secrets."""
    with connect(settings.db_path) as db:
        project_count = int(db.execute("SELECT COUNT(*) FROM projects WHERE tenant_id=? AND status='active'", (tenant_id,)).fetchone()[0])
        task_rows = db.execute("SELECT status,COUNT(*) AS n FROM tasks WHERE tenant_id=? GROUP BY status", (tenant_id,)).fetchall()
        task_counts = {"pending": 0, "in_progress": 0, "blocked": 0, "completed": 0, "cancelled": 0}
        for row in task_rows:
            if row["status"] in task_counts:
                task_counts[row["status"]] = int(row["n"])
        job_rows = db.execute("SELECT status,COUNT(*) AS n FROM execution_jobs WHERE tenant_id=? GROUP BY status", (tenant_id,)).fetchall()
        job_counts = {"queued": 0, "running": 0, "succeeded": 0, "failed": 0, "cancelled": 0}
        for row in job_rows:
            if row["status"] in job_counts:
                job_counts[row["status"]] = int(row["n"])
        projects = [dict(r) for r in db.execute(
            "SELECT p.id,p.name,p.status,p.created_at,COUNT(t.id) AS task_count "
            "FROM projects p LEFT JOIN tasks t ON t.project_id=p.id AND t.tenant_id=p.tenant_id "
            "WHERE p.tenant_id=? GROUP BY p.id ORDER BY p.created_at DESC LIMIT 8", (tenant_id,)
        ).fetchall()]
    worker = getattr(app.state, "job_worker", None)
    worker_status = worker.status() if worker else {"state": "not_started"}
    return {
        "service": {"name": "AUTO AI APP", "version": app.version,
                    "accepting_jobs": bool(getattr(app.state, "accepting_jobs", False))},
        "projects": {"active": project_count, "recent": projects},
        "tasks": task_counts,
        "executions": job_counts,
        "worker": worker_status,
        "recovery": getattr(app.state, "startup_recovery", None),
    }


@app.get("/api/v1/workspaces")
def list_workspaces(tenant_id: str = Depends(require_permission("workspace.read"))):
    with connect(settings.db_path) as db:
        rows = db.execute("SELECT id,name,created_at FROM workspaces WHERE tenant_id=? ORDER BY created_at", (tenant_id,)).fetchall()
    return [dict(r) for r in rows]

@app.post("/api/v1/workspaces", status_code=201)
def create_workspace(request: Request, body: WorkspaceIn, tenant_id: str = Depends(require_permission("workspace.manage"))):
    wid = str(uuid.uuid4())
    with connect(settings.db_path) as db, transaction(db):
        db.execute("INSERT INTO workspaces(id,tenant_id,name) VALUES(?,?,?)", (wid,tenant_id,body.name.strip()))
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id) VALUES(?,?,?,?,?)", (tenant_id,_actor_id(request),"workspace.created","workspace",wid))
    return {"id": wid, "name": body.name.strip()}

@app.post("/api/v1/projects", status_code=201)
def create_project(request: Request, body: ProjectIn, tenant_id: str = Depends(require_permission("project.create"))):
    pid = str(uuid.uuid4())
    with connect(settings.db_path) as db, transaction(db):
        workspace = db.execute("SELECT id FROM workspaces WHERE id=? AND tenant_id=?", (body.workspace_id,tenant_id)).fetchone()
        if not workspace:
            raise HTTPException(404, "Workspace not found")
        db.execute("INSERT INTO projects(id,tenant_id,workspace_id,name,description) VALUES(?,?,?,?,?)", (pid,tenant_id,body.workspace_id,body.name.strip(),body.description))
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id) VALUES(?,?,?,?,?)", (tenant_id,_actor_id(request),"project.created","project",pid))
    return {"id":pid,"workspace_id":body.workspace_id,"name":body.name.strip(),"status":"active"}

@app.get("/api/v1/projects")
def list_projects(tenant_id: str = Depends(require_permission("project.read"))):
    with connect(settings.db_path) as db:
        rows = db.execute("SELECT id,workspace_id,name,description,status,created_at FROM projects WHERE tenant_id=? ORDER BY created_at", (tenant_id,)).fetchall()
    return [dict(r) for r in rows]

@app.post("/api/v1/projects/{project_id}/tasks", status_code=201)
def create_task(request: Request, project_id: str, body: TaskIn, tenant_id: str = Depends(require_permission("task.create"))):
    tid = str(uuid.uuid4())
    with connect(settings.db_path) as db, transaction(db):
        project = db.execute("SELECT id FROM projects WHERE id=? AND tenant_id=?", (project_id,tenant_id)).fetchone()
        if not project:
            raise HTTPException(404, "Project not found")
        db.execute("INSERT INTO tasks(id,tenant_id,project_id,title,details,priority) VALUES(?,?,?,?,?,?)", (tid,tenant_id,project_id,body.title.strip(),body.details,body.priority))
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id) VALUES(?,?,?,?,?)", (tenant_id,_actor_id(request),"task.created","task",tid))
    return {"id":tid,"project_id":project_id,"title":body.title.strip(),"status":"pending","priority":body.priority}

@app.get("/api/v1/projects/{project_id}/tasks")
def list_tasks(project_id: str, tenant_id: str = Depends(require_permission("task.read"))):
    with connect(settings.db_path) as db:
        if not db.execute("SELECT 1 FROM projects WHERE id=? AND tenant_id=?", (project_id,tenant_id)).fetchone():
            raise HTTPException(404, "Project not found")
        rows = db.execute("SELECT id,title,details,status,priority,phase_id,created_at,updated_at FROM tasks WHERE project_id=? AND tenant_id=? ORDER BY created_at", (project_id,tenant_id)).fetchall()
    return [dict(r) for r in rows]

@app.post("/api/v1/projects/{project_id}/phases", status_code=201)
def create_phase(request: Request, project_id: str, body: PhaseIn, tenant_id: str = Depends(require_permission("task.update"))):
    phase_id = str(uuid.uuid4())
    with connect(settings.db_path) as db, transaction(db):
        if not db.execute("SELECT 1 FROM projects WHERE id=? AND tenant_id=?", (project_id, tenant_id)).fetchone():
            raise HTTPException(404, "Project not found")
        try:
            db.execute("INSERT INTO project_phases(id,tenant_id,project_id,name,description,position) VALUES(?,?,?,?,?,?)", (phase_id,tenant_id,project_id,body.name.strip(),body.description,body.position))
        except Exception as exc:
            if "UNIQUE" in str(exc): raise HTTPException(409, "Phase position already exists")
            raise
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id) VALUES(?,?,?,?,?)", (tenant_id,_actor_id(request),"phase.created","project_phase",phase_id))
    return {"id":phase_id,"project_id":project_id,"name":body.name.strip(),"position":body.position,"status":"pending"}

@app.get("/api/v1/projects/{project_id}/phases")
def list_phases(project_id: str, tenant_id: str = Depends(require_permission("task.read"))):
    with connect(settings.db_path) as db:
        if not db.execute("SELECT 1 FROM projects WHERE id=? AND tenant_id=?", (project_id,tenant_id)).fetchone(): raise HTTPException(404,"Project not found")
        return [dict(r) for r in db.execute("SELECT id,name,description,position,status,created_at,updated_at FROM project_phases WHERE project_id=? AND tenant_id=? ORDER BY position",(project_id,tenant_id)).fetchall()]

@app.patch("/api/v1/tasks/{task_id}/phase")
def assign_task_phase(task_id: str, body: TaskPhaseIn, tenant_id: str = Depends(require_permission("task.update"))):
    with connect(settings.db_path) as db, transaction(db):
        task = db.execute("SELECT id,project_id FROM tasks WHERE id=? AND tenant_id=?",(task_id,tenant_id)).fetchone()
        if not task: raise HTTPException(404,"Task not found")
        if body.phase_id and not db.execute("SELECT 1 FROM project_phases WHERE id=? AND project_id=? AND tenant_id=?",(body.phase_id,task['project_id'],tenant_id)).fetchone(): raise HTTPException(422,"Phase must belong to the same project")
        db.execute("UPDATE tasks SET phase_id=?,updated_at=CURRENT_TIMESTAMP WHERE id=? AND tenant_id=?",(body.phase_id,task_id,tenant_id))
    return {"task_id":task_id,"phase_id":body.phase_id}

@app.post("/api/v1/tasks/{task_id}/dependencies", status_code=201)
def add_dependency(task_id: str, body: DependencyIn, tenant_id: str = Depends(require_permission("task.update"))):
    with connect(settings.db_path) as db, transaction(db):
        task = db.execute("SELECT id,project_id FROM tasks WHERE id=? AND tenant_id=?",(task_id,tenant_id)).fetchone()
        dep = db.execute("SELECT id,project_id FROM tasks WHERE id=? AND tenant_id=?",(body.depends_on_task_id,tenant_id)).fetchone()
        if not task or not dep: raise HTTPException(404,"Task not found")
        if task['project_id'] != dep['project_id']: raise HTTPException(422,"Dependencies must be within the same project")
        cycle = db.execute("WITH RECURSIVE reach(id) AS (SELECT depends_on_task_id FROM task_dependencies WHERE task_id=? UNION SELECT d.depends_on_task_id FROM task_dependencies d JOIN reach r ON d.task_id=r.id) SELECT 1 FROM reach WHERE id=? LIMIT 1",(body.depends_on_task_id,task_id)).fetchone()
        if task_id == body.depends_on_task_id or cycle: raise HTTPException(409,"Dependency would create a cycle")
        db.execute("INSERT OR IGNORE INTO task_dependencies(task_id,depends_on_task_id,project_id) VALUES(?,?,?)",(task_id,body.depends_on_task_id,task['project_id']))
    return {"task_id":task_id,"depends_on_task_id":body.depends_on_task_id}

@app.get("/api/v1/tasks/{task_id}/dependencies")
def list_task_dependencies(task_id: str, tenant_id: str = Depends(require_permission("task.read"))):
    """Return prerequisite tasks for one tenant-owned task."""
    with connect(settings.db_path) as db:
        task = db.execute("SELECT id,project_id FROM tasks WHERE id=? AND tenant_id=?", (task_id, tenant_id)).fetchone()
        if not task:
            raise HTTPException(404, "Task not found")
        rows = db.execute("""SELECT t.id,t.title,t.status,t.priority
            FROM task_dependencies d JOIN tasks t ON t.id=d.depends_on_task_id AND t.project_id=d.project_id
            WHERE d.task_id=? AND t.tenant_id=? ORDER BY t.priority,t.created_at""", (task_id, tenant_id)).fetchall()
    return [dict(row) for row in rows]

@app.get("/api/v1/projects/{project_id}/activity")
def list_project_activity(project_id: str, limit: int = 100, tenant_id: str = Depends(require_permission("audit.read"))):
    """Tenant-scoped project event timeline assembled from the audit log."""
    limit = max(1, min(limit, 300))
    with connect(settings.db_path) as db:
        if not db.execute("SELECT 1 FROM projects WHERE id=? AND tenant_id=?", (project_id, tenant_id)).fetchone():
            raise HTTPException(404, "Project not found")
        rows = db.execute("""SELECT id,actor,event_type,entity_type,entity_id,details_json,created_at
            FROM audit_events WHERE tenant_id=? AND (
              (entity_type='project' AND entity_id=?) OR
              entity_id IN (SELECT id FROM tasks WHERE project_id=? AND tenant_id=?) OR
              entity_id IN (SELECT id FROM project_phases WHERE project_id=? AND tenant_id=?) OR
              entity_id IN (SELECT id FROM strategy_plans WHERE project_id=? AND tenant_id=?) OR
              entity_id IN (SELECT id FROM execution_jobs WHERE project_id=? AND tenant_id=?) OR
              entity_id IN (SELECT id FROM progress_reports WHERE project_id=? AND tenant_id=?)
            ) ORDER BY created_at DESC,id DESC LIMIT ?""",
            (tenant_id, project_id, project_id, tenant_id, project_id, tenant_id,
             project_id, tenant_id, project_id, tenant_id, project_id, tenant_id, limit)).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        try:
            item["details"] = json.loads(item.pop("details_json") or "{}")
        except (TypeError, ValueError):
            item["details"] = {"unavailable": True}
            item.pop("details_json", None)
        result.append(item)
    return result

@app.get("/api/v1/projects/{project_id}/memory")
def list_project_memory(project_id: str, limit: int = 100, tenant_id: str = Depends(require_permission("project.read"))):
    limit = max(1,min(limit,500))
    with connect(settings.db_path) as db:
        if not db.execute("SELECT 1 FROM projects WHERE id=? AND tenant_id=?",(project_id,tenant_id)).fetchone(): raise HTTPException(404,"Project not found")
        rows = db.execute("SELECT id,memory_type,content,source,created_at FROM project_memory WHERE project_id=? AND tenant_id=? ORDER BY created_at DESC LIMIT ?",(project_id,tenant_id,limit)).fetchall()
    return [dict(r) for r in rows]

@app.post("/api/v1/projects/{project_id}/memory", status_code=201)
def add_project_memory(project_id: str, body: MemoryIn, tenant_id: str = Depends(require_permission("project.update"))):
    mid = str(uuid.uuid4())
    with connect(settings.db_path) as db, transaction(db):
        if not db.execute("SELECT 1 FROM projects WHERE id=? AND tenant_id=?",(project_id,tenant_id)).fetchone(): raise HTTPException(404,"Project not found")
        db.execute("INSERT INTO project_memory(id,tenant_id,project_id,memory_type,content,source) VALUES(?,?,?,?,?,?)",(mid,tenant_id,project_id,body.memory_type,body.content,body.source))
    return {"id":mid,"project_id":project_id,"memory_type":body.memory_type}

@app.post("/api/v1/projects/{project_id}/decisions", status_code=201)
def add_project_decision(project_id: str, body: DecisionIn, tenant_id: str = Depends(require_permission("project.update"))):
    did = str(uuid.uuid4())
    with connect(settings.db_path) as db, transaction(db):
        if not db.execute("SELECT 1 FROM projects WHERE id=? AND tenant_id=?",(project_id,tenant_id)).fetchone(): raise HTTPException(404,"Project not found")
        db.execute("INSERT INTO project_decisions(id,tenant_id,project_id,title,rationale) VALUES(?,?,?,?,?)",(did,tenant_id,project_id,body.title,body.rationale))
        db.execute("INSERT INTO project_memory(id,tenant_id,project_id,memory_type,content,source) VALUES(?,?,?,?,?,?)",(str(uuid.uuid4()),tenant_id,project_id,"decision",body.title + (" — " + body.rationale if body.rationale else ""),"decision_record"))
    return {"id":did,"project_id":project_id,"title":body.title,"status":"active"}

@app.get("/api/v1/projects/{project_id}/strategy")
def project_strategy(project_id: str, tenant_id: str = Depends(require_permission("project.read"))):
    """Deterministic triage only; no LLM or external service is called."""
    with connect(settings.db_path) as db:
        project = db.execute("SELECT id,name,status FROM projects WHERE id=? AND tenant_id=?",(project_id,tenant_id)).fetchone()
        if not project: raise HTTPException(404,"Project not found")
        tasks = db.execute("SELECT id,title,status,priority FROM tasks WHERE project_id=? AND tenant_id=? ORDER BY priority ASC,created_at ASC",(project_id,tenant_id)).fetchall()
        phases = db.execute("SELECT id,name,status,position FROM project_phases WHERE project_id=? AND tenant_id=? ORDER BY position",(project_id,tenant_id)).fetchall()
        deps = db.execute("SELECT task_id,depends_on_task_id FROM task_dependencies WHERE project_id=?",(project_id,)).fetchall()
        memories = db.execute("SELECT memory_type,content,created_at FROM project_memory WHERE project_id=? AND tenant_id=? ORDER BY created_at DESC LIMIT 10",(project_id,tenant_id)).fetchall()
    prerequisites = {}
    for d in deps: prerequisites.setdefault(d['task_id'],[]).append(d['depends_on_task_id'])
    by_id = {t['id']:t for t in tasks}; ready=[]; blocked=[]
    for t in tasks:
        if t['status'] in ('completed','cancelled'): continue
        pending=[by_id[x]['title'] for x in prerequisites.get(t['id'],[]) if x in by_id and by_id[x]['status'] != 'completed']
        if pending or t['status']=='blocked': blocked.append({"task_id":t['id'],"title":t['title'],"waiting_for":pending,"reason":"Task marked blocked" if t['status']=='blocked' else "Prerequisites incomplete"})
        elif t['status'] in ('pending','in_progress'): ready.append({"task_id":t['id'],"title":t['title'],"status":t['status'],"priority":t['priority']})
    total=len(tasks); completed=sum(1 for t in tasks if t['status']=='completed')
    return {"project":dict(project),"progress":{"total_tasks":total,"completed_tasks":completed,"percent":round(completed*100/total) if total else 0},"phases":[dict(p) for p in phases],"ready_tasks":ready[:5],"blocked_tasks":blocked,"recent_memory":[dict(m) for m in memories],"recommendation":"ابدأ بأعلى مهمة أولوية ضمن المهام الجاهزة" if ready else ("عالج العوائق والاعتماديات أولاً" if blocked else "أضف مهاماً للمشروع أو راجع حالة المشروع"),"engine":"deterministic_rules_v1","llm_used":False}

@app.post("/api/v1/executions", status_code=201)
def enqueue_job(request: Request, body: JobIn, tenant_id: str = Depends(require_permission("execution.manage"))):
    if not getattr(app.state, "accepting_jobs", False):
        raise HTTPException(503, "Application is shutting down and is not accepting new jobs")
    if body.job_type not in {"task.update_status", "project.create_checkpoint"}:
        raise HTTPException(422, "Unsupported job_type. Allowed: task.update_status, project.create_checkpoint")
    if body.job_type == "task.update_status" and not body.task_id:
        raise HTTPException(422, "task_id is required for task.update_status")
    with connect(settings.db_path) as db, transaction(db):
        existing = db.execute("SELECT id,status,project_id,task_id,job_type,payload_json FROM execution_jobs WHERE tenant_id=? AND idempotency_key=?", (tenant_id,body.idempotency_key)).fetchone()
        if existing:
            same_request = (
                existing["project_id"] == body.project_id
                and existing["task_id"] == body.task_id
                and existing["job_type"] == body.job_type
                and json.loads(existing["payload_json"]) == body.payload
            )
            if not same_request:
                raise HTTPException(409, "Idempotency key was already used for a different request")
            return {"id":existing["id"],"status":existing["status"],"deduplicated":True}
        if not db.execute("SELECT 1 FROM projects WHERE id=? AND tenant_id=?", (body.project_id,tenant_id)).fetchone():
            raise HTTPException(404, "Project not found")
        if body.task_id and not db.execute("SELECT 1 FROM tasks WHERE id=? AND project_id=? AND tenant_id=?", (body.task_id,body.project_id,tenant_id)).fetchone():
            raise HTTPException(404, "Task not found in project")
        jid = str(uuid.uuid4())
        db.execute("INSERT INTO execution_jobs(id,tenant_id,project_id,task_id,idempotency_key,job_type,payload_json,max_attempts,requested_by) VALUES(?,?,?,?,?,?,?,?,?)", (jid,tenant_id,body.project_id,body.task_id,body.idempotency_key,body.job_type,json.dumps(body.payload,ensure_ascii=False),body.max_attempts,_actor_id(request)))
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id) VALUES(?,?,?,?,?)", (tenant_id,_actor_id(request),"execution.queued","execution_job",jid))
    return {"id":jid,"status":"queued","deduplicated":False}

@app.get("/api/v1/executions")
def list_jobs(tenant_id: str = Depends(require_permission("execution.read"))):
    with connect(settings.db_path) as db:
        rows = db.execute("SELECT id,project_id,task_id,job_type,status,attempts,requested_by,created_at,updated_at FROM execution_jobs WHERE tenant_id=? ORDER BY created_at DESC", (tenant_id,)).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/v1/executions/{job_id}")
def get_job(job_id: str, tenant_id: str = Depends(require_permission("execution.read"))):
    with connect(settings.db_path) as db:
        row = db.execute("SELECT id,project_id,task_id,job_type,status,attempts,max_attempts,requested_by,last_error,result_json,created_at,updated_at FROM execution_jobs WHERE id=? AND tenant_id=?", (job_id,tenant_id)).fetchone()
        if not row:
            raise HTTPException(404, "Execution not found")
        attempts = db.execute("SELECT attempt_no,status,error_text,started_at,finished_at FROM execution_attempts WHERE job_id=? ORDER BY attempt_no", (job_id,)).fetchall()
    item = dict(row)
    item["result"] = json.loads(item.pop("result_json")) if item.get("result_json") else None
    item["attempt_history"] = [dict(a) for a in attempts]
    return item

@app.get("/api/v1/projects/{project_id}/checkpoints")
def list_checkpoints(project_id: str, tenant_id: str = Depends(require_permission("project.read"))):
    with connect(settings.db_path) as db:
        if not db.execute("SELECT 1 FROM projects WHERE id=? AND tenant_id=?", (project_id,tenant_id)).fetchone():
            raise HTTPException(404, "Project not found")
        rows = db.execute("SELECT id,job_id,label,state_json,created_at FROM execution_checkpoints WHERE project_id=? AND tenant_id=? ORDER BY created_at DESC", (project_id,tenant_id)).fetchall()
    return [{"id":r["id"],"job_id":r["job_id"],"label":r["label"],"state":json.loads(r["state_json"]),"created_at":r["created_at"]} for r in rows]

def _plan_digest(plan_json: str) -> str:
    parsed = json.loads(plan_json)
    canonical = json.dumps(parsed, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _append_governance_event(db, tenant_id: str, event_type: str, entity_id: str, payload: dict) -> dict:
    payload_json = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    previous = db.execute("SELECT event_hash FROM governance_audit_chain WHERE tenant_id=? ORDER BY id DESC LIMIT 1", (tenant_id,)).fetchone()
    previous_hash = previous["event_hash"] if previous else "0" * 64
    material = "\n".join((tenant_id, event_type, entity_id, payload_json, previous_hash))
    event_hash = hashlib.sha256(material.encode("utf-8")).hexdigest()
    db.execute("INSERT INTO governance_audit_chain(tenant_id,event_type,entity_id,payload_json,previous_hash,event_hash) VALUES(?,?,?,?,?,?)", (tenant_id,event_type,entity_id,payload_json,previous_hash,event_hash))
    return {"event_hash": event_hash, "previous_hash": previous_hash}


class PlanDecisionIn(BaseModel):
    decision: str = Field(pattern="^(approved|rejected)$")
    comment: str = Field(default="", max_length=2000)

class PlanActionDecisionIn(BaseModel):
    action_index: int = Field(ge=0, le=100)
    decision: str = Field(pattern="^(approved|rejected)$")
    comment: str = Field(default="", max_length=2000)

class ActionDispatchIn(BaseModel):
    action_index: int = Field(ge=0, le=100)
    idempotency_key: str = Field(min_length=12, max_length=128, pattern="^[A-Za-z0-9._:-]+$")

class ActionDispatchCancelIn(BaseModel):
    reason: str = Field(default="", max_length=2000)

@app.post("/api/v1/projects/{project_id}/expert-team", status_code=201)
def build_expert_team(request: Request, project_id: str, tenant_id: str = Depends(require_permission("project.update"))):
    """Create a deterministic role blueprint; these are not autonomous LLM agents."""
    with connect(settings.db_path) as db, transaction(db):
        project = db.execute("SELECT id,name FROM projects WHERE id=? AND tenant_id=?", (project_id, tenant_id)).fetchone()
        if not project:
            raise HTTPException(404, "Project not found")
        counts = db.execute("SELECT COUNT(*) total, SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) completed, SUM(CASE WHEN status='blocked' THEN 1 ELSE 0 END) blocked FROM tasks WHERE project_id=? AND tenant_id=?", (project_id, tenant_id)).fetchone()
        team = [{"role":"project_director","purpose":"تحديد الأولويات ومتابعة الخطة","mode":"rules_based"}]
        if int(counts["total"] or 0) == 0:
            team.append({"role":"business_analyst","purpose":"تحويل أهداف المشروع إلى مهام قابلة للقياس","mode":"rules_based"})
        else:
            team.append({"role":"delivery_planner","purpose":"ترتيب المهام والاعتماديات","mode":"rules_based"})
        if int(counts["blocked"] or 0):
            team.append({"role":"risk_specialist","purpose":"تحليل العوائق وأسباب التعثر","mode":"rules_based"})
        team.append({"role":"quality_auditor","purpose":"مراجعة شروط القبول والاختبارات","mode":"rules_based"})
        basis = {"total_tasks":int(counts["total"] or 0),"completed_tasks":int(counts["completed"] or 0),"blocked_tasks":int(counts["blocked"] or 0),"llm_used":False}
        sid = str(uuid.uuid4())
        db.execute("INSERT INTO expert_team_snapshots(id,tenant_id,project_id,team_json,basis_json) VALUES(?,?,?,?,?)", (sid,tenant_id,project_id,json.dumps(team,ensure_ascii=False),json.dumps(basis)))
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)", (tenant_id,_actor_id(request),"expert_team.generated","project",project_id,json.dumps({"snapshot_id":sid,"roles":len(team)})))
    return {"id":sid,"project_id":project_id,"team":team,"basis":basis,"notice":"أدوار تخطيطية حتمية وليست وكلاء ذكاء اصطناعي مستقلين"}

@app.post("/api/v1/projects/{project_id}/plans", status_code=201)
def create_strategy_plan(request: Request, project_id: str, tenant_id: str = Depends(require_permission("plan.propose"))):
    """Turn current deterministic triage into a reviewable draft plan."""
    with connect(settings.db_path) as db, transaction(db):
        project = db.execute("SELECT id,name FROM projects WHERE id=? AND tenant_id=?", (project_id,tenant_id)).fetchone()
        if not project:
            raise HTTPException(404,"Project not found")
        tasks = db.execute("""SELECT t.id,t.title,t.status,t.priority FROM tasks t
            WHERE t.project_id=? AND t.tenant_id=? AND t.status IN ('pending','in_progress')
            AND NOT EXISTS (SELECT 1 FROM task_dependencies d JOIN tasks dep ON dep.id=d.depends_on_task_id
              WHERE d.task_id=t.id AND dep.status<>'completed')
            ORDER BY t.priority ASC,t.created_at ASC LIMIT 5""", (project_id,tenant_id)).fetchall()
        blocked = db.execute("SELECT COUNT(*) n FROM tasks WHERE project_id=? AND tenant_id=? AND status='blocked'", (project_id,tenant_id)).fetchone()["n"]
        previous = db.execute("SELECT COALESCE(MAX(plan_version),0) v FROM strategy_plans WHERE project_id=? AND tenant_id=?", (project_id,tenant_id)).fetchone()["v"]
        actions = [{"sequence":i+1,"kind":"review_task","task_id":t["id"],"title":t["title"],"priority":t["priority"],"acceptance":"تحديث حالة المهمة وإرفاق نتيجة قابلة للتحقق"} for i,t in enumerate(tasks)]
        if not actions:
            actions = [{"sequence":1,"kind":"resolve_blockers" if blocked else "define_tasks","task_id":None,"title":"معالجة العوائق القائمة" if blocked else "إضافة مهام واضحة للمشروع","priority":1,"acceptance":"وجود مهام قابلة للتنفيذ دون اعتماديات غير محلولة"}]
        plan = {"project_id":project_id,"actions":actions,"blocked_task_count":int(blocked),"execution_policy":"human_approval_required","external_side_effects":False}
        pid = str(uuid.uuid4()); version = int(previous)+1
        db.execute("INSERT INTO strategy_plans(id,tenant_id,project_id,plan_version,title,rationale,plan_json) VALUES(?,?,?,?,?,?,?)", (pid,tenant_id,project_id,version,f"خطة العمل {version}","مبنية على حالة المهام والاعتماديات الحالية",json.dumps(plan,ensure_ascii=False)))
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)", (tenant_id,_actor_id(request),"strategy_plan.created","strategy_plan",pid,json.dumps({"version":version,"actions":len(actions)})))
    return {"id":pid,"version":version,"status":"draft",**plan}

@app.get("/api/v1/projects/{project_id}/plans")
def list_strategy_plans(project_id: str, tenant_id: str = Depends(require_permission("project.read"))):
    with connect(settings.db_path) as db:
        if not db.execute("SELECT 1 FROM projects WHERE id=? AND tenant_id=?",(project_id,tenant_id)).fetchone():
            raise HTTPException(404,"Project not found")
        rows = db.execute("SELECT id,plan_version,title,rationale,plan_json,status,created_at,decided_at,decided_by FROM strategy_plans WHERE project_id=? AND tenant_id=? ORDER BY plan_version DESC",(project_id,tenant_id)).fetchall()
    return [{**{k:r[k] for k in ("id","plan_version","title","rationale","status","created_at","decided_at","decided_by")},"plan":json.loads(r["plan_json"])} for r in rows]

@app.get("/api/v1/projects/{project_id}/plans/{plan_id}/diff")
def compare_strategy_plan(project_id: str, plan_id: str, tenant_id: str = Depends(require_permission("project.read"))):
    """Read-only comparison against the immediately preceding plan version."""
    with connect(settings.db_path) as db:
        current = db.execute("SELECT id,plan_version,plan_json FROM strategy_plans WHERE id=? AND project_id=? AND tenant_id=?",(plan_id,project_id,tenant_id)).fetchone()
        if not current:
            raise HTTPException(404,"Plan not found")
        previous = db.execute("SELECT id,plan_version,plan_json FROM strategy_plans WHERE project_id=? AND tenant_id=? AND plan_version<? ORDER BY plan_version DESC LIMIT 1",(project_id,tenant_id,current["plan_version"])).fetchone()
    current_actions = json.loads(current["plan_json"]).get("actions",[])
    previous_actions = json.loads(previous["plan_json"]).get("actions",[]) if previous else []
    def fingerprint(action):
        return hashlib.sha256(json.dumps(action,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
    old = {fingerprint(a):a for a in previous_actions}
    new = {fingerprint(a):a for a in current_actions}
    return {"plan_id":plan_id,"version":current["plan_version"],"compared_to_version":previous["plan_version"] if previous else None,
            "added_actions":[a for k,a in new.items() if k not in old],"removed_actions":[a for k,a in old.items() if k not in new],
            "unchanged_action_count":len(set(old)&set(new)),"read_only":True}

@app.get("/api/v1/plans/{plan_id}/approvals")
def list_plan_approvals(plan_id: str, tenant_id: str = Depends(require_permission("plan.review"))):
    with connect(settings.db_path) as db:
        plan = db.execute("SELECT id FROM strategy_plans WHERE id=? AND tenant_id=?",(plan_id,tenant_id)).fetchone()
        if not plan:
            raise HTTPException(404,"Plan not found")
        decisions = db.execute("SELECT decision,actor,comment,created_at FROM approval_events WHERE plan_id=? AND tenant_id=? ORDER BY id",(plan_id,tenant_id)).fetchall()
        actions = db.execute("SELECT action_index,action_key,decision,actor,comment,created_at,expires_at,plan_sha256 FROM plan_action_approvals WHERE plan_id=? AND tenant_id=? ORDER BY action_index",(plan_id,tenant_id)).fetchall()
    return {"plan_decisions":[dict(r) for r in decisions],"action_decisions":[dict(r) for r in actions]}

@app.post("/api/v1/plans/{plan_id}/action-decision",status_code=201)
def decide_plan_action(plan_id: str, body: PlanActionDecisionIn, request: Request, tenant_id: str = Depends(require_permission("action.review"))):
    required = "action.approve" if body.decision == "approved" else "action.reject"
    actor = request.state.principal
    actor_id = _actor_id(request)
    if not authorize(actor.get("role", ""), required).allowed:
        raise HTTPException(status_code=403, detail={"code": "permission_denied", "required_permission": required})
    with connect(settings.db_path) as db, transaction(db):
        plan = db.execute("SELECT id,project_id,status,plan_json FROM strategy_plans WHERE id=? AND tenant_id=?",(plan_id,tenant_id)).fetchone()
        if not plan:
            raise HTTPException(404,"Plan not found")
        if plan["status"] != "approved":
            raise HTTPException(409,"Approve the parent plan before reviewing individual actions")
        actions = json.loads(plan["plan_json"]).get("actions",[])
        if body.action_index >= len(actions):
            raise HTTPException(422,"Action index does not exist in this plan")
        action = actions[body.action_index]
        action_key = hashlib.sha256(json.dumps(action,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
        if db.execute("SELECT 1 FROM plan_action_approvals WHERE tenant_id=? AND plan_id=? AND action_key=?",(tenant_id,plan_id,action_key)).fetchone():
            raise HTTPException(409,"This plan action already has a final decision")
        digest = _plan_digest(plan["plan_json"])
        expires_at = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
        db.execute("INSERT INTO plan_action_approvals(id,tenant_id,project_id,plan_id,action_key,action_index,decision,actor,comment,plan_sha256,expires_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",(str(uuid.uuid4()),tenant_id,plan["project_id"],plan_id,action_key,body.action_index,body.decision,actor_id,body.comment,digest,expires_at))
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",(tenant_id,actor_id,f"strategy_plan.action.{body.decision}","strategy_plan",plan_id,json.dumps({"action_index":body.action_index,"action_key":action_key},ensure_ascii=False)))
        _append_governance_event(db,tenant_id,f"action.{body.decision}",plan_id,{"actor_id":actor_id,"action_index":body.action_index,"action_key":action_key,"plan_sha256":digest,"expires_at":expires_at})
    return {"plan_id":plan_id,"action_index":body.action_index,"decision":body.decision,"execution_started":False,"note":"تم تسجيل مراجعة الإجراء فقط؛ لا يوجد تنفيذ تلقائي"}


@app.get("/api/v1/projects/{project_id}/action-dispatch-intents")
def list_action_dispatch_intents(project_id: str, tenant_id: str = Depends(require_permission("execution.read"))):
    """List approved-action handoff intents; this is not an execution queue."""
    with connect(settings.db_path) as db:
        if not db.execute("SELECT 1 FROM projects WHERE id=? AND tenant_id=?",(project_id,tenant_id)).fetchone():
            raise HTTPException(404,"Project not found")
        rows = db.execute("""SELECT id,plan_id,action_index,idempotency_key,status,requested_by,
            cancelled_by,cancellation_reason,created_at,cancelled_at
            FROM plan_action_dispatch_intents WHERE project_id=? AND tenant_id=? ORDER BY created_at DESC,id""",(project_id,tenant_id)).fetchall()
    return {"items":[dict(r) for r in rows],"execution_started":False,"dispatch_supported":False}

@app.post("/api/v1/plans/{plan_id}/action-dispatch-intents",status_code=201)
def create_action_dispatch_intent(plan_id: str, body: ActionDispatchIn, request: Request, tenant_id: str = Depends(require_permission("dispatch.submit"))):
    """Record an explicit handoff intent for an already approved action; never executes it."""
    actor_id = _actor_id(request)
    with connect(settings.db_path) as db, transaction(db):
        plan = db.execute("SELECT id,project_id,status,plan_json FROM strategy_plans WHERE id=? AND tenant_id=?",(plan_id,tenant_id)).fetchone()
        if not plan:
            raise HTTPException(404,"Plan not found")
        if plan["status"] != "approved":
            raise HTTPException(409,"Parent plan must be approved first")
        actions = json.loads(plan["plan_json"]).get("actions",[])
        if body.action_index >= len(actions):
            raise HTTPException(422,"Action index does not exist in this plan")
        action = actions[body.action_index]
        action_key = hashlib.sha256(json.dumps(action,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
        digest = _plan_digest(plan["plan_json"])
        prior_review = db.execute("SELECT decision,plan_sha256,expires_at FROM plan_action_approvals WHERE tenant_id=? AND plan_id=? AND action_index=?",(tenant_id,plan_id,body.action_index)).fetchone()
        if prior_review and prior_review["plan_sha256"] != digest:
            raise HTTPException(409,"Plan content changed after approval; review is invalid")
        approval = db.execute("SELECT decision,plan_sha256,expires_at FROM plan_action_approvals WHERE tenant_id=? AND plan_id=? AND action_key=?",(tenant_id,plan_id,action_key)).fetchone()
        if not approval or approval["decision"] != "approved":
            raise HTTPException(409,"The individual action requires explicit approval before handoff")
        if not approval["expires_at"] or datetime.fromisoformat(approval["expires_at"]) <= datetime.now(timezone.utc):
            raise HTTPException(409,"Action approval expired; a new review is required")
        existing = db.execute("SELECT * FROM plan_action_dispatch_intents WHERE tenant_id=? AND idempotency_key=?",(tenant_id,body.idempotency_key)).fetchone()
        if existing:
            if existing["plan_id"] != plan_id or existing["action_key"] != action_key:
                raise HTTPException(409,"Idempotency key was already used for a different action")
            if existing["status"] != "ready":
                raise HTTPException(409,"This handoff intent was cancelled and cannot be replayed")
            return {"id":existing["id"],"status":existing["status"],"idempotent_replay":True,"execution_started":False}
        if db.execute("SELECT 1 FROM plan_action_dispatch_intents WHERE tenant_id=? AND plan_id=? AND action_key=?",(tenant_id,plan_id,action_key)).fetchone():
            raise HTTPException(409,"A handoff intent already exists for this action")
        iid = str(uuid.uuid4())
        db.execute("""INSERT INTO plan_action_dispatch_intents
            (id,tenant_id,project_id,plan_id,action_key,action_index,idempotency_key,status,requested_by,plan_sha256)
            VALUES(?,?,?,?,?,?,?,'ready',?,?)""",(iid,tenant_id,plan["project_id"],plan_id,action_key,body.action_index,body.idempotency_key,actor_id,digest))
        _append_governance_event(db,tenant_id,"dispatch_intent.created",iid,{"actor_id":actor_id,"plan_id":plan_id,"action_key":action_key,"plan_sha256":digest})
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",(tenant_id,actor_id,"strategy_plan.action_handoff_intent.created","strategy_plan",plan_id,json.dumps({"intent_id":iid,"action_index":body.action_index,"execution_started":False},ensure_ascii=False)))
    return {"id":iid,"plan_id":plan_id,"action_index":body.action_index,"status":"ready","execution_started":False,"dispatch_supported":False,"note":"تم تسجيل طلب تسليم داخلي فقط؛ لا يوجد عامل تنفيذ أو اتصال خارجي مرتبط بهذا السجل."}

@app.post("/api/v1/action-dispatch-intents/{intent_id}/cancel")
def cancel_action_dispatch_intent(intent_id: str, body: ActionDispatchCancelIn, request: Request, tenant_id: str = Depends(require_permission("dispatch.cancel"))):
    actor_id = _actor_id(request)
    with connect(settings.db_path) as db, transaction(db):
        row = db.execute("SELECT id,plan_id,status FROM plan_action_dispatch_intents WHERE id=? AND tenant_id=?",(intent_id,tenant_id)).fetchone()
        if not row:
            raise HTTPException(404,"Handoff intent not found")
        if row["status"] != "ready":
            raise HTTPException(409,"Only ready handoff intents can be cancelled")
        changed = db.execute("UPDATE plan_action_dispatch_intents SET status='cancelled',cancelled_by=?,cancellation_reason=?,cancelled_at=CURRENT_TIMESTAMP WHERE id=? AND tenant_id=? AND status='ready'",(actor_id,body.reason,intent_id,tenant_id)).rowcount
        if changed != 1:
            raise HTTPException(409,"Handoff intent state changed concurrently")
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",(tenant_id,actor_id,"strategy_plan.action_handoff_intent.cancelled","strategy_plan",row["plan_id"],json.dumps({"intent_id":intent_id,"reason":body.reason},ensure_ascii=False)))
        _append_governance_event(db,tenant_id,"dispatch_intent.cancelled",intent_id,{"actor_id":actor_id,"plan_id":row["plan_id"],"reason":body.reason})
    return {"id":intent_id,"status":"cancelled","execution_started":False}

@app.post("/api/v1/plans/{plan_id}/decision")
def decide_strategy_plan(plan_id: str, body: PlanDecisionIn, request: Request, tenant_id: str = Depends(require_permission("plan.review"))):
    required = "plan.approve" if body.decision == "approved" else "plan.reject"
    actor = request.state.principal
    actor_id = _actor_id(request)
    if not authorize(actor.get("role", ""), required).allowed:
        raise HTTPException(status_code=403, detail={"code": "permission_denied", "required_permission": required})
    with connect(settings.db_path) as db, transaction(db):
        plan = db.execute("SELECT id,status FROM strategy_plans WHERE id=? AND tenant_id=?",(plan_id,tenant_id)).fetchone()
        if not plan:
            raise HTTPException(404,"Plan not found")
        if plan["status"] != "draft":
            raise HTTPException(409,"Only draft plans can receive a decision")
        changed = db.execute("UPDATE strategy_plans SET status=?,decided_at=CURRENT_TIMESTAMP,decided_by=? WHERE id=? AND tenant_id=? AND status='draft'",(body.decision,actor_id,plan_id,tenant_id)).rowcount
        if changed != 1:
            raise HTTPException(409,"Plan decision already recorded")
        db.execute("INSERT INTO approval_events(tenant_id,plan_id,decision,actor,comment) VALUES(?,?,?,?,?)",(tenant_id,plan_id,body.decision,actor_id,body.comment))
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",(tenant_id,actor_id,f"strategy_plan.{body.decision}","strategy_plan",plan_id,json.dumps({"actor_id":actor_id,"comment":body.comment},ensure_ascii=False)))
        _append_governance_event(db,tenant_id,f"plan.{body.decision}",plan_id,{"actor_id":actor_id,"comment":body.comment})
    return {"id":plan_id,"status":body.decision,"note":"القرار يسجل اعتماد الخطة فقط؛ لا ينفذ إجراءات خارجية أو يرسل أوامر إلى ChatGPT"}


@app.get("/api/v1/governance/audit-chain")
def verify_governance_audit_chain(tenant_id: str = Depends(require_permission("audit.read"))):
    """Verify the tenant's append-only hash chain; this detects edits, not privileged deletion."""
    with connect(settings.db_path) as db:
        rows = db.execute("SELECT id,event_type,entity_id,payload_json,previous_hash,event_hash,created_at FROM governance_audit_chain WHERE tenant_id=? ORDER BY id", (tenant_id,)).fetchall()
    previous = "0" * 64
    for sequence, row in enumerate(rows, start=1):
        material = "\n".join((tenant_id,row["event_type"],row["entity_id"],row["payload_json"],previous))
        expected = hashlib.sha256(material.encode("utf-8")).hexdigest()
        if row["previous_hash"] != previous or row["event_hash"] != expected:
            return {"valid":False,"checked_events":sequence-1,"broken_at":sequence,"event_id":int(row["id"])}
        previous = row["event_hash"]
    return {"valid":True,"checked_events":len(rows),"head_hash":previous}


class ProgressReportIn(BaseModel):
    title: str = Field(default="تقرير إنجاز مستورد", min_length=1, max_length=200)
    source_label: str = Field(default="pasted_report", max_length=80)
    text: str = Field(min_length=1, max_length=MAX_REPORT_CHARS)

@app.post("/api/v1/projects/{project_id}/reports/import", status_code=201)
def import_progress_report(request: Request, project_id: str, body: ProgressReportIn, tenant_id: str = Depends(require_permission("project.update"))):
    """Store source report and conservative findings; never mutate project tasks."""
    findings = parse_progress_report(body.text)
    report_id = str(uuid.uuid4())
    digest = hashlib.sha256(body.text.encode("utf-8")).hexdigest()
    with connect(settings.db_path) as db, transaction(db):
        if not db.execute("SELECT 1 FROM projects WHERE id=? AND tenant_id=?", (project_id,tenant_id)).fetchone():
            raise HTTPException(404,"Project not found")
        db.execute("INSERT INTO progress_reports(id,tenant_id,project_id,title,source_label,content_sha256,character_count,raw_text) VALUES(?,?,?,?,?,?,?,?)",(report_id,tenant_id,project_id,body.title,body.source_label,digest,len(body.text),body.text))
        for item in findings:
            db.execute("INSERT INTO progress_report_findings(id,tenant_id,report_id,line_content,reported_status,confidence) VALUES(?,?,?,?,?,?)",(str(uuid.uuid4()),tenant_id,report_id,item["content"],item["reported_status"],item["confidence"]))
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",(tenant_id,_actor_id(request),"progress_report.imported","progress_report",report_id,json.dumps({"findings":len(findings),"sha256":digest})))
    return {"id":report_id,"project_id":project_id,"title":body.title,"sha256":digest,"character_count":len(body.text),"findings_count":len(findings),"findings":findings,"notice":"المحتوى مستورد وغير موثوق؛ الحالات المذكورة ادعاءات من التقرير ولا تغير المهام أو تقدم المشروع تلقائياً"}

@app.get("/api/v1/projects/{project_id}/reports")
def list_progress_reports(project_id: str, tenant_id: str = Depends(require_permission("project.read"))):
    with connect(settings.db_path) as db:
        if not db.execute("SELECT 1 FROM projects WHERE id=? AND tenant_id=?",(project_id,tenant_id)).fetchone():
            raise HTTPException(404,"Project not found")
        reports = db.execute("SELECT id,title,source_label,content_sha256,character_count,imported_at FROM progress_reports WHERE project_id=? AND tenant_id=? ORDER BY imported_at DESC",(project_id,tenant_id)).fetchall()
        result=[]
        for report in reports:
            findings=db.execute("SELECT id,line_content,reported_status,confidence,review_status FROM progress_report_findings WHERE report_id=? AND tenant_id=? ORDER BY created_at",(report["id"],tenant_id)).fetchall()
            result.append({**dict(report),"findings":[dict(f) for f in findings]})
    return result


class FindingReviewIn(BaseModel):
    decision: str = Field(pattern="^(accepted|rejected)$")
    task_id: str | None = None
    comment: str = Field(default="", max_length=2000)


def _normalise_words(value: str) -> set[str]:
    value = value.casefold()
    value = re.sub(r"[^\w\s]", " ", value, flags=re.UNICODE)
    return {w for w in value.split() if len(w) > 1}


@app.get("/api/v1/projects/{project_id}/reports/{report_id}/suggestions")
def report_task_suggestions(project_id: str, report_id: str, tenant_id: str = Depends(require_permission("project.read"))):
    """Return deterministic task-link suggestions; suggestions never mutate tasks."""
    with connect(settings.db_path) as db:
        report = db.execute("SELECT id FROM progress_reports WHERE id=? AND project_id=? AND tenant_id=?", (report_id,project_id,tenant_id)).fetchone()
        if not report:
            raise HTTPException(404, "Report not found")
        findings = db.execute("SELECT id,line_content,reported_status,review_status FROM progress_report_findings WHERE report_id=? AND tenant_id=? ORDER BY created_at", (report_id,tenant_id)).fetchall()
        tasks = db.execute("SELECT id,title,details,status FROM tasks WHERE project_id=? AND tenant_id=?", (project_id,tenant_id)).fetchall()
    result=[]
    for finding in findings:
        source_words = _normalise_words(finding["line_content"])
        candidates=[]
        for task in tasks:
            task_words = _normalise_words(task["title"] + " " + task["details"])
            union = source_words | task_words
            overlap = len(source_words & task_words) / len(union) if union else 0.0
            sequence = SequenceMatcher(None, " ".join(sorted(source_words)), " ".join(sorted(task_words))).ratio()
            score = round(max(overlap, sequence * 0.65), 3)
            if score >= 0.15:
                candidates.append({"task_id":task["id"],"title":task["title"],"current_status":task["status"],"score":score})
        candidates.sort(key=lambda x: (-x["score"], x["title"]))
        result.append({"finding_id":finding["id"],"claim":finding["line_content"],"reported_status":finding["reported_status"],"review_status":finding["review_status"],"suggestions":candidates[:3],"automatic_match":False})
    return {"project_id":project_id,"report_id":report_id,"findings":result,"notice":"الاقتراحات تقريبية ولا تربط أو تعدل المهام دون مراجعة بشرية"}


@app.post("/api/v1/projects/{project_id}/reports/{report_id}/findings/{finding_id}/review")
def review_report_finding(request: Request, project_id: str, report_id: str, finding_id: str, body: FindingReviewIn, tenant_id: str = Depends(require_permission("task.update"))):
    """Human review; task status changes only when accepted with an explicit same-project task link."""
    with connect(settings.db_path) as db, transaction(db):
        finding = db.execute("""SELECT f.id,f.reported_status,f.review_status FROM progress_report_findings f
            JOIN progress_reports r ON r.id=f.report_id AND r.tenant_id=f.tenant_id
            WHERE f.id=? AND f.report_id=? AND r.project_id=? AND f.tenant_id=?""", (finding_id,report_id,project_id,tenant_id)).fetchone()
        if not finding:
            raise HTTPException(404,"Finding not found")
        if finding["review_status"] != "unreviewed":
            raise HTTPException(409,"Finding has already been reviewed")
        task = None
        if body.task_id:
            task = db.execute("SELECT id,status FROM tasks WHERE id=? AND project_id=? AND tenant_id=?", (body.task_id,project_id,tenant_id)).fetchone()
            if not task:
                raise HTTPException(422,"Linked task must belong to this project")
        if body.decision == "accepted" and finding["reported_status"] in {"reported_completed","reported_pending","reported_blocked"} and not task:
            raise HTTPException(422,"An explicit same-project task_id is required to apply a reported status")
        db.execute("UPDATE progress_report_findings SET review_status=?,matched_task_id=?,review_comment=?,reviewed_at=CURRENT_TIMESTAMP WHERE id=? AND tenant_id=?", (body.decision,body.task_id,body.comment,finding_id,tenant_id))
        changed_status = None
        if body.decision == "accepted" and task:
            mapping = {"reported_completed":"completed","reported_pending":"pending","reported_blocked":"blocked"}
            changed_status = mapping.get(finding["reported_status"])
            if changed_status:
                db.execute("UPDATE tasks SET status=?,updated_at=CURRENT_TIMESTAMP WHERE id=? AND tenant_id=?", (changed_status,body.task_id,tenant_id))
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)", (tenant_id,_actor_id(request),f"report_finding.{body.decision}","progress_report_finding",finding_id,json.dumps({"report_id":report_id,"project_id":project_id,"task_id":body.task_id,"task_status_applied":changed_status,"comment":body.comment},ensure_ascii=False)))
    return {"finding_id":finding_id,"review_status":body.decision,"matched_task_id":body.task_id,"task_status_applied":changed_status,"note":"تم تطبيق الحالة فقط بعد قرار قبول صريح وربط المهمة يدوياً" if changed_status else "تم تسجيل المراجعة دون تغيير حالة أي مهمة"}


class ArchiveAnalysisIn(BaseModel):
    filename: str = Field(min_length=1, max_length=180)
    content_base64: str = Field(min_length=1, max_length=16777224)


@app.post("/api/v1/projects/{project_id}/archives/analyze", status_code=201)
def analyze_project_archive(request: Request, project_id: str, body: ArchiveAnalysisIn, tenant_id: str = Depends(require_permission("project.update"))):
    """Inspect a ZIP without extracting or executing its contents; persist only the report."""
    with connect(settings.db_path) as db:
        if not db.execute("SELECT 1 FROM projects WHERE id=? AND tenant_id=?", (project_id, tenant_id)).fetchone():
            raise HTTPException(404, "Project not found")
    try:
        report = analyze_zip_base64(body.filename, body.content_base64)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    report_id = str(uuid.uuid4())
    with connect(settings.db_path) as db, transaction(db):
        db.execute("INSERT INTO archive_analysis_reports(id,tenant_id,project_id,filename,archive_sha256,compressed_bytes,entry_count,risk_level,report_json) VALUES(?,?,?,?,?,?,?,?,?)", (report_id,tenant_id,project_id,report["filename"],report["archive_sha256"],report["compressed_bytes"],report["entry_count"],report["risk_level"],json.dumps(report,ensure_ascii=False)))
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)", (tenant_id,_actor_id(request),"archive.analyzed","archive_analysis",report_id,json.dumps({"sha256":report["archive_sha256"],"risk_level":report["risk_level"],"entry_count":report["entry_count"]})))
    return {"id":report_id,"project_id":project_id,**report}


@app.get("/api/v1/projects/{project_id}/archives/analyses")
def list_archive_analyses(project_id: str, tenant_id: str = Depends(require_permission("project.read"))):
    with connect(settings.db_path) as db:
        if not db.execute("SELECT 1 FROM projects WHERE id=? AND tenant_id=?", (project_id,tenant_id)).fetchone():
            raise HTTPException(404,"Project not found")
        rows = db.execute("SELECT id,filename,archive_sha256,compressed_bytes,entry_count,risk_level,created_at FROM archive_analysis_reports WHERE project_id=? AND tenant_id=? ORDER BY created_at DESC",(project_id,tenant_id)).fetchall()
    return [dict(row) for row in rows]


class ArchiveCompareIn(BaseModel):
    baseline_analysis_id: str = Field(min_length=1, max_length=80)
    candidate_analysis_id: str = Field(min_length=1, max_length=80)


class ContextSnapshotIn(BaseModel):
    label: str = Field(default="استعادة نقطة العمل", min_length=1, max_length=180)


class ContextBundlePreviewIn(BaseModel):
    bundle: dict = Field()


class RestorePlanIn(BaseModel):
    bundle: dict = Field()
    label: str = Field(default="Imported recovery review", min_length=1, max_length=160)

class RestorePlanReviewIn(BaseModel):
    decision: str = Field(pattern="^(approve|reject)$")
    reviewer_note: str = Field(default="", max_length=2000)


def _compare_archive_reports(baseline: dict, candidate: dict) -> dict:
    """Compare analyzed entry manifests; never extracts or executes archive content."""
    old = {entry["path"]: entry for entry in baseline.get("entries", [])}
    new = {entry["path"]: entry for entry in candidate.get("entries", [])}
    old_paths, new_paths = set(old), set(new)
    added = sorted(new_paths - old_paths)
    removed = sorted(old_paths - new_paths)
    modified, unchanged, unverified = [], [], []
    sensitive = re.compile(r"(^|/)(\.env(?:\.[^/]*)?|secrets?(?:\.[^/]*)?|credentials(?:\.[^/]*)?|[^/]*\.(?:pem|key)|id_rsa|id_ed25519)(/|$)", re.I)
    sensitive_changes = []
    for path in sorted(old_paths & new_paths):
        a, b = old[path].get("sha256"), new[path].get("sha256")
        if a is None or b is None:
            unverified.append(path)
        elif a != b:
            modified.append(path)
            if sensitive.search(path): sensitive_changes.append(path)
        else:
            unchanged.append(path)
    for path in added + removed:
        if sensitive.search(path): sensitive_changes.append(path)
    findings = []
    if candidate.get("risk_level") in {"high", "critical"}:
        findings.append({"severity":candidate["risk_level"],"code":"candidate_archive_risk","message":"Candidate archive has security findings; do not promote it automatically"})
    if sensitive_changes:
        findings.append({"severity":"high","code":"sensitive_file_changes","paths":sorted(set(sensitive_changes)),"message":"Sensitive configuration or credential-like paths changed"})
    if removed:
        findings.append({"severity":"review","code":"removed_files","count":len(removed),"message":"Files were removed; verify that none are required"})
    if unverified:
        findings.append({"severity":"review","code":"unverified_content_hashes","count":len(unverified),"message":"Some entries lack content hashes and cannot be compared byte-for-byte"})
    return {
        "baseline_archive_sha256":baseline.get("archive_sha256"),
        "candidate_archive_sha256":candidate.get("archive_sha256"),
        "same_archive":baseline.get("archive_sha256")==candidate.get("archive_sha256"),
        "counts":{"baseline":len(old),"candidate":len(new),"added":len(added),"removed":len(removed),"modified":len(modified),"unchanged":len(unchanged),"unverified":len(unverified)},
        "added":added,"removed":removed,"modified":modified,"unchanged":unchanged,"unverified":unverified,
        "sensitive_changes":sorted(set(sensitive_changes)),"findings":findings,
        "promotion_allowed":not findings and candidate.get("risk_level")=="no_findings" and not unverified,
        "notice":"المقارنة مبنية على بيان الملفات وبصمات الملفات النصية المفحوصة فقط؛ لا تثبت تكافؤاً ثنائياً كاملاً ولا تعتمد الإصدار تلقائياً."
    }


@app.post("/api/v1/projects/{project_id}/archives/compare")
def compare_project_archives(project_id: str, body: ArchiveCompareIn, tenant_id: str = Depends(require_permission("project.read"))):
    with connect(settings.db_path) as db:
        if not db.execute("SELECT 1 FROM projects WHERE id=? AND tenant_id=?", (project_id,tenant_id)).fetchone():
            raise HTTPException(404,"Project not found")
        rows = db.execute("SELECT id,report_json FROM archive_analysis_reports WHERE project_id=? AND tenant_id=? AND id IN (?,?)", (project_id,tenant_id,body.baseline_analysis_id,body.candidate_analysis_id)).fetchall()
    reports = {row["id"]: json.loads(row["report_json"]) for row in rows}
    if body.baseline_analysis_id == body.candidate_analysis_id:
        raise HTTPException(422,"Baseline and candidate must be different analyses")
    if body.baseline_analysis_id not in reports or body.candidate_analysis_id not in reports:
        raise HTTPException(404,"Archive analysis not found in this project")
    comparison = _compare_archive_reports(reports[body.baseline_analysis_id],reports[body.candidate_analysis_id])
    comparison["baseline_analysis_id"] = body.baseline_analysis_id
    comparison["candidate_analysis_id"] = body.candidate_analysis_id
    return comparison



@app.get("/api/v1/projects/{project_id}/recovery/diagnostics")
def get_recovery_diagnostics(project_id: str, tenant_id: str = Depends(require_permission("project.read"))):
    """Read-only diagnosis of blocked tasks and interrupted executions."""
    with connect(settings.db_path) as db:
        if not db.execute("SELECT 1 FROM projects WHERE id=? AND tenant_id=?", (project_id,tenant_id)).fetchone():
            raise HTTPException(404,"Project not found")
        tasks=[dict(r) for r in db.execute("SELECT id,title,status,phase_id FROM tasks WHERE project_id=? AND tenant_id=? ORDER BY priority,id",(project_id,tenant_id)).fetchall()]
        phases=[dict(r) for r in db.execute("SELECT id,name,status FROM project_phases WHERE project_id=? AND tenant_id=? ORDER BY position",(project_id,tenant_id)).fetchall()]
        jobs=[dict(r) for r in db.execute("SELECT id,task_id,job_type,status,attempts,max_attempts,last_error,lease_until,available_at FROM execution_jobs WHERE project_id=? AND tenant_id=? ORDER BY created_at DESC LIMIT 200",(project_id,tenant_id)).fetchall()]
        dependencies=[dict(r) for r in db.execute("SELECT d.task_id,d.depends_on_task_id FROM task_dependencies d JOIN tasks t ON t.id=d.task_id WHERE t.project_id=? AND t.tenant_id=? ORDER BY d.task_id,d.depends_on_task_id",(project_id,tenant_id)).fetchall()]
    return diagnose_recovery(tasks,jobs,phases,dependencies)


@app.get("/api/v1/projects/{project_id}/recovery/jobs/{job_id}/retry-assessment")
def get_retry_assessment(project_id: str, job_id: str, tenant_id: str = Depends(require_permission("execution.read"))):
    """Assess retry safety for one failed job; never schedules or executes it."""
    with connect(settings.db_path) as db:
        project = db.execute("SELECT 1 FROM projects WHERE id=? AND tenant_id=?", (project_id,tenant_id)).fetchone()
        if not project:
            raise HTTPException(404, "Project not found")
        row = db.execute(
            "SELECT id,project_id,task_id,job_type,status,attempts,max_attempts,last_error,lease_until "
            "FROM execution_jobs WHERE id=? AND project_id=? AND tenant_id=?",
            (job_id,project_id,tenant_id),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Execution job not found")
        job = dict(row)
        task_exists = bool(job.get("task_id") and db.execute(
            "SELECT 1 FROM tasks WHERE id=? AND project_id=? AND tenant_id=?",
            (job.get("task_id"),project_id,tenant_id),
        ).fetchone()) if job.get("task_id") else True
    return assess_retry_readiness(job, project_exists=True, task_exists=task_exists)

def _project_context_state(db, project_id: str, tenant_id: str) -> dict:
    """Build a bounded, deterministic, read-only project recovery snapshot."""
    project = db.execute("SELECT id,workspace_id,name,description,status,created_at FROM projects WHERE id=? AND tenant_id=?", (project_id,tenant_id)).fetchone()
    if not project:
        raise HTTPException(404, "Project not found")
    def rows(sql, args=(project_id,tenant_id)):
        return [dict(r) for r in db.execute(sql,args).fetchall()]
    tasks = rows("SELECT id,title,details,status,priority,phase_id,created_at,updated_at FROM tasks WHERE project_id=? AND tenant_id=? ORDER BY created_at,id")
    phases = rows("SELECT id,name,description,position,status,created_at,updated_at FROM project_phases WHERE project_id=? AND tenant_id=? ORDER BY position,id")
    dependencies = rows("SELECT d.task_id,d.depends_on_task_id FROM task_dependencies d JOIN tasks t ON t.id=d.task_id WHERE t.project_id=? ORDER BY d.task_id,d.depends_on_task_id", (project_id,))
    memories = rows("SELECT id,memory_type,content,source,created_at FROM project_memory WHERE project_id=? AND tenant_id=? ORDER BY created_at DESC,id DESC LIMIT 100")
    decisions = rows("SELECT id,title,rationale,status,created_at FROM project_decisions WHERE project_id=? AND tenant_id=? ORDER BY created_at DESC,id DESC LIMIT 100")
    plans = rows("SELECT id,plan_version,title,rationale,plan_json,status,created_at,decided_at,decided_by FROM strategy_plans WHERE project_id=? AND tenant_id=? ORDER BY plan_version DESC LIMIT 20")
    reports = rows("SELECT id,title,source_label,content_sha256,character_count,imported_at FROM progress_reports WHERE project_id=? AND tenant_id=? ORDER BY imported_at DESC,id DESC LIMIT 20")
    archives = rows("SELECT id,filename,archive_sha256,compressed_bytes,entry_count,risk_level,created_at FROM archive_analysis_reports WHERE project_id=? AND tenant_id=? ORDER BY created_at DESC,id DESC LIMIT 20")
    jobs = rows("SELECT id,task_id,job_type,status,attempts,max_attempts,last_error,created_at,updated_at FROM execution_jobs WHERE project_id=? AND tenant_id=? ORDER BY created_at DESC,id DESC LIMIT 50")
    total=len(tasks); completed=sum(1 for t in tasks if t['status']=='completed')
    return {
        "snapshot_schema":1,"project":dict(project),
        "captured_state":{"tasks":tasks,"phases":phases,"dependencies":dependencies,"memory":memories,"decisions":decisions,"strategy_plans":[{**x,"plan":json.loads(x.pop("plan_json"))} for x in plans],"progress_reports":reports,"archive_analyses":archives,"recent_executions":jobs},
        "progress":{"total_tasks":total,"completed_tasks":completed,"percent":round(completed*100/total) if total else 0},
        "resume_hints":{"incomplete_tasks":[{"id":t['id'],"title":t['title'],"status":t['status']} for t in tasks if t['status'] not in ('completed','cancelled')],"failed_or_running_jobs":[j['id'] for j in jobs if j['status'] in ('failed','running')]},
        "limitations":{"automatic_task_mutation":False,"external_chatgpt_submission":False,"snapshot_is_read_only":True}
    }


def _snapshot_prompt(snapshot: dict, snapshot_id: str, digest: str) -> str:
    project=snapshot.get("project",{})
    hints=snapshot.get("resume_hints",{})
    pending=hints.get("incomplete_tasks",[])
    task_lines="\n".join(f"- {t['title']} (id: {t['id']}, status: {t['status']})" for t in pending[:30]) or "- لا توجد مهام غير مكتملة مسجلة"
    return (
        "أمر استئناف مشروع AUTO AI APP\n"
        f"معرف لقطة السياق: {snapshot_id}\nبصمة اللقطة SHA-256: {digest}\n"
        f"المشروع: {project.get('name','غير معروف')}\n"
        f"التقدم المسجل: {snapshot.get('progress',{}).get('percent',0)}%\n"
        "المهام غير المكتملة المسجلة: \n" + task_lines + "\n\n"
        "التعليمات: ابدأ بقراءة السياق والقيود والقرارات والتقارير المرفقة في حزمة الاستئناف. لا تفترض أن الادعاءات الواردة في التقارير صحيحة دون تحقق. لا تعِد المهام المكتملة دون سبب. افصل بين المنفذ فعلياً والمختبر والمتبقي وما يحتاج تدخلاً بشرياً. لا تدّعِ إرسال أو تنفيذ أي إجراء خارجي. استأنف من أعلى أولوية آمنة، واطلب الموافقة قبل العمليات الحساسة.\n"
        "ملاحظة: هذا النص مولّد محلياً للنسخ اليدوي إلى محادثة ChatGPT؛ لا يرسل نفسه تلقائياً."
    )


@app.post("/api/v1/projects/{project_id}/context-snapshots", status_code=201)
def create_context_snapshot(request: Request, project_id: str, body: ContextSnapshotIn, tenant_id: str = Depends(require_permission("project.update"))):
    """Capture a deterministic, tenant-scoped recovery snapshot; never mutates project state."""
    with connect(settings.db_path) as db, transaction(db):
        state = _project_context_state(db,project_id,tenant_id)
        state_json=json.dumps(state,ensure_ascii=False,sort_keys=True,separators=(",",":"))
        if len(state_json.encode("utf-8")) > 2*1024*1024:
            raise HTTPException(413,"Project context snapshot exceeds the 2 MiB safety limit")
        previous=db.execute("SELECT sequence_no,state_sha256 FROM project_context_snapshots WHERE project_id=? AND tenant_id=? ORDER BY sequence_no DESC LIMIT 1",(project_id,tenant_id)).fetchone()
        sequence=(previous['sequence_no']+1) if previous else 1
        previous_hash=previous['state_sha256'] if previous else None
        digest=hashlib.sha256(state_json.encode("utf-8")).hexdigest()
        snapshot_id=str(uuid.uuid4())
        db.execute("INSERT INTO project_context_snapshots(id,tenant_id,project_id,sequence_no,label,state_json,state_sha256,previous_sha256) VALUES(?,?,?,?,?,?,?,?)",(snapshot_id,tenant_id,project_id,sequence,body.label.strip(),state_json,digest,previous_hash))
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",(tenant_id,_actor_id(request),"project.context_snapshot.created","project_context_snapshot",snapshot_id,json.dumps({"project_id":project_id,"sequence":sequence,"sha256":digest})))
    return {"id":snapshot_id,"project_id":project_id,"sequence":sequence,"label":body.label.strip(),"state_sha256":digest,"previous_sha256":previous_hash,"state":state,"integrity":"verified_at_creation"}


@app.get("/api/v1/projects/{project_id}/context-snapshots")
def list_context_snapshots(project_id: str, tenant_id: str = Depends(require_permission("project.read"))):
    with connect(settings.db_path) as db:
        if not db.execute("SELECT 1 FROM projects WHERE id=? AND tenant_id=?",(project_id,tenant_id)).fetchone():
            raise HTTPException(404,"Project not found")
        rows=db.execute("SELECT id,sequence_no,label,state_sha256,previous_sha256,created_at FROM project_context_snapshots WHERE project_id=? AND tenant_id=? ORDER BY sequence_no DESC",(project_id,tenant_id)).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/v1/projects/{project_id}/context-snapshots/{snapshot_id}")
def get_context_snapshot(project_id: str, snapshot_id: str, tenant_id: str = Depends(require_permission("project.read"))):
    with connect(settings.db_path) as db:
        row=db.execute("SELECT id,sequence_no,label,state_json,state_sha256,previous_sha256,created_at FROM project_context_snapshots WHERE id=? AND project_id=? AND tenant_id=?",(snapshot_id,project_id,tenant_id)).fetchone()
        if not row:
            raise HTTPException(404,"Context snapshot not found")
    actual=hashlib.sha256(row['state_json'].encode("utf-8")).hexdigest()
    if actual != row['state_sha256']:
        raise HTTPException(409,"Snapshot integrity verification failed")
    return {"id":row['id'],"sequence":row['sequence_no'],"label":row['label'],"state_sha256":actual,"previous_sha256":row['previous_sha256'],"created_at":row['created_at'],"state":json.loads(row['state_json']),"integrity":"verified"}


@app.get("/api/v1/projects/{project_id}/context-snapshots/{snapshot_id}/resume")
def get_resume_packet(project_id: str, snapshot_id: str, tenant_id: str = Depends(require_permission("project.read"))):
    with connect(settings.db_path) as db:
        row=db.execute("SELECT id,state_json,state_sha256,sequence_no,label FROM project_context_snapshots WHERE id=? AND project_id=? AND tenant_id=?",(snapshot_id,project_id,tenant_id)).fetchone()
        if not row:
            raise HTTPException(404,"Context snapshot not found")
    actual=hashlib.sha256(row['state_json'].encode("utf-8")).hexdigest()
    if actual != row['state_sha256']:
        raise HTTPException(409,"Snapshot integrity verification failed")
    state=json.loads(row['state_json'])
    return {"snapshot_id":snapshot_id,"sequence":row['sequence_no'],"label":row['label'],"state_sha256":actual,"state":state,"resume_prompt":_snapshot_prompt(state,snapshot_id,actual),"delivery":"manual_copy_only","automatic_submission":False}


@app.get("/api/v1/projects/{project_id}/context-snapshots/{snapshot_id}/status")
def get_context_snapshot_status(project_id: str, snapshot_id: str, tenant_id: str = Depends(require_permission("project.read"))):
    """Detect whether live project context has drifted since a snapshot was captured."""
    with connect(settings.db_path) as db:
        row=db.execute("SELECT state_json,state_sha256 FROM project_context_snapshots WHERE id=? AND project_id=? AND tenant_id=?",(snapshot_id,project_id,tenant_id)).fetchone()
        if not row:
            raise HTTPException(404,"Context snapshot not found")
        live=_project_context_state(db,project_id,tenant_id)
    stored_hash=hashlib.sha256(row['state_json'].encode("utf-8")).hexdigest()
    if stored_hash != row['state_sha256']:
        raise HTTPException(409,"Snapshot integrity verification failed")
    live_json=json.dumps(live,ensure_ascii=False,sort_keys=True,separators=(",",":"))
    live_hash=hashlib.sha256(live_json.encode("utf-8")).hexdigest()
    saved=json.loads(row['state_json'])
    changed_sections=sorted(k for k in set(saved)|set(live) if saved.get(k)!=live.get(k))
    return {"snapshot_sha256":stored_hash,"live_sha256":live_hash,"is_current":stored_hash==live_hash,"changed_sections":changed_sections,"notice":"المقارنة تكشف اختلاف بيانات المشروع المسجلة فقط؛ لا تتحقق من الملفات أو الأعمال المنفذة خارج التطبيق."}


@app.get("/api/v1/projects/{project_id}/context-snapshots/{snapshot_id}/bundle")
def export_context_restart_bundle(project_id: str, snapshot_id: str, tenant_id: str = Depends(require_permission("project.read"))):
    """Export a portable JSON restart bundle; importing it never mutates live project state."""
    with connect(settings.db_path) as db:
        row=db.execute("SELECT id,sequence_no,label,state_json,state_sha256,previous_sha256,created_at FROM project_context_snapshots WHERE id=? AND project_id=? AND tenant_id=?",(snapshot_id,project_id,tenant_id)).fetchone()
        if not row:
            raise HTTPException(404,"Context snapshot not found")
    digest=hashlib.sha256(row['state_json'].encode("utf-8")).hexdigest()
    if digest != row['state_sha256']:
        raise HTTPException(409,"Snapshot integrity verification failed")
    state=json.loads(row['state_json'])
    bundle={"format":"auto-ai-context-bundle","format_version":1,"snapshot":{"id":row['id'],"sequence":row['sequence_no'],"label":row['label'],"created_at":row['created_at'],"state_sha256":digest,"previous_sha256":row['previous_sha256']},"state":state,"resume_prompt":_snapshot_prompt(state,row['id'],digest),"import_policy":{"automatic_database_restore":False,"requires_explicit_review":True,"external_submission":False}}
    bundle_bytes=json.dumps(bundle,ensure_ascii=False,sort_keys=True,separators=(",",":" )).encode("utf-8")
    return {**bundle,"bundle_sha256":hashlib.sha256(bundle_bytes).hexdigest()}


@app.post("/api/v1/projects/{project_id}/context-bundles/preview")
def preview_context_bundle(project_id: str, body: ContextBundlePreviewIn, tenant_id: str = Depends(require_permission("project.read"))):
    """Validate and compare an imported restart bundle without mutating any project data."""
    encoded=json.dumps(body.bundle,ensure_ascii=False,sort_keys=True,separators=(",",":" )).encode("utf-8")
    if len(encoded) > 2*1024*1024:
        raise HTTPException(413,"Restart bundle exceeds the 2 MiB safety limit")
    bundle=body.bundle
    if bundle.get("format") != "auto-ai-context-bundle" or bundle.get("format_version") != 1:
        raise HTTPException(422,"Unsupported restart bundle format or version")
    supplied_bundle_hash=bundle.get("bundle_sha256")
    unsigned_bundle={k:v for k,v in bundle.items() if k != "bundle_sha256"}
    unsigned_bytes=json.dumps(unsigned_bundle,ensure_ascii=False,sort_keys=True,separators=(",",":" )).encode("utf-8")
    if not isinstance(supplied_bundle_hash,str) or hashlib.sha256(unsigned_bytes).hexdigest() != supplied_bundle_hash:
        raise HTTPException(409,"Restart bundle envelope SHA-256 verification failed")
    state=bundle.get("state")
    meta=bundle.get("snapshot")
    if not isinstance(state,dict) or not isinstance(meta,dict):
        raise HTTPException(422,"Restart bundle is missing snapshot metadata or state")
    required={"snapshot_schema","project","captured_state","progress","resume_hints"}
    if not required.issubset(state):
        raise HTTPException(422,"Restart bundle state is incomplete")
    canonical=json.dumps(state,ensure_ascii=False,sort_keys=True,separators=(",",":" )).encode("utf-8")
    digest=hashlib.sha256(canonical).hexdigest()
    if digest != meta.get("state_sha256"):
        raise HTTPException(409,"Restart bundle snapshot SHA-256 verification failed")
    if not isinstance(state.get("project"),dict) or not isinstance(state.get("captured_state"),dict):
        raise HTTPException(422,"Restart bundle project or captured state is malformed")
    with connect(settings.db_path) as db:
        live=_project_context_state(db,project_id,tenant_id)
    imported_project=state["project"]
    if not isinstance(imported_project.get("name"),str) or not imported_project.get("name","").strip():
        raise HTTPException(422,"Restart bundle project identity is invalid")
    live_tasks={x.get("id"):x for x in live["captured_state"].get("tasks",[]) if x.get("id")}
    imported_tasks=state["captured_state"].get("tasks",[])
    if not isinstance(imported_tasks,list) or len(imported_tasks)>10000:
        raise HTTPException(422,"Restart bundle task collection is invalid or too large")
    conflicts=[]
    seen_task_ids=set()
    for item in imported_tasks:
        if not isinstance(item,dict) or not isinstance(item.get("id"),str) or not item["id"].strip():
            raise HTTPException(422,"Restart bundle contains a malformed task record")
        if item["id"] in seen_task_ids:
            raise HTTPException(422,"Restart bundle contains duplicate task IDs")
        seen_task_ids.add(item["id"])
        if not isinstance(item.get("title"),str) or not item["title"].strip() or len(item["title"])>240:
            raise HTTPException(422,"Restart bundle task title is invalid")
        if not isinstance(item.get("details",""),str) or len(item.get("details",""))>8000:
            raise HTTPException(422,"Restart bundle task details are invalid")
        if item.get("status") not in {"pending","in_progress","blocked","completed","cancelled"}:
            raise HTTPException(422,"Restart bundle task status is invalid")
        priority=item.get("priority",3)
        if not isinstance(priority,int) or isinstance(priority,bool) or not 1<=priority<=5:
            raise HTTPException(422,"Restart bundle task priority is invalid")
        phase_id=item.get("phase_id")
        if phase_id is not None and not isinstance(phase_id,str):
            raise HTTPException(422,"Restart bundle task phase reference is invalid")
        current=live_tasks.get(item["id"])
        if current and current != item:
            conflicts.append({"entity":"task","id":item["id"],"reason":"same_id_different_content"})
    changed_sections=sorted(k for k in set(state)|set(live) if state.get(k)!=live.get(k))
    return {
        "valid":True,"integrity":"verified","bundle_sha256":supplied_bundle_hash,
        "snapshot_sha256":digest,"source_project":{"id":imported_project.get("id"),"name":imported_project["name"]},
        "target_project":{"id":project_id,"name":live["project"]["name"]},
        "project_identity_matches":imported_project.get("id")==project_id,
        "changed_sections_vs_live":changed_sections,"conflicts":conflicts,
        "conflict_count":len(conflicts),"restore_allowed":False,
        "policy":{"database_mutation":False,"requires_explicit_review":True,"automatic_restore":False},
        "notice":"هذه معاينة تحقق فقط. لا يتم استيراد أو دمج أو استبدال أي بيانات. اختلاف معرف المشروع أو تعارض السجلات يتطلب مراجعة يدوية."
    }


@app.post("/api/v1/projects/{project_id}/restore-plans", status_code=201)
def create_restore_plan(request: Request, project_id: str, body: RestorePlanIn, tenant_id: str = Depends(require_permission("project.update"))):
    """Persist a review-only, create-only restore proposal; never applies imported data."""
    preview = preview_context_bundle(project_id, ContextBundlePreviewIn(bundle=body.bundle), tenant_id)
    if not preview.get("valid"):
        raise HTTPException(422, "Restart bundle did not pass validation")
    if not preview.get("project_identity_matches"):
        raise HTTPException(409, "Source and target project identities differ; a restore plan cannot be created")

    state = body.bundle["state"]
    imported_tasks = state["captured_state"].get("tasks", [])
    with connect(settings.db_path) as db, transaction(db):
        live = _project_context_state(db, project_id, tenant_id)
        live_json = json.dumps(live, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        baseline_hash = hashlib.sha256(live_json.encode("utf-8")).hexdigest()
        live_tasks = {t["id"]: t for t in live["captured_state"].get("tasks", [])}
        existing_phases = {p["id"] for p in live["captured_state"].get("phases", [])}
        candidates = []
        skipped = []
        for item in imported_tasks:
            if item["id"] in live_tasks:
                skipped.append({"source_task_id": item["id"], "reason": "task_id_already_exists_review_required"})
                continue
            status = item.get("status")
            if status not in {"pending", "in_progress", "blocked", "completed", "cancelled"}:
                skipped.append({"source_task_id": item["id"], "reason": "unsupported_task_status"})
                continue
            phase_id = item.get("phase_id")
            if phase_id and phase_id not in existing_phases:
                skipped.append({"source_task_id": item["id"], "reason": "phase_reference_not_present_in_target"})
                continue
            candidates.append({
                "source_task_id": item["id"], "title": item.get("title", ""),
                "details": item.get("details", ""), "status": status,
                "priority": item.get("priority", 3), "phase_id": phase_id,
                "operation": "create_only",
            })
        plan = {
            "label": body.label.strip(), "policy": {
                "mode": "create_only", "overwrite_existing": False,
                "delete_records": False, "merge_dependencies": False,
                "apply_supported": False, "human_approval_required": True,
                "backup_checkpoint_required_before_future_apply": True,
            },
            "summary": {"candidate_create_count": len(candidates), "skipped_count": len(skipped),
                        "source_task_count": len(imported_tasks)},
            "candidate_creates": candidates, "skipped": skipped,
            "source_bundle_sha256": preview["bundle_sha256"],
            "baseline_state_sha256": baseline_hash,
            "target_project_id": project_id,
        }
        plan_id = str(uuid.uuid4())
        db.execute("INSERT INTO restore_plans(id,tenant_id,project_id,source_bundle_sha256,baseline_state_sha256,plan_json) VALUES(?,?,?,?,?,?)",
                   (plan_id, tenant_id, project_id, preview["bundle_sha256"], baseline_hash,
                    json.dumps(plan, ensure_ascii=False, sort_keys=True, separators=(",", ":"))))
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",
                   (tenant_id, _actor_id(request), "project.restore_plan.created", "restore_plan", plan_id,
                    json.dumps({"project_id": project_id, "candidate_creates": len(candidates), "skipped": len(skipped)})))
    return {"id": plan_id, "project_id": project_id, "status": "review_required", "plan": plan,
            "database_mutation": False, "restore_executed": False,
            "notice": "خطة مراجعة محفوظة فقط. لم تُنشأ أو تُعدّل أو تُحذف أي مهمة. يلزم إنشاء نقطة رجوع والتحقق من حداثة خط الأساس وموافقة صريحة قبل أي تنفيذ مستقبلي."}


@app.get("/api/v1/projects/{project_id}/restore-plans")
def list_restore_plans(project_id: str, tenant_id: str = Depends(require_permission("project.read"))):
    with connect(settings.db_path) as db:
        if not db.execute("SELECT 1 FROM projects WHERE id=? AND tenant_id=?", (project_id, tenant_id)).fetchone():
            raise HTTPException(404, "Project not found")
        rows = db.execute("SELECT id,source_bundle_sha256,baseline_state_sha256,status,created_at FROM restore_plans WHERE project_id=? AND tenant_id=? ORDER BY created_at DESC", (project_id, tenant_id)).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/v1/projects/{project_id}/restore-plans/{plan_id}")
def get_restore_plan(project_id: str, plan_id: str, tenant_id: str = Depends(require_permission("project.read"))):
    with connect(settings.db_path) as db:
        row = db.execute("SELECT id,source_bundle_sha256,baseline_state_sha256,plan_json,status,created_at FROM restore_plans WHERE id=? AND project_id=? AND tenant_id=?", (plan_id, project_id, tenant_id)).fetchone()
        if not row:
            raise HTTPException(404, "Restore plan not found")
        live = _project_context_state(db, project_id, tenant_id)
    live_json = json.dumps(live, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    current_hash = hashlib.sha256(live_json.encode("utf-8")).hexdigest()
    baseline_current = current_hash == row["baseline_state_sha256"]
    return {"id": row["id"], "source_bundle_sha256": row["source_bundle_sha256"],
            "baseline_state_sha256": row["baseline_state_sha256"], "current_state_sha256": current_hash,
            "baseline_current": baseline_current, "status": row["status"],
            "created_at": row["created_at"], "plan": json.loads(row["plan_json"]),
            "restore_executed": False,
            "notice": "خط الأساس تغيّر؛ لا يجوز اعتماد أي تنفيذ مستقبلي لهذه الخطة قبل إعادة المعاينة." if not baseline_current else "خط الأساس ما زال مطابقاً وقت الفحص؛ هذا لا يعني أن التنفيذ متاح أو معتمد."}


@app.post("/api/v1/projects/{project_id}/restore-plans/{plan_id}/review")
def review_restore_plan(project_id: str, plan_id: str, body: RestorePlanReviewIn, request: Request, tenant_id: str = Depends(require_permission("plan.review"))):
    """Record a human decision; approval creates a checkpoint but does not restore imported records."""
    required = "plan.approve" if body.decision == "approve" else "plan.reject"
    if not authorize(request.state.principal.get("role", ""), required).allowed:
        raise HTTPException(status_code=403, detail={"code": "permission_denied", "required_permission": required})
    with connect(settings.db_path) as db, transaction(db):
        row = db.execute(
            "SELECT id,status,baseline_state_sha256,plan_json,approved_plan_sha256 FROM restore_plans WHERE id=? AND project_id=? AND tenant_id=?",
            (plan_id, project_id, tenant_id),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Restore plan not found")
        if row["status"] != "review_required":
            raise HTTPException(409, "Restore plan has already been reviewed or closed")

        backup_id = None
        backup_hash = None
        if body.decision == "approve":
            live = _project_context_state(db, project_id, tenant_id)
            live_json = json.dumps(live, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            live_hash = hashlib.sha256(live_json.encode("utf-8")).hexdigest()
            if live_hash != row["baseline_state_sha256"]:
                db.execute("UPDATE restore_plans SET status='stale', reviewed_at=CURRENT_TIMESTAMP, reviewed_by=? WHERE id=? AND tenant_id=?",
                           (_actor_id(request), plan_id, tenant_id))
                db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",
                           (tenant_id, _actor_id(request), "project.restore_plan.stale", "restore_plan", plan_id,
                            json.dumps({"reason":"baseline_changed_before_approval"})))
                return {"id": plan_id, "status": "stale", "backup_snapshot_id": None,
                        "restore_executed": False, "database_restore_mutations": False,
                        "notice": "تغيرت بيانات المشروع؛ تم إبطال الخطة ولم تتم الموافقة أو الاستعادة."}

            previous = db.execute("SELECT sequence_no,state_sha256 FROM project_context_snapshots WHERE project_id=? AND tenant_id=? ORDER BY sequence_no DESC LIMIT 1",
                                  (project_id, tenant_id)).fetchone()
            sequence = (previous["sequence_no"] + 1) if previous else 1
            previous_hash = previous["state_sha256"] if previous else None
            backup_id = str(uuid.uuid4())
            backup_hash = hashlib.sha256(live_json.encode("utf-8")).hexdigest()
            db.execute("INSERT INTO project_context_snapshots(id,tenant_id,project_id,sequence_no,label,state_json,state_sha256,previous_sha256) VALUES(?,?,?,?,?,?,?,?)",
                       (backup_id, tenant_id, project_id, sequence, "Pre-restore approval checkpoint", live_json, backup_hash, previous_hash))

        new_status = "approved" if body.decision == "approve" else "rejected"
        approved_plan_digest = hashlib.sha256(row["plan_json"].encode("utf-8")).hexdigest() if body.decision == "approve" else None
        db.execute("UPDATE restore_plans SET status=?, reviewed_at=CURRENT_TIMESTAMP, reviewed_by=?, approved_plan_sha256=? WHERE id=? AND tenant_id=? AND status='review_required'",
                   (new_status, _actor_id(request), approved_plan_digest, plan_id, tenant_id))
        details = {"decision": body.decision, "reviewer_note": body.reviewer_note,
                   "backup_snapshot_id": backup_id, "backup_sha256": backup_hash,
                   "restore_executed": False}
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",
                   (tenant_id, _actor_id(request), f"project.restore_plan.{new_status}", "restore_plan", plan_id,
                    json.dumps(details, ensure_ascii=False)))

    return {"id": plan_id, "status": new_status, "backup_snapshot_id": backup_id,
            "backup_sha256": backup_hash, "restore_executed": False,
            "database_restore_mutations": False,
            "notice": "تم تسجيل قرار المراجعة وإنشاء نقطة رجوع موثقة. لم تُطبق بيانات الحزمة ولم تتغير المهام." if body.decision == "approve" else "تم رفض الخطة دون تغيير بيانات المشروع."}


@app.post("/api/v1/projects/{project_id}/restore-plans/{plan_id}/apply")
def apply_restore_plan(request: Request, project_id: str, plan_id: str, tenant_id: str = Depends(require_permission("backup.manage"))):
    """Apply an approved create-only plan atomically; never overwrites or deletes records."""
    with connect(settings.db_path) as db, transaction(db):
        row = db.execute(
            "SELECT id,status,baseline_state_sha256,plan_json,approved_plan_sha256 FROM restore_plans WHERE id=? AND project_id=? AND tenant_id=?",
            (plan_id, project_id, tenant_id),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Restore plan not found")
        existing_application = db.execute(
            "SELECT created_task_ids_json,backup_snapshot_id,baseline_state_sha256,applied_at FROM restore_plan_applications WHERE plan_id=? AND tenant_id=?",
            (plan_id, tenant_id),
        ).fetchone()
        if existing_application:
            return {"id": plan_id, "status": "already_applied", "created_task_ids": json.loads(existing_application["created_task_ids_json"]),
                    "backup_snapshot_id": existing_application["backup_snapshot_id"], "applied_at": existing_application["applied_at"],
                    "restore_executed": True, "idempotent_replay": True}
        if row["status"] != "approved":
            raise HTTPException(409, "Only an approved restore plan can be applied")

        approval_event = db.execute(
            "SELECT details_json FROM audit_events WHERE tenant_id=? AND entity_type='restore_plan' AND entity_id=? AND event_type='project.restore_plan.approved' ORDER BY id DESC LIMIT 1",
            (tenant_id, plan_id),
        ).fetchone()
        if not approval_event:
            raise HTTPException(409, "Approved plan has no verifiable approval audit event")
        approval_details = json.loads(approval_event["details_json"])
        backup_id = approval_details.get("backup_snapshot_id")
        backup_hash = approval_details.get("backup_sha256")
        if not backup_id or not backup_hash:
            raise HTTPException(409, "Approved plan is missing its pre-restore checkpoint")
        checkpoint = db.execute(
            "SELECT state_json,state_sha256 FROM project_context_snapshots WHERE id=? AND project_id=? AND tenant_id=?",
            (backup_id, project_id, tenant_id),
        ).fetchone()
        if not checkpoint or checkpoint["state_sha256"] != backup_hash or backup_hash != row["baseline_state_sha256"]:
            raise HTTPException(409, "Pre-restore checkpoint is missing or its digest does not match the approved baseline")
        checkpoint_state = json.loads(checkpoint["state_json"])
        checkpoint_digest = hashlib.sha256(json.dumps(checkpoint_state, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        if checkpoint_digest != backup_hash:
            raise HTTPException(409, "Pre-restore checkpoint integrity verification failed")

        live = _project_context_state(db, project_id, tenant_id)
        live_json = json.dumps(live, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        live_hash = hashlib.sha256(live_json.encode("utf-8")).hexdigest()
        if live_hash != row["baseline_state_sha256"]:
            db.execute("UPDATE restore_plans SET status='stale' WHERE id=? AND tenant_id=? AND status='approved'", (plan_id, tenant_id))
            db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",
                       (tenant_id, _actor_id(request), "project.restore_plan.stale_before_apply", "restore_plan", plan_id,
                        json.dumps({"reason": "live_state_changed_after_approval", "expected": row["baseline_state_sha256"], "actual": live_hash})))
            return {"id": plan_id, "status": "stale", "restore_executed": False,
                    "notice": "تغير خط الأساس بعد الموافقة؛ أُبطلت الخطة ولم تُنشأ أي مهمة."}

        current_plan_digest = hashlib.sha256(row["plan_json"].encode("utf-8")).hexdigest()
        if not row["approved_plan_sha256"] or current_plan_digest != row["approved_plan_sha256"]:
            raise HTTPException(409, "Approved restore plan content changed after review; execution is blocked")
        plan = json.loads(row["plan_json"])
        policy = plan.get("policy", {})
        if policy.get("mode") != "create_only" or policy.get("overwrite_existing") is not False or policy.get("delete_records") is not False or policy.get("merge_dependencies") is not False:
            raise HTTPException(422, "Restore plan policy is not the supported create-only policy")
        candidates = plan.get("candidate_creates")
        if not isinstance(candidates, list) or len(candidates) > 10000:
            raise HTTPException(422, "Restore plan candidate list is invalid or too large")
        valid_statuses = {"pending", "in_progress", "blocked", "completed", "cancelled"}
        seen = set()
        created_ids = []
        for item in candidates:
            if not isinstance(item, dict) or item.get("operation") != "create_only":
                raise HTTPException(422, "Restore plan contains an unsupported operation")
            task_id = item.get("source_task_id")
            title = item.get("title")
            details = item.get("details", "")
            status = item.get("status")
            priority = item.get("priority", 3)
            phase_id = item.get("phase_id")
            if not isinstance(task_id, str) or not task_id.strip() or task_id in seen:
                raise HTTPException(422, "Restore plan contains an invalid or duplicate task ID")
            seen.add(task_id)
            if not isinstance(title, str) or not title.strip() or len(title) > 240:
                raise HTTPException(422, "Restore plan contains an invalid task title")
            if not isinstance(details, str) or len(details) > 8000 or not isinstance(status, str) or status not in valid_statuses:
                raise HTTPException(422, "Restore plan contains invalid task details or status")
            if not isinstance(priority, int) or isinstance(priority, bool) or not 1 <= priority <= 5:
                raise HTTPException(422, "Restore plan contains an invalid priority")
            if phase_id is not None and (not isinstance(phase_id, str) or not db.execute(
                "SELECT 1 FROM project_phases WHERE id=? AND project_id=? AND tenant_id=?", (phase_id, project_id, tenant_id)
            ).fetchone()):
                raise HTTPException(422, "Restore plan references a phase outside the target project")
            if db.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone():
                raise HTTPException(409, "A candidate task ID already exists; no records were changed")
            db.execute(
                "INSERT INTO tasks(id,tenant_id,project_id,title,details,status,priority,phase_id) VALUES(?,?,?,?,?,?,?,?)",
                (task_id, tenant_id, project_id, title.strip(), details, status, priority, phase_id),
            )
            created_ids.append(task_id)

        # The unique application ledger and audit event commit in the same transaction as all task inserts.
        db.execute(
            "INSERT INTO restore_plan_applications(plan_id,tenant_id,project_id,backup_snapshot_id,baseline_state_sha256,created_task_ids_json) VALUES(?,?,?,?,?,?)",
            (plan_id, tenant_id, project_id, backup_id, row["baseline_state_sha256"], json.dumps(created_ids)),
        )
        db.execute("UPDATE restore_plans SET status='closed' WHERE id=? AND tenant_id=? AND status='approved'", (plan_id, tenant_id))
        db.execute("INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",
                   (tenant_id, _actor_id(request), "project.restore_plan.applied", "restore_plan", plan_id,
                    json.dumps({"created_task_ids": created_ids, "count": len(created_ids), "backup_snapshot_id": backup_id,
                                "baseline_state_sha256": row["baseline_state_sha256"], "mode": "create_only"})))
    return {"id": plan_id, "status": "applied", "created_task_ids": created_ids,
            "created_count": len(created_ids), "backup_snapshot_id": backup_id,
            "restore_executed": True, "overwrite": False, "delete": False, "merge": False,
            "idempotent_replay": False,
            "notice": "تم إنشاء المهام الناقصة فقط ضمن معاملة ذرية. لم يتم استبدال أو حذف أو دمج أي سجل."}
