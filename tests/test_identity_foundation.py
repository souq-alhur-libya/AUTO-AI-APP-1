import pytest
from app.database.migrate import migrate
from app.database.db import connect, transaction
from app.identity import hash_password, verify_password, provision_member, issue_session, validate_session, revoke_session


def test_password_hash_is_salted_and_verified():
    a = hash_password("correct horse battery staple")
    b = hash_password("correct horse battery staple")
    assert a != b
    assert verify_password("correct horse battery staple", a)
    assert not verify_password("wrong password", a)


def test_password_policy_rejects_short_password():
    with pytest.raises(ValueError):
        hash_password("short")


def test_membership_session_issue_validate_and_revoke(tmp_path):
    path = tmp_path / "identity.sqlite3"
    migrate(path, "tenant-a")
    db = connect(path)
    try:
        with transaction(db):
            user_id = provision_member(db, tenant_id="tenant-a", email="Owner@Example.com", display_name="Owner", password="long-secure-password", role="reviewer")
            token = issue_session(db, user_id=user_id, tenant_id="tenant-a")
        session = validate_session(db, token)
        assert session["tenant_id"] == "tenant-a"
        assert session["role"] == "reviewer"
        with transaction(db):
            assert revoke_session(db, token)
        assert validate_session(db, token) is None
    finally:
        db.close()


def test_session_cannot_be_issued_without_active_membership(tmp_path):
    path = tmp_path / "identity.sqlite3"
    migrate(path, "tenant-a")
    db = connect(path)
    try:
        with pytest.raises(PermissionError):
            issue_session(db, user_id="missing", tenant_id="tenant-a")
    finally:
        db.close()


def test_membership_is_tenant_scoped(tmp_path):
    path = tmp_path / "identity.sqlite3"
    migrate(path, "tenant-a")
    db = connect(path)
    try:
        with transaction(db):
            user_id = provision_member(db, tenant_id="tenant-a", email="person@example.com", display_name="Person", password="long-secure-password", role="auditor")
        with pytest.raises(PermissionError):
            issue_session(db, user_id=user_id, tenant_id="tenant-b")
    finally:
        db.close()


def test_api_login_session_protects_routes_and_logout_revokes(client, headers):
    from app.database.db import connect, transaction
    from app.identity import provision_member
    from app.main import settings
    with connect(settings.db_path) as db:
        with transaction(db):
            provision_member(
                db, tenant_id=settings.tenant_id, email="member@example.com",
                display_name="Member", password="long-secure-password", role="auditor",
            )
    login = client.post("/api/v1/auth/login", json={"email":"MEMBER@example.com", "password":"long-secure-password"})
    assert login.status_code == 200
    token = login.json()["access_token"]
    bearer = {"Authorization": f"Bearer {token}"}
    me = client.get("/api/v1/auth/me", headers=bearer)
    assert me.status_code == 200
    assert me.json()["role"] == "auditor"
    assert client.get("/api/v1/workspaces", headers=bearer).status_code == 200
    assert client.post("/api/v1/auth/logout", headers=bearer).status_code == 200
    assert client.get("/api/v1/workspaces", headers=bearer).status_code == 401


def test_login_rejects_wrong_password_and_inactive_membership(client):
    from app.database.db import connect, transaction
    from app.identity import provision_member
    from app.main import settings
    with connect(settings.db_path) as db:
        with transaction(db):
            user_id = provision_member(db, tenant_id=settings.tenant_id, email="disabled@example.com",
                display_name="Disabled", password="long-secure-password", role="auditor")
            db.execute("UPDATE tenant_memberships SET status='suspended' WHERE user_id=?", (user_id,))
    wrong = client.post("/api/v1/auth/login", json={"email":"disabled@example.com", "password":"bad-password"})
    assert wrong.status_code == 401
    suspended = client.post("/api/v1/auth/login", json={"email":"disabled@example.com", "password":"long-secure-password"})
    assert suspended.status_code == 401


