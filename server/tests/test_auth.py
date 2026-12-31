"""账号系统全流程单测：注册→验证→登录→改密→找回，含安全边界。"""

import time
from collections import deque

import pytest
from sqlalchemy import select

from app.models import EmailCode, User


async def _latest_code(session, email: str, purpose: str = "register") -> str:
    code_row = await session.scalar(
        select(EmailCode)
        .join(User, EmailCode.user_id == User.id)
        .where(User.email == email, EmailCode.purpose == purpose)
        .order_by(EmailCode.id.desc())
        .limit(1)
    )
    assert code_row is not None, "验证码未签发"
    assert code_row.code_plain, "SMTP 未配置时应保留明码"
    return code_row.code_plain


async def test_full_register_login_flow(client, session):
    # 注册
    resp = await client.post(
        "/api/auth/register", json={"email": "User@Example.com ", "password": "password123"}
    )
    assert resp.status_code == 200
    # 邮箱归一化为小写
    user = await session.scalar(select(User).where(User.email == "user@example.com"))
    assert user is not None and not user.is_verified

    # 未验证登录被拒
    resp = await client.post(
        "/api/auth/login", json={"email": "user@example.com", "password": "password123"}
    )
    assert resp.status_code == 403

    # 验证码错误
    code = await _latest_code(session, "user@example.com")
    resp = await client.post(
        "/api/auth/verify", json={"email": "user@example.com", "code": "000000"}
    )
    assert resp.status_code == 400

    # 正确验证 → 自动登录
    resp = await client.post(
        "/api/auth/verify", json={"email": "user@example.com", "code": code}
    )
    assert resp.status_code == 200
    assert "anisignal_session" in resp.cookies

    # me
    resp = await client.get("/api/auth/me")
    assert resp.status_code == 200
    assert resp.json()["email"] == "user@example.com"

    resp = await client.get("/api/auth/session")
    assert resp.status_code == 200
    assert resp.json()["user"]["email"] == "user@example.com"
    assert resp.headers["cache-control"] == "no-store"

    # 登出后再 me → 401；页面用的登录态接口仍是 200，只是没有用户
    resp = await client.post("/api/auth/logout")
    assert resp.status_code == 200
    resp = await client.get("/api/auth/me")
    assert resp.status_code == 401
    resp = await client.get("/api/auth/session")
    assert resp.status_code == 200
    assert resp.json() == {"user": None}


async def test_login_wrong_password_and_lockout(client, session):
    await client.post(
        "/api/auth/register", json={"email": "a@b.com", "password": "password123"}
    )
    code = await _latest_code(session, "a@b.com")
    await client.post("/api/auth/verify", json={"email": "a@b.com", "code": code})
    await client.post("/api/auth/logout")

    for _ in range(5):
        resp = await client.post(
            "/api/auth/login", json={"email": "a@b.com", "password": "wrong-pass"}
        )
        assert resp.status_code == 401
        assert resp.json()["detail"] == "邮箱或密码不正确"  # 不泄露具体原因

    # 第 6 次即使密码正确也被锁
    resp = await client.post(
        "/api/auth/login", json={"email": "a@b.com", "password": "password123"}
    )
    assert resp.status_code == 429


async def test_change_password_revokes_sessions(client, session):
    await client.post("/api/auth/register", json={"email": "c@d.com", "password": "password123"})
    code = await _latest_code(session, "c@d.com")
    await client.post("/api/auth/verify", json={"email": "c@d.com", "code": code})

    # 建第二个会话（模拟另一设备）：直接登录再退出前保存 cookie
    resp = await client.post("/api/auth/login", json={"email": "c@d.com", "password": "password123"})
    assert resp.status_code == 200
    other_cookie = resp.cookies.get("anisignal_session")

    # 改密码（旧密码错误被拒）
    resp = await client.post(
        "/api/auth/password/change",
        json={"old_password": "nope1234", "new_password": "newpassword1"},
    )
    assert resp.status_code == 400

    resp = await client.post(
        "/api/auth/password/change",
        json={"old_password": "password123", "new_password": "newpassword1"},
    )
    assert resp.status_code == 200

    # 旧会话（另一设备）失效
    client.cookies.set("anisignal_session", other_cookie)
    resp = await client.get("/api/auth/me")
    assert resp.status_code == 401

    # 新密码可登录
    resp = await client.post("/api/auth/login", json={"email": "c@d.com", "password": "newpassword1"})
    assert resp.status_code == 200


