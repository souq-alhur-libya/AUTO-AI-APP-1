"""Tenant-scoped identity, sessions, and persistent login throttling primitives."""
import hashlib
import hmac
import secrets
import uuid
import base64
import struct
import time
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from datetime import datetime, timedelta, timezone

PBKDF2_ITERATIONS = 310_000


def normalize_email(email: str) -> str:
    return email.strip().casefold()


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    if len(password) < 12:
        raise ValueError("Password must contain at least 12 characters")
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, iterations, salt_hex, digest_hex = encoded.split("$")
        if scheme != "pbkdf2_sha256" or int(iterations) != PBKDF2_ITERATIONS:
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations))
        return hmac.compare_digest(actual.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


def new_session_token() -> tuple[str, str, str]:
    token = secrets.token_urlsafe(48)
    return token, hashlib.sha256(token.encode()).hexdigest(), str(uuid.uuid4())


def session_expiry(days: int = 7) -> str:
    if not 1 <= days <= 30:
        raise ValueError("Session lifetime must be between 1 and 30 days")
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def provision_member(conn, *, tenant_id: str, email: str, display_name: str, password: str, role: str) -> str:
    """Create a tenant-scoped identity and membership; caller owns transaction."""
    if role not in {"owner", "project_manager", "reviewer", "operator", "auditor"}:
        raise ValueError("Unknown role")
    email_key = normalize_email(email)
    if not email_key or "@" not in email_key or len(email_key) > 254:
        raise ValueError("A valid email address is required")
    user_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO app_users(id,email_normalized,display_name,password_hash) VALUES(?,?,?,?)",
        (user_id, email_key, display_name.strip(), hash_password(password)),
    )
    conn.execute(
        "INSERT INTO tenant_memberships(id,tenant_id,user_id,role) VALUES(?,?,?,?)",
        (str(uuid.uuid4()), tenant_id, user_id, role),
    )
    return user_id


def issue_session(conn, *, user_id: str, tenant_id: str, days: int = 7) -> str:
    membership = conn.execute(
        "SELECT 1 FROM tenant_memberships m JOIN app_users u ON u.id=m.user_id "
        "WHERE m.user_id=? AND m.tenant_id=? AND m.status='active' AND u.status='active'",
        (user_id, tenant_id),
    ).fetchone()
    if not membership:
        raise PermissionError("Active tenant membership required")
    token, token_hash, session_id = new_session_token()
    conn.execute(
        "INSERT INTO user_sessions(id,user_id,tenant_id,token_sha256,expires_at) VALUES(?,?,?,?,?)",
        (session_id, user_id, tenant_id, token_hash, session_expiry(days)),
    )
    return token



def authenticate_member(conn, *, email: str, password: str, tenant_id: str, totp_code: str | None = None, recovery_code: str | None = None, encryption_key: str = "", days: int = 7) -> tuple[str, dict] | None:
    """Authenticate an active tenant member and issue a tenant-bound session."""
    email_key = normalize_email(email)
    row = conn.execute(
        "SELECT u.id,u.password_hash,u.display_name,u.mfa_enabled,u.mfa_secret_enc,u.mfa_last_counter,m.role FROM app_users u "
        "JOIN tenant_memberships m ON m.user_id=u.id "
        "WHERE u.email_normalized=? AND m.tenant_id=? AND u.status='active' AND m.status='active'",
        (email_key, tenant_id),
    ).fetchone()
    if not row or not verify_password(password, row["password_hash"]):
        return None
    if row["mfa_enabled"]:
        matched_counter = None
        if totp_code and encryption_key:
            matched_counter = match_totp_counter(decrypt_mfa_secret(row["mfa_secret_enc"], encryption_key), totp_code)
        if matched_counter is not None and matched_counter > row["mfa_last_counter"]:
            conn.execute("UPDATE app_users SET mfa_last_counter=? WHERE id=?", (matched_counter, row["id"]))
        elif recovery_code and consume_mfa_recovery_code(conn, user_id=row["id"], code=recovery_code):
            pass
        else:
            return None
    token = issue_session(conn, user_id=row["id"], tenant_id=tenant_id, days=days)
    return token, {"user_id": row["id"], "display_name": row["display_name"], "role": row["role"], "tenant_id": tenant_id}