def test_login_lockout_expires_after_configured_window(tmp_path):
    from datetime import datetime, timedelta, timezone
    from app.identity import login_lock_status, record_login_failure
    path = tmp_path / 'login-throttle.sqlite3'
    migrate(path, 'tenant-a')
    db = connect(path)
    try:
        now = datetime.now(timezone.utc)
        with transaction(db):
            for _ in range(5):
                record_login_failure(db, tenant_id='tenant-a', email='person@example.test', now=now)
            locked, retry = login_lock_status(db, tenant_id='tenant-a', email='person@example.test', now=now)
            assert locked and retry > 0
            unlocked, retry_after = login_lock_status(
                db, tenant_id='tenant-a', email='person@example.test', now=now + timedelta(minutes=16))
            assert not unlocked and retry_after == 0
        with transaction(db):
            assert record_login_failure(db, tenant_id='tenant-a', email='person@example.test',
                                        now=now + timedelta(minutes=16)) == 1
    finally:
        db.close()


def test_session_management_lists_and_revokes_only_callers_sessions(client):
    from app.database.db import connect, transaction
    from app.identity import provision_member, issue_session, validate_session
    from app.main import settings
    with connect(settings.db_path) as db, transaction(db):
        uid = provision_member(db, tenant_id=settings.tenant_id, email='sessions@example.com',
                               display_name='Sessions', password='long-secure-password', role='auditor')
        first = issue_session(db, user_id=uid, tenant_id=settings.tenant_id)
        second = issue_session(db, user_id=uid, tenant_id=settings.tenant_id)
        other_user = provision_member(db, tenant_id=settings.tenant_id, email='other@example.com',
                                      display_name='Other', password='long-secure-password', role='auditor')
        other = issue_session(db, user_id=other_user, tenant_id=settings.tenant_id)
    login = client.post('/api/v1/auth/login', json={'email':'sessions@example.com','password':'long-secure-password'})
    token = login.json()['access_token']
    headers = {'Authorization': f'Bearer {token}'}
    listed = client.get('/api/v1/auth/sessions', headers=headers)
    assert listed.status_code == 200
    ids = {x['session_id'] for x in listed.json()['sessions'] if x['status'] == 'active'}
    assert len(ids) == 3
    assert all('token' not in x and 'token_sha256' not in x for x in listed.json()['sessions'])
    # Revoke one of the two explicitly issued sessions; other users' sessions are not exposed.
    with connect(settings.db_path) as db:
        first_id = db.execute('SELECT id FROM user_sessions WHERE token_sha256=?',
                              (__import__('hashlib').sha256(first.encode()).hexdigest(),)).fetchone()['id']
    revoked = client.delete(f'/api/v1/auth/sessions/{first_id}', headers=headers)
    assert revoked.status_code == 200
    assert validate_session(connect(settings.db_path), first) is None
    # Revoke all remaining sessions for this user, including the caller's current session.
    all_revoked = client.delete('/api/v1/auth/sessions', headers=headers)
    assert all_revoked.status_code == 200
    assert all_revoked.json()['revoked_count'] >= 2
    assert client.get('/api/v1/auth/me', headers=headers).status_code == 401
    with connect(settings.db_path) as db:
        assert validate_session(db, second) is None
        assert validate_session(db, other) is not None


def test_password_change_requires_current_password_and_revokes_sessions(tmp_path):
    from app.identity import change_member_password
    path = tmp_path / "password-change.sqlite3"
    migrate(path, "tenant-a")
    db = connect(path)
    try:
        with transaction(db):
            user_id = provision_member(db, tenant_id="tenant-a", email="change@example.com",
                display_name="Change", password="old-secure-password", role="auditor")
            token = issue_session(db, user_id=user_id, tenant_id="tenant-a")
        with transaction(db):
            with pytest.raises(PermissionError):
                change_member_password(db, user_id=user_id, tenant_id="tenant-a",
                    current_password="incorrect-password", new_password="new-secure-password")
        assert validate_session(db, token) is not None
        with transaction(db):
            revoked = change_member_password(db, user_id=user_id, tenant_id="tenant-a",
                current_password="old-secure-password", new_password="new-secure-password")
        assert revoked == 1
        assert validate_session(db, token) is None
        with transaction(db):
            assert verify_password("new-secure-password",
                db.execute("SELECT password_hash FROM app_users WHERE id=?", (user_id,)).fetchone()[0])
    finally:
        db.close()