async def test_password_reset_flow(client, session):
    await client.post("/api/auth/register", json={"email": "e@f.com", "password": "password123"})
    code = await _latest_code(session, "e@f.com")
    await client.post("/api/auth/verify", json={"email": "e@f.com", "code": code})
    resp = await client.post("/api/auth/login", json={"email": "e@f.com", "password": "password123"})
    old_cookie = resp.cookies.get("anisignal_session")

    # 忘记密码 → 发重置码（清掉注册阶段的发码限频，模拟真实时间间隔）
    from app.services.auth import _send_times

    _send_times.clear()
    resp = await client.post("/api/auth/password/forgot", json={"email": "e@f.com"})
    assert resp.status_code == 200
    reset_code = await _latest_code(session, "e@f.com", purpose="reset")

    # 重置
    resp = await client.post(
        "/api/auth/password/reset",
        json={"email": "e@f.com", "code": reset_code, "new_password": "resetpass1"},
    )
    assert resp.status_code == 200

    # 全部旧会话失效 + 新密码可登录
    client.cookies.set("anisignal_session", old_cookie)
    resp = await client.get("/api/auth/me")
    assert resp.status_code == 401
    resp = await client.post("/api/auth/login", json={"email": "e@f.com", "password": "resetpass1"})
    assert resp.status_code == 200


async def test_register_does_not_leak_existing_account(client, session):
    await client.post("/api/auth/register", json={"email": "x@y.com", "password": "password123"})
    code = await _latest_code(session, "x@y.com")
    await client.post("/api/auth/verify", json={"email": "x@y.com", "code": code})

    # 已存在邮箱再注册：响应与成功一致（防枚举）
    resp = await client.post("/api/auth/register", json={"email": "x@y.com", "password": "another123"})
    assert resp.status_code == 200
    # 未存在邮箱忘记密码：同样文案
    resp = await client.post("/api/auth/password/forgot", json={"email": "ghost@y.com"})
    assert resp.status_code == 200


async def test_unverified_repeat_register_cannot_overwrite_password(client, session):
    """V1 回归：受害者先注册、攻击者趁未验证重复注册，不能覆盖受害者密码。"""
    from app.services.auth import _send_times

    resp = await client.post("/api/auth/register", json={"email": "victim@ex.com", "password": "victim-pass-1"})
    assert resp.status_code == 200

    _send_times.clear()
    resp = await client.post("/api/auth/register", json={"email": "victim@ex.com", "password": "attacker-pass"})
    assert resp.status_code == 200

    # 受害者用最新验证码完成验证（即使未在 /verify 中重传密码），密码仍为受害者原密码
    latest = await _latest_code(session, "victim@ex.com")
    resp = await client.post("/api/auth/verify", json={"email": "victim@ex.com", "code": latest})
    assert resp.status_code == 200
    await client.post("/api/auth/logout")

    bad = await client.post("/api/auth/login", json={"email": "victim@ex.com", "password": "attacker-pass"})
    assert bad.status_code == 401
    ok = await client.post("/api/auth/login", json={"email": "victim@ex.com", "password": "victim-pass-1"})
    assert ok.status_code == 200


async def test_pre_squatted_unverified_account_uses_verifier_password(client, session):
    """V1 回归：攻击者提前抢注未验证邮箱后，受害者正常注册并验证时以受害者密码生效。"""
    from app.services.auth import _send_times

    await client.post("/api/auth/register", json={"email": "squat@ex.com", "password": "attacker-pass"})

    _send_times.clear()
    await client.post("/api/auth/register", json={"email": "squat@ex.com", "password": "victim-pass-2"})
    latest = await _latest_code(session, "squat@ex.com")
    resp = await client.post(
        "/api/auth/verify",
        json={"email": "squat@ex.com", "code": latest, "password": "victim-pass-2"},
    )
    assert resp.status_code == 200
    await client.post("/api/auth/logout")

    bad = await client.post("/api/auth/login", json={"email": "squat@ex.com", "password": "attacker-pass"})
    assert bad.status_code == 401
    ok = await client.post("/api/auth/login", json={"email": "squat@ex.com", "password": "victim-pass-2"})
    assert ok.status_code == 200