def validate_session(conn, token: str) -> dict | None:
    if not token or len(token) > 256:
        return None
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    row = conn.execute(
        "SELECT s.id AS session_id,s.user_id,s.tenant_id,m.role,s.created_at,s.expires_at FROM user_sessions s "
        "JOIN tenant_memberships m ON m.user_id=s.user_id AND m.tenant_id=s.tenant_id "
        "JOIN app_users u ON u.id=s.user_id "
        "WHERE s.token_sha256=? AND s.revoked_at IS NULL AND s.expires_at>? "
        "AND m.status='active' AND u.status='active'",
        (token_hash, datetime.now(timezone.utc).isoformat()),
    ).fetchone()
    return dict(row) if row else None


def list_user_sessions(conn, *, user_id: str, tenant_id: str, now: str | None = None) -> list[dict]:
    """Return safe metadata for sessions belonging to one tenant-scoped user."""
    now = now or datetime.now(timezone.utc).isoformat()
    rows = conn.execute(
        "SELECT id AS session_id,created_at,expires_at,revoked_at, "
        "CASE WHEN revoked_at IS NOT NULL THEN 'revoked' WHEN expires_at<=? THEN 'expired' ELSE 'active' END AS status "
        "FROM user_sessions WHERE user_id=? AND tenant_id=? ORDER BY created_at DESC",
        (now, user_id, tenant_id),
    ).fetchall()
    return [dict(row) for row in rows]


def revoke_session_by_id(conn, *, session_id: str, user_id: str, tenant_id: str) -> bool:
    cur = conn.execute(
        "UPDATE user_sessions SET revoked_at=? WHERE id=? AND user_id=? AND tenant_id=? "
        "AND revoked_at IS NULL AND expires_at>?",
        (datetime.now(timezone.utc).isoformat(), session_id, user_id, tenant_id,
         datetime.now(timezone.utc).isoformat()),
    )
    return cur.rowcount == 1


def revoke_all_user_sessions(conn, *, user_id: str, tenant_id: str) -> int:
    cur = conn.execute(
        "UPDATE user_sessions SET revoked_at=? WHERE user_id=? AND tenant_id=? AND revoked_at IS NULL",
        (datetime.now(timezone.utc).isoformat(), user_id, tenant_id),
    )
    return cur.rowcount



def change_member_password(conn, *, user_id: str, tenant_id: str, current_password: str, new_password: str) -> int:
    """Change password after re-authentication and revoke every tenant session."""
    row = conn.execute(
        "SELECT u.password_hash FROM app_users u JOIN tenant_memberships m ON m.user_id=u.id "
        "WHERE u.id=? AND m.tenant_id=? AND u.status='active' AND m.status='active'",
        (user_id, tenant_id),
    ).fetchone()
    if not row or not verify_password(current_password, row["password_hash"]):
        raise PermissionError("Current password is incorrect")
    encoded = hash_password(new_password)
    conn.execute("UPDATE app_users SET password_hash=? WHERE id=?", (encoded, user_id))
    # Password belongs to the global identity, not a single tenant membership.
    cur = conn.execute(
        "UPDATE user_sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",
        (datetime.now(timezone.utc).isoformat(), user_id),
    )
    return cur.rowcount

def revoke_session(conn, token: str) -> bool:
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    cur = conn.execute(
        "UPDATE user_sessions SET revoked_at=? WHERE token_sha256=? AND revoked_at IS NULL",
        (datetime.now(timezone.utc).isoformat(), token_hash),
    )
    return cur.rowcount == 1


LOGIN_FAILURE_LIMIT = 5
LOGIN_WINDOW_MINUTES = 15
LOGIN_LOCKOUT_MINUTES = 15


def _email_fingerprint(email: str) -> str:
    return hashlib.sha256(normalize_email(email).encode("utf-8")).hexdigest()