def test_api_password_change_revokes_existing_bearer(client):
    from app.database.db import connect, transaction
    from app.identity import provision_member
    from app.main import settings
    with connect(settings.db_path) as db, transaction(db):
        provision_member(db, tenant_id=settings.tenant_id, email="pw-api@example.com",
            display_name="Password API", password="old-secure-password", role="auditor")
    login = client.post("/api/v1/auth/login", json={"email":"pw-api@example.com", "password":"old-secure-password"})
    assert login.status_code == 200
    token = login.json()["access_token"]
    response = client.post("/api/v1/auth/password/change", headers={"Authorization":f"Bearer {token}"},
        json={"current_password":"old-secure-password", "new_password":"new-secure-password"})
    assert response.status_code == 200
    assert response.json()["reauthentication_required"] is True
    assert client.get("/api/v1/auth/me", headers={"Authorization":f"Bearer {token}"}).status_code == 401
    relogin = client.post("/api/v1/auth/login", json={"email":"pw-api@example.com", "password":"new-secure-password"})
    assert relogin.status_code == 200


def test_totp_rfc_vector_and_encrypted_secret_roundtrip():
    from app.identity import totp_code, verify_totp, encrypt_mfa_secret, decrypt_mfa_secret
    # RFC 6238 SHA-1 test secret, represented as Base32.
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert totp_code(secret, 59) == "287082"
    assert verify_totp(secret, "287082", 59)
    assert not verify_totp(secret, "000000", 59)
    encrypted = encrypt_mfa_secret(secret, "a-test-encryption-key-with-more-than-32-chars")
    assert encrypted != secret
    assert decrypt_mfa_secret(encrypted, "a-test-encryption-key-with-more-than-32-chars") == secret

def test_totp_enrollment_requires_confirmation_and_password(tmp_path):
    from app.identity import begin_totp_enrollment, confirm_totp_enrollment, totp_code
    path = tmp_path / "mfa.sqlite3"
    migrate(path, "tenant-a")
    db = connect(path)
    key = "a-test-encryption-key-with-more-than-32-chars"
    try:
        with transaction(db):
            uid = provision_member(db, tenant_id="tenant-a", email="mfa@example.com", display_name="MFA", password="long-secure-password", role="reviewer")
        with pytest.raises(PermissionError):
            with transaction(db):
                begin_totp_enrollment(db, user_id=uid, tenant_id="tenant-a", current_password="wrong-password", encryption_key=key)
        with transaction(db):
            secret = begin_totp_enrollment(db, user_id=uid, tenant_id="tenant-a", current_password="long-secure-password", encryption_key=key)
        with transaction(db):
            assert confirm_totp_enrollment(db, user_id=uid, tenant_id="tenant-a", code="000000", encryption_key=key) is False
            assert confirm_totp_enrollment(db, user_id=uid, tenant_id="tenant-a", code=totp_code(secret), encryption_key=key) is True
        with transaction(db):
            assert db.execute("SELECT mfa_enabled,mfa_secret_enc,mfa_pending_secret_enc FROM app_users WHERE id=?", (uid,)).fetchone()["mfa_enabled"] == 1
    finally:
        db.close()