async def test_verify_rejects_already_verified_account(client, session):
    """已手动或正常激活的账号不能再通过遗留注册码改密或重登。"""
    await client.post("/api/auth/register", json={"email": "already@ex.com", "password": "orig-password"})
    code = await _latest_code(session, "already@ex.com")
    user = await session.scalar(select(User).where(User.email == "already@ex.com"))
    user.is_verified = True
    await session.commit()

    resp = await client.post(
        "/api/auth/verify",
        json={"email": "already@ex.com", "code": code, "password": "hijack-password"},
    )
    assert resp.status_code == 400
    ok = await client.post("/api/auth/login", json={"email": "already@ex.com", "password": "orig-password"})
    assert ok.status_code == 200


async def test_password_policy_and_weak_passwords(client):
    resp = await client.post("/api/auth/register", json={"email": "bad", "password": "password123"})
    assert resp.status_code == 400
    resp = await client.post("/api/auth/register", json={"email": "ok@ok.com", "password": "short"})
    assert resp.status_code == 400


async def test_send_rate_limit(client, session):
    for i in range(5):
        resp = await client.post(
            "/api/auth/register",
            json={"email": f"rate{i}@r.com" if i == 0 else "rate0@r.com", "password": "password123"},
        )
        if resp.status_code == 429:
            break
        # 同邮箱连续触发限频（间隔为 0）
    resp = await client.post(
        "/api/auth/register", json={"email": "rate0@r.com", "password": "password123"}
    )
    assert resp.status_code == 429


# ---------- 限频表封顶与淘汰（内存 DoS 与「解锁原语」） ----------


def _reset_state():
    from app.services import auth as auth_module

    auth_module._send_times.clear()
    auth_module._ip_send_times.clear()
    auth_module._login_failures.clear()
    auth_module._admin_sessions.clear()
    auth_module._state_ops = 0


def test_login_failure_table_is_bounded():
    """未认证刷随机邮箱不能无限涨内存。"""
    from app.services import auth as auth_module

    _reset_state()
    try:
        for i in range(auth_module._MAX_TRACKED_KEYS + 2000):
            auth_module.record_login_failure(f"flood{i}@example.com")
        assert len(auth_module._login_failures) <= auth_module._MAX_TRACKED_KEYS + auth_module._STATE_OPS_PER_SWEEP
    finally:
        _reset_state()


def test_send_limit_table_is_bounded():
    """注册发码那张表同样按邮箱增长，必须一起封顶。"""
    from app.services import auth as auth_module

    _reset_state()
    try:
        for i in range(auth_module._MAX_TRACKED_KEYS + 2000):
            auth_module._check_send_limit(f"flood{i}@example.com")
        assert len(auth_module._send_times) <= auth_module._MAX_TRACKED_KEYS + auth_module._STATE_OPS_PER_SWEEP
    finally:
        _reset_state()


def test_flood_does_not_unlock_victim():
    """淘汰策略必须保护「正在锁定」的条目，否则刷随机邮箱就是解锁原语。"""
    from app.services import auth as auth_module

    _reset_state()
    try:
        victim = "victim@example.com"
        for _ in range(auth_module._LOGIN_FAIL_LIMIT):
            auth_module.record_login_failure(victim)

        with pytest.raises(auth_module.AuthError):
            auth_module._check_login_lock(victim)

        for i in range(auth_module._MAX_TRACKED_KEYS * 2):
            auth_module.record_login_failure(f"flood{i}@example.com")

        # 受害者仍被锁：攻击者拿不到额外 5 次口令尝试
        with pytest.raises(auth_module.AuthError):
            auth_module._check_login_lock(victim)
    finally:
        _reset_state()


def test_expired_entries_are_swept():
    from app.services import auth as auth_module

    _reset_state()
    try:
        stale = "stale@example.com"
        auth_module._login_failures[stale] = deque([time.monotonic() - auth_module._LOGIN_FAIL_WINDOW - 1])
        auth_module._maybe_sweep(force=True)
        assert stale not in auth_module._login_failures
    finally:
        _reset_state()