def login_lock_status(conn, *, tenant_id: str, email: str, now: datetime | None = None) -> tuple[bool, int]:
    """Return (locked, retry_after_seconds) using persistent per-tenant email buckets."""
    now = now or datetime.now(timezone.utc)
    key = _email_fingerprint(email)
    row = conn.execute(
        "SELECT failure_count,window_started_at,locked_until FROM auth_login_attempts WHERE tenant_id=? AND email_sha256=?",
        (tenant_id, key),
    ).fetchone()
    if not row:
        return False, 0
    if row["locked_until"]:
        locked_until = datetime.fromisoformat(row["locked_until"])
        if locked_until > now:
            return True, max(1, int((locked_until - now).total_seconds()))
    window_started = datetime.fromisoformat(row["window_started_at"])
    if now - window_started >= timedelta(minutes=LOGIN_WINDOW_MINUTES):
        conn.execute("DELETE FROM auth_login_attempts WHERE tenant_id=? AND email_sha256=?", (tenant_id, key))
    return False, 0


def record_login_failure(conn, *, tenant_id: str, email: str, now: datetime | None = None) -> int:
    """Record a failed attempt; return the new failure count and set a bounded lockout."""
    now = now or datetime.now(timezone.utc)
    key = _email_fingerprint(email)
    row = conn.execute(
        "SELECT failure_count,window_started_at FROM auth_login_attempts WHERE tenant_id=? AND email_sha256=?",
        (tenant_id, key),
    ).fetchone()
    if not row or now - datetime.fromisoformat(row["window_started_at"]) >= timedelta(minutes=LOGIN_WINDOW_MINUTES):
        count = 1
        window_started = now.isoformat()
    else:
        count = int(row["failure_count"]) + 1
        window_started = row["window_started_at"]
    locked_until = (now + timedelta(minutes=LOGIN_LOCKOUT_MINUTES)).isoformat() if count >= LOGIN_FAILURE_LIMIT else None
    conn.execute(
        "INSERT INTO auth_login_attempts(tenant_id,email_sha256,failure_count,window_started_at,locked_until,updated_at) "
        "VALUES(?,?,?,?,?,?) ON CONFLICT(tenant_id,email_sha256) DO UPDATE SET "
        "failure_count=excluded.failure_count,window_started_at=excluded.window_started_at,"
        "locked_until=excluded.locked_until,updated_at=excluded.updated_at",
        (tenant_id, key, count, window_started, locked_until, now.isoformat()),
    )
    return count


def clear_login_failures(conn, *, tenant_id: str, email: str) -> None:
    conn.execute("DELETE FROM auth_login_attempts WHERE tenant_id=? AND email_sha256=?",
                 (tenant_id, _email_fingerprint(email)))


def _mfa_key(key: str) -> bytes:
    if len(key) < 32:
        raise ValueError("AUTO_AI_MFA_ENCRYPTION_KEY must contain at least 32 characters")
    return hashlib.sha256(key.encode("utf-8")).digest()

def encrypt_mfa_secret(secret: str, key: str) -> str:
    nonce = secrets.token_bytes(12)
    encrypted = AESGCM(_mfa_key(key)).encrypt(nonce, secret.encode("ascii"), b"AUTO-AI-MFA-v1")
    return base64.urlsafe_b64encode(nonce + encrypted).decode("ascii")

def decrypt_mfa_secret(encoded: str, key: str) -> str:
    raw = base64.urlsafe_b64decode(encoded.encode("ascii"))
    return AESGCM(_mfa_key(key)).decrypt(raw[:12], raw[12:], b"AUTO-AI-MFA-v1").decode("ascii")

def generate_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")