def test_api_totp_enrollment_and_login_requires_code(client):
    from app.database.db import connect, transaction
    from app.identity import provision_member, totp_code
    from app.main import settings
    with connect(settings.db_path) as db, transaction(db):
        uid = provision_member(db, tenant_id=settings.tenant_id, email="totp@example.com", display_name="TOTP", password="long-secure-password", role="reviewer")
    login = client.post("/api/v1/auth/login", json={"email":"totp@example.com", "password":"long-secure-password"})
    assert login.status_code == 200
    bearer = {"Authorization": f"Bearer {login.json()['access_token']}"}
    begin = client.post("/api/v1/auth/mfa/totp/begin", headers=bearer, json={"current_password":"long-secure-password"})
    assert begin.status_code == 200
    secret = begin.json()["secret"]
    import time
    confirm = client.post("/api/v1/auth/mfa/totp/confirm", headers=bearer, json={"code":totp_code(secret, int(time.time()) - 30)})
    assert confirm.status_code == 200
    assert client.post("/api/v1/auth/login", json={"email":"totp@example.com", "password":"long-secure-password"}).status_code == 401
    success = client.post("/api/v1/auth/login", json={"email":"totp@example.com", "password":"long-secure-password", "totp_code":totp_code(secret)})
    assert success.status_code == 200
    # The same time-step code cannot be replayed after successful authentication.
    replay = client.post("/api/v1/auth/login", json={"email":"totp@example.com", "password":"long-secure-password", "totp_code":totp_code(secret)})
    assert replay.status_code == 401


def test_password_change_revokes_sessions_across_all_tenants(tmp_path):
    from app.identity import change_member_password
    path = tmp_path / "global-revoke.sqlite3"
    migrate(path, "tenant-a")
    db = connect(path)
    try:
        with transaction(db):
            db.execute("INSERT INTO tenants(id,name) VALUES('tenant-b','Tenant B')")
            uid = provision_member(db, tenant_id="tenant-a", email="multi@example.com", display_name="Multi", password="long-secure-password", role="owner")
            db.execute("INSERT INTO tenant_memberships(id,tenant_id,user_id,role) VALUES('membership-b','tenant-b',?,'reviewer')", (uid,))
            token_a = issue_session(db, user_id=uid, tenant_id="tenant-a")
            token_b = issue_session(db, user_id=uid, tenant_id="tenant-b")
            assert change_member_password(db, user_id=uid, tenant_id="tenant-a", current_password="long-secure-password", new_password="new-long-secure-password") == 2
        assert validate_session(db, token_a) is None
        assert validate_session(db, token_b) is None
    finally:
        db.close()