async def test_full_locked_table_rejects_new_keys_and_recovers(client, monkeypatch):
    """全部条目都已锁定时，新增邮箱不能继续占内存，也不能挤掉已有锁定。"""
    from app.services import auth as auth_module

    _reset_state()
    monkeypatch.setattr(auth_module, "_MAX_TRACKED_KEYS", 8)
    monkeypatch.setattr(auth_module, "_STATE_OPS_PER_SWEEP", 32)
    capacity = auth_module._MAX_TRACKED_KEYS + auth_module._STATE_OPS_PER_SWEEP
    now = auth_module.time.monotonic()
    try:
        for i in range(capacity):
            auth_module._login_failures[f"locked{i}@example.com"] = deque(
                [now] * auth_module._LOGIN_FAIL_LIMIT
            )

        for i in range(5):
            response = await client.post(
                "/api/auth/login",
                json={"email": f"overflow{i}@example.com", "password": "wrong-password"},
            )
            assert response.status_code == 429
        assert len(auth_module._login_failures) == capacity
        with pytest.raises(auth_module.AuthError):
            auth_module._check_login_lock("locked0@example.com")

        for times in auth_module._login_failures.values():
            times.clear()
            times.append(now - auth_module._LOGIN_FAIL_WINDOW - 1)
        auth_module._maybe_sweep(force=True)
        response = await client.post(
            "/api/auth/login",
            json={"email": "recovered@example.com", "password": "wrong-password"},
        )
        assert response.status_code == 401
        assert len(auth_module._login_failures) == 1
    finally:
        _reset_state()


async def test_session_cookie_is_secure_only_over_https(client, session):
    from app.services.auth import hash_password

    session.add(User(email="secure@example.com", password_hash=hash_password("password123"), is_verified=True))
    await session.commit()
    body = {"email": "secure@example.com", "password": "password123"}

    plain = await client.post("/api/auth/login", json=body)
    assert plain.status_code == 200
    assert "secure" not in plain.headers["set-cookie"].lower()

    client.base_url = "https://test"
    secure = await client.post("/api/auth/login", json=body)
    assert secure.status_code == 200
    assert "; secure" in secure.headers["set-cookie"].lower()
    logout = await client.post("/api/auth/logout")
    assert "; secure" in logout.headers["set-cookie"].lower()


async def test_admin_http_only_session_lifecycle_and_revocation(client, admin_headers):
    """V4 回归：管理员 Token 换取 HttpOnly/Secure/SameSite 会话，登出后服务端立即撤销。"""
    client.base_url = "https://test"
    bad = await client.post("/api/admin/session", headers={"X-Admin-Token": "wrong"})
    assert bad.status_code == 401

    login = await client.post("/api/admin/session", headers=admin_headers)
    assert login.status_code == 200
    raw_cookie = "\n".join(login.headers.get_list("set-cookie")).lower()
    assert "anisignal_admin_session=" in raw_cookie
    assert "httponly" in raw_cookie
    assert "samesite=lax" in raw_cookie
    assert "; secure" in raw_cookie
    assert "test-admin-token" not in raw_cookie

    # 仅凭 HttpOnly Cookie 即可访问管理接口，不带 X-Admin-Token
    state = await client.get("/api/admin/session")
    assert state.json() == {"authenticated": True, "mode": "session"}
    ov = await client.get("/api/admin/overview")
    assert ov.status_code == 200

    # 跨站写请求拦截
    csrf = await client.delete("/api/admin/session", headers={"Sec-Fetch-Site": "cross-site"})
    assert csrf.status_code == 401

    # 正常退出后原 Cookie 立即失效（服务端已撤销）
    saved = client.cookies.get("anisignal_admin_session")
    out = await client.delete("/api/admin/session")
    assert out.status_code == 200
    client.cookies.set("anisignal_admin_session", saved)
    revoked = await client.get("/api/admin/overview")
    assert revoked.status_code == 401