def totp_code(secret: str, timestamp: int | None = None) -> str:
    counter = int((timestamp if timestamp is not None else time.time()) // 30)
    padded = secret + "=" * ((8 - len(secret) % 8) % 8)
    key = base64.b32decode(padded, casefold=True)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0f
    number = (struct.unpack(">I", digest[offset:offset+4])[0] & 0x7fffffff) % 1_000_000
    return f"{number:06d}"

def match_totp_counter(secret: str, code: str, timestamp: int | None = None) -> int | None:
    if not isinstance(code, str) or not code.isdigit() or len(code) != 6:
        return None
    now = int(time.time() if timestamp is None else timestamp)
    current = now // 30
    for drift in (-1, 0, 1):
        counter = current + drift
        if counter >= 0 and hmac.compare_digest(totp_code(secret, counter * 30), code):
            return counter
    return None

def verify_totp(secret: str, code: str, timestamp: int | None = None) -> bool:
    return match_totp_counter(secret, code, timestamp) is not None

def begin_totp_enrollment(conn, *, user_id: str, tenant_id: str, current_password: str, encryption_key: str) -> str:
    if not encryption_key:
        raise RuntimeError("MFA encryption key is not configured")
    row = conn.execute("SELECT u.password_hash,u.mfa_enabled FROM app_users u JOIN tenant_memberships m ON m.user_id=u.id WHERE u.id=? AND m.tenant_id=? AND m.status='active'", (user_id, tenant_id)).fetchone()
    if not row or not verify_password(current_password, row["password_hash"]):
        raise PermissionError("Current password is incorrect")
    if row["mfa_enabled"]:
        raise ValueError("MFA is already enabled")
    secret = generate_totp_secret()
    conn.execute("UPDATE app_users SET mfa_pending_secret_enc=? WHERE id=?", (encrypt_mfa_secret(secret, encryption_key), user_id))
    return secret

def confirm_totp_enrollment(conn, *, user_id: str, tenant_id: str, code: str, encryption_key: str) -> bool:
    row = conn.execute("SELECT u.mfa_pending_secret_enc,u.mfa_last_counter FROM app_users u JOIN tenant_memberships m ON m.user_id=u.id WHERE u.id=? AND m.tenant_id=? AND m.status='active'", (user_id, tenant_id)).fetchone()
    if not row or not row["mfa_pending_secret_enc"]:
        return False
    secret = decrypt_mfa_secret(row["mfa_pending_secret_enc"], encryption_key)
    matched_counter = match_totp_counter(secret, code)
    if matched_counter is None or matched_counter <= row["mfa_last_counter"]:
        return False
    conn.execute("UPDATE app_users SET mfa_secret_enc=mfa_pending_secret_enc,mfa_pending_secret_enc=NULL,mfa_enabled=1,mfa_last_counter=? WHERE id=?", (matched_counter, user_id))
    return True

def disable_totp(conn, *, user_id: str, tenant_id: str, current_password: str, code: str, encryption_key: str) -> bool:
    row = conn.execute("SELECT u.password_hash,u.mfa_secret_enc,u.mfa_enabled,u.mfa_last_counter FROM app_users u JOIN tenant_memberships m ON m.user_id=u.id WHERE u.id=? AND m.tenant_id=? AND m.status='active'", (user_id, tenant_id)).fetchone()
    if not row or not verify_password(current_password, row["password_hash"]):
        raise PermissionError("Current password is incorrect")
    matched_counter = match_totp_counter(decrypt_mfa_secret(row["mfa_secret_enc"], encryption_key), code) if row["mfa_enabled"] else None
    if matched_counter is None or matched_counter <= row["mfa_last_counter"]:
        return False
    conn.execute("UPDATE app_users SET mfa_secret_enc=NULL,mfa_pending_secret_enc=NULL,mfa_enabled=0,mfa_last_counter=-1 WHERE id=?", (user_id,))
    conn.execute("UPDATE user_sessions SET revoked_at=? WHERE user_id=? AND tenant_id=? AND revoked_at IS NULL", (datetime.now(timezone.utc).isoformat(), user_id, tenant_id))
    return True


def _normalize_recovery_code(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


def _recovery_code_hash(code: str) -> str:
    normalized = _normalize_recovery_code(code)
    if len(normalized) != 20:
        return ""
    return hashlib.sha256(normalized.encode("ascii")).hexdigest()


def consume_mfa_recovery_code(conn, *, user_id: str, code: str) -> bool:
    """Atomically consume one high-entropy, single-use MFA recovery code."""
    digest = _recovery_code_hash(code)
    if not digest:
        return False
    now = datetime.now(timezone.utc).isoformat()
    cur = conn.execute(
        "UPDATE mfa_recovery_codes SET used_at=? WHERE user_id=? AND code_sha256=? AND used_at IS NULL",
        (now, user_id, digest),
    )
    return cur.rowcount == 1


def regenerate_mfa_recovery_codes(conn, *, user_id: str, tenant_id: str,
                                  current_password: str, totp_code: str,
                                  encryption_key: str, count: int = 10) -> list[str]:
    """Replace all previous recovery codes after password + fresh TOTP proof."""
    row = conn.execute(
        "SELECT u.password_hash,u.mfa_secret_enc,u.mfa_enabled,u.mfa_last_counter "
        "FROM app_users u JOIN tenant_memberships m ON m.user_id=u.id "
        "WHERE u.id=? AND m.tenant_id=? AND m.status='active' AND u.status='active'",
        (user_id, tenant_id),
    ).fetchone()
    if not row or not verify_password(current_password, row["password_hash"]):
        raise PermissionError("Current password is incorrect")
    if not row["mfa_enabled"] or not encryption_key:
        raise ValueError("MFA must be enabled")
    counter = match_totp_counter(decrypt_mfa_secret(row["mfa_secret_enc"], encryption_key), totp_code)
    if counter is None or counter <= row["mfa_last_counter"]:
        raise PermissionError("A fresh authenticator code is required")
    conn.execute("UPDATE app_users SET mfa_last_counter=? WHERE id=?", (counter, user_id))
    conn.execute("DELETE FROM mfa_recovery_codes WHERE user_id=?", (user_id,))
    codes = []
    for _ in range(count):
        raw = secrets.token_hex(10).upper()
        code = "-".join(raw[i:i+4] for i in range(0, 20, 4))
        codes.append(code)
        conn.execute(
            "INSERT INTO mfa_recovery_codes(id,user_id,code_sha256) VALUES(?,?,?)",
            (str(uuid.uuid4()), user_id, _recovery_code_hash(code)),
        )
    return codes


def mfa_recovery_code_status(conn, *, user_id: str) -> dict:
    row = conn.execute(
        "SELECT COUNT(*) AS remaining FROM mfa_recovery_codes WHERE user_id=? AND used_at IS NULL",
        (user_id,),
    ).fetchone()
    return {"remaining": int(row["remaining"])}


def issue_account_action_token(conn, *, user_id: str, tenant_id: str, purpose: str,
                               lifetime_minutes: int = 30) -> str | None:
    """Issue a high-entropy, single-use action token; only its digest is persisted."""
    if purpose not in {"verify_email", "password_reset"}:
        raise ValueError("Unsupported account action")
    now = datetime.now(timezone.utc)
    recent = conn.execute(
        "SELECT 1 FROM auth_action_tokens WHERE user_id=? AND tenant_id=? AND purpose=? "
        "AND created_at>? LIMIT 1",
        (user_id, tenant_id, purpose, (now - timedelta(seconds=60)).strftime("%Y-%m-%d %H:%M:%S")),
    ).fetchone()
    if recent:
        return None
    conn.execute(
        "UPDATE auth_action_tokens SET consumed_at=? WHERE user_id=? AND tenant_id=? AND purpose=? AND consumed_at IS NULL",
        (now.isoformat(), user_id, tenant_id, purpose),
    )
    token = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO auth_action_tokens(id,user_id,tenant_id,purpose,token_sha256,expires_at) VALUES(?,?,?,?,?,?)",
        (str(uuid.uuid4()), user_id, tenant_id, purpose,
         hashlib.sha256(token.encode()).hexdigest(),
         (now + timedelta(minutes=lifetime_minutes)).isoformat()),
    )
    return token


def consume_account_action_token(conn, *, token: str, purpose: str) -> tuple[str, str] | None:
    """Atomically consume a token. Returns user and tenant IDs once, before expiry."""
    if not token or len(token) > 256 or purpose not in {"verify_email", "password_reset"}:
        return None
    digest = hashlib.sha256(token.encode()).hexdigest()
    now = datetime.now(timezone.utc).isoformat()
    row = conn.execute(
        "SELECT id,user_id,tenant_id FROM auth_action_tokens WHERE token_sha256=? AND purpose=? "
        "AND consumed_at IS NULL AND expires_at>?",
        (digest, purpose, now),
    ).fetchone()
    if not row:
        return None
    cur = conn.execute("UPDATE auth_action_tokens SET consumed_at=? WHERE id=? AND consumed_at IS NULL",
                       (now, row["id"]))
    if cur.rowcount != 1:
        return None
    return row["user_id"], row["tenant_id"]


def invalidate_account_action_token(conn, *, token: str) -> None:
    if token:
        conn.execute("UPDATE auth_action_tokens SET consumed_at=? WHERE token_sha256=? AND consumed_at IS NULL",
                     (datetime.now(timezone.utc).isoformat(), hashlib.sha256(token.encode()).hexdigest()))