def test_mfa_recovery_codes_are_hashed_single_use_and_replaceable(tmp_path):
    from app.identity import (
        encrypt_mfa_secret, generate_totp_secret, totp_code,
        regenerate_mfa_recovery_codes, consume_mfa_recovery_code,
        mfa_recovery_code_status,
    )
    path = tmp_path / "mfa-recovery.sqlite3"
    migrate(path, "tenant-a")
    db = connect(path)
    key = "test-only-mfa-encryption-key-32-bytes-minimum"
    try:
        with transaction(db):
            uid = provision_member(db, tenant_id="tenant-a", email="mfa@example.test",
                display_name="MFA", password="long-secure-password", role="auditor")
            secret = generate_totp_secret()
            db.execute("UPDATE app_users SET mfa_enabled=1,mfa_secret_enc=? WHERE id=?",
                       (encrypt_mfa_secret(secret, key), uid))
            codes = regenerate_mfa_recovery_codes(db, user_id=uid, tenant_id="tenant-a",
                current_password="long-secure-password", totp_code=totp_code(secret), encryption_key=key)
        assert len(codes) == 10 and len(set(codes)) == 10
        assert mfa_recovery_code_status(db, user_id=uid) == {"remaining": 10}
        stored = db.execute("SELECT code_sha256 FROM mfa_recovery_codes WHERE user_id=?", (uid,)).fetchall()
        assert all(row["code_sha256"] not in codes for row in stored)
        with transaction(db):
            assert consume_mfa_recovery_code(db, user_id=uid, code=codes[0])
        with transaction(db):
            assert not consume_mfa_recovery_code(db, user_id=uid, code=codes[0])
        assert mfa_recovery_code_status(db, user_id=uid) == {"remaining": 9}
        with transaction(db):
            import time
            next_counter_time = (int(time.time() // 30) + 1) * 30
            replacement = regenerate_mfa_recovery_codes(db, user_id=uid, tenant_id="tenant-a",
                current_password="long-secure-password", totp_code=totp_code(secret, next_counter_time), encryption_key=key)
        with transaction(db):
            assert not consume_mfa_recovery_code(db, user_id=uid, code=codes[1])
            assert consume_mfa_recovery_code(db, user_id=uid, code=replacement[0])
    finally:
        db.close()


def test_login_can_use_one_time_mfa_recovery_code(tmp_path):
    from app.identity import (
        encrypt_mfa_secret, generate_totp_secret, totp_code,
        regenerate_mfa_recovery_codes, authenticate_member,
    )
    path = tmp_path / "mfa-login-recovery.sqlite3"
    migrate(path, "tenant-a")
    db = connect(path)
    key = "test-only-mfa-encryption-key-32-bytes-minimum"
    try:
        with transaction(db):
            uid = provision_member(db, tenant_id="tenant-a", email="recovery-login@example.test",
                display_name="Recovery", password="long-secure-password", role="auditor")
            secret = generate_totp_secret()
            db.execute("UPDATE app_users SET mfa_enabled=1,mfa_secret_enc=? WHERE id=?",
                       (encrypt_mfa_secret(secret, key), uid))
            codes = regenerate_mfa_recovery_codes(db, user_id=uid, tenant_id="tenant-a",
                current_password="long-secure-password", totp_code=totp_code(secret), encryption_key=key)
        with transaction(db):
            result = authenticate_member(db, email="recovery-login@example.test",
                password="long-secure-password", tenant_id="tenant-a", recovery_code=codes[0],
                encryption_key=key)
        assert result and result[1]["user_id"] == uid
        with transaction(db):
            replay = authenticate_member(db, email="recovery-login@example.test",
                password="long-secure-password", tenant_id="tenant-a", recovery_code=codes[0],
                encryption_key=key)
        assert replay is None
    finally:
        db.close()


def test_account_action_tokens_are_hashed_expiring_and_single_use(tmp_path):
    from app.identity import issue_account_action_token, consume_account_action_token
    path = tmp_path / "action-tokens.sqlite3"
    migrate(path, "tenant-a")
    db = connect(path)
    try:
        with transaction(db):
            user_id = provision_member(db, tenant_id="tenant-a", email="actions@example.test",
                display_name="Actions", password="long-secure-password", role="reviewer")
            token = issue_account_action_token(db, user_id=user_id, tenant_id="tenant-a", purpose="password_reset")
            row = db.execute("SELECT token_sha256 FROM auth_action_tokens").fetchone()
            assert row["token_sha256"] != token
            assert len(row["token_sha256"]) == 64
            assert consume_account_action_token(db, token=token, purpose="password_reset") == (user_id, "tenant-a")
            assert consume_account_action_token(db, token=token, purpose="password_reset") is None
    finally:
        db.close()


def test_account_action_token_rate_limit_does_not_issue_duplicates(tmp_path):
    from app.identity import issue_account_action_token
    path = tmp_path / "action-limit.sqlite3"
    migrate(path, "tenant-a")
    db = connect(path)
    try:
        with transaction(db):
            user_id = provision_member(db, tenant_id="tenant-a", email="limit@example.test",
                display_name="Limit", password="long-secure-password", role="reviewer")
            first = issue_account_action_token(db, user_id=user_id, tenant_id="tenant-a", purpose="verify_email")
            second = issue_account_action_token(db, user_id=user_id, tenant_id="tenant-a", purpose="verify_email")
            assert first and second is None
    finally:
        db.close()