async def test_register_ip_rate_limit_prevents_quota_exhaustion_and_junk_users(client, session):
    """V5 回归：同一 IP 用不同新邮箱连续注册被单 IP 限流拦截，且不写入垃圾用户。"""
    from app.services import auth as auth_module

    _reset_state()
    headers = {"X-Forwarded-For": "203.0.113.10"}
    try:
        for i in range(auth_module._IP_SEND_HOURLY_LIMIT):
            r = await client.post(
                "/api/auth/register",
                json={"email": f"ipcap{i}@example.com", "password": "password123"},
                headers=headers,
            )
            assert r.status_code == 200

        blocked = await client.post(
            "/api/auth/register",
            json={"email": "ipcap-blocked@example.com", "password": "password123"},
            headers=headers,
        )
        assert blocked.status_code == 429
        junk = await session.scalar(select(User).where(User.email == "ipcap-blocked@example.com"))
        assert junk is None
    finally:
        _reset_state()


async def test_verify_and_reset_unify_error_messages(client, session):
    """V7 回归：不存在用户、无码用户、错码用户与封禁账号返回完全一致的 400 错误文案。"""
    from app.services.auth import hash_password

    session.add(User(email="nocode@ex.com", password_hash=hash_password("password123"), is_verified=False))
    session.add(
        User(email="banned@ex.com", password_hash=hash_password("password123"), is_verified=True, status="banned")
    )
    await session.commit()
    await client.post("/api/auth/register", json={"email": "hascode@ex.com", "password": "password123"})

    r_missing = await client.post("/api/auth/verify", json={"email": "nobody@ex.com", "code": "000000"})
    r_nocode = await client.post("/api/auth/verify", json={"email": "nocode@ex.com", "code": "000000"})
    r_wrong = await client.post("/api/auth/verify", json={"email": "hascode@ex.com", "code": "000000"})
    assert {r_missing.status_code, r_nocode.status_code, r_wrong.status_code} == {400}
    assert r_missing.json() == r_nocode.json() == r_wrong.json() == {"detail": "验证码不正确或已过期"}

    rs_missing = await client.post(
        "/api/auth/password/reset", json={"email": "nobody@ex.com", "code": "000000", "new_password": "newpassword1"}
    )
    rs_banned = await client.post(
        "/api/auth/password/reset", json={"email": "banned@ex.com", "code": "000000", "new_password": "newpassword1"}
    )
    assert rs_missing.status_code == rs_banned.status_code == 400
    assert rs_missing.json() == rs_banned.json() == {"detail": "验证码不正确或已过期"}


async def test_login_lockout_scoped_by_ip_prevents_targeted_dos(client, session):
    """V8 回归：攻击者 IP 连续错密 5 次仅锁定该来源 IP，不影响正常用户从自己 IP 登录。"""
    from app.services.auth import hash_password

    _reset_state()
    session.add(User(email="target@ex.com", password_hash=hash_password("password123"), is_verified=True))
    await session.commit()
    try:
        for _ in range(5):
            resp = await client.post(
                "/api/auth/login",
                json={"email": "target@ex.com", "password": "wrong-pass"},
                headers={"X-Forwarded-For": "198.51.100.7"},
            )
            assert resp.status_code == 401

        # 攻击者 IP 被锁
        blocked = await client.post(
            "/api/auth/login",
            json={"email": "target@ex.com", "password": "password123"},
            headers={"X-Forwarded-For": "198.51.100.7"},
        )
        assert blocked.status_code == 429

        # 受害者从自己 IP 正常登录不受影响
        ok = await client.post(
            "/api/auth/login",
            json={"email": "target@ex.com", "password": "password123"},
            headers={"X-Forwarded-For": "203.0.113.42"},
        )
        assert ok.status_code == 200
    finally:
        _reset_state()


async def test_session_respects_absolute_max_lifetime(client, session):
    """V12 回归：长期活跃会话不能突破 created_at + session_max_days 绝对上限。"""
    from datetime import timedelta
    from app.clock import utcnow
    from app.config import get_settings
    from app.models import UserSession
    from app.services.auth import create_session, get_user_by_token, hash_password

    user = User(email="abs@ex.com", password_hash=hash_password("password123"), is_verified=True)
    session.add(user)
    await session.commit()
    token = await create_session(session, user)
    row = await session.scalar(select(UserSession).where(UserSession.user_id == user.id))
    row.created_at = utcnow() - timedelta(days=get_settings().session_max_days + 1)
    row.expires_at = utcnow() + timedelta(days=10)
    await session.commit()

    assert await get_user_by_token(session, token) is None
