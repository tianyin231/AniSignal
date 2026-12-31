"""账号安全服务：scrypt 密码、服务端会话、邮箱验证码、进程内限频。

限频说明：api 容器单 uvicorn worker，进程内字典即全局生效；
扩多 worker 时需换成 Redis 计数。
"""

import hashlib
import logging
import re
import secrets
import time
from collections import deque
from datetime import timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import utcnow
from app.models import EmailCode, User, UserSession
from app.services.email_templates import code_email
from app.services.mailer import send_email

logger = logging.getLogger(__name__)

SESSION_COOKIE = "anisignal_session"
ADMIN_SESSION_COOKIE = "anisignal_admin_session"
ADMIN_SESSION_TTL_SECONDS = 12 * 3600
_MAX_ADMIN_SESSIONS = 64
_CODE_TTL_MINUTES = 15
_CODE_MAX_ATTEMPTS = 5
_SEND_MIN_INTERVAL = 60  # 同邮箱两次发码最小间隔（秒）
_SEND_HOURLY_LIMIT = 5
_IP_SEND_HOURLY_LIMIT = 5  # 单 IP 每小时发码上限（远低于全站 mail_hourly_limit）
_LOGIN_FAIL_WINDOW = 15 * 60
_LOGIN_FAIL_LIMIT = 5

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# 进程内限频与管理会话兜底状态（单 worker 有效）
_send_times: dict[str, deque[float]] = {}
_ip_send_times: dict[str, deque[float]] = {}
_smtp_send_times: deque[float] = deque()
_login_failures: dict[str, deque[float]] = {}
_admin_sessions: dict[str, float] = {}

# 这两张表都按「外部可控的键」增长（任意邮箱都能各插一条），必须封顶：
# 未认证请求刷 /register 或刷登录失败就能让进程内存无限涨，属慢漏型 DoS。
_MAX_TRACKED_KEYS = 5000
_STATE_OPS_PER_SWEEP = 128
_state_ops = 0


def _locked(state: dict[str, deque[float]], key: str, limit: int, window: float, now: float) -> bool:
    """该键当前是否处于锁定中（窗口内失败次数达上限）。"""
    fails = state.get(key)
    if not fails:
        return False
    return len(fails) >= limit and now - fails[-1] <= window


def _sweep_state(
    state: dict[str, deque[float]],
    *,
    ttl: float,
    now: float,
    protect_locked: bool = False,
    limit: int = 0,
    window: float = 0.0,
) -> None:
    """清过期条目；超过上限时淘汰最久未活动的键。

    淘汰**跳过正在锁定中的键**：分支版本按首先失败时间淘汰，恰好优先踢掉「已经
    攒满次数、正在锁」的账号，等于给攻击者一个解锁原语（刷一万个随机邮箱即可把
    受害者的 15 分钟锁定清零）。只淘汰未锁定的键；全部锁定时由写入侧拒绝新增键。
    """
    for key, times in list(state.items()):
        if not times or now - times[-1] > ttl:
            state.pop(key, None)
    overflow = len(state) - _MAX_TRACKED_KEYS
    if overflow <= 0:
        return
    if protect_locked:
        candidates = [
            (key, times)
            for key, times in state.items()
            if not _locked(state, key, limit, window, now)
        ]
    else:
        candidates = list(state.items())
    candidates.sort(key=lambda item: item[1][-1] if item[1] else 0.0)
    for key, _ in candidates[:overflow]:
        state.pop(key, None)


def _maybe_sweep(*, force: bool = False) -> None:
    """每 N 次状态写入扫一次，避免每次请求都全表扫（把清理变成 CPU 放大器）。"""
    global _state_ops
    _state_ops += 1
    if not force and _state_ops % _STATE_OPS_PER_SWEEP:
        return
    now = time.monotonic()
    _sweep_state(_send_times, ttl=3600.0, now=now)
    _sweep_state(_ip_send_times, ttl=3600.0, now=now)
    _sweep_state(
        _login_failures,
        ttl=_LOGIN_FAIL_WINDOW,
        now=now,
        protect_locked=True,
        limit=_LOGIN_FAIL_LIMIT,
        window=_LOGIN_FAIL_WINDOW,
    )


class AuthError(Exception):
    """业务错误（带对用户安全的提示文案）。"""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


# ---------- 密码 ----------

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32
    )
    return f"scrypt$16384$8$1${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt_hex, hash_hex = stored.split("$")
        digest = hashlib.scrypt(
            password.encode("utf-8"),
            salt=bytes.fromhex(salt_hex),
            n=int(n), r=int(r), p=int(p),
            dklen=len(bytes.fromhex(hash_hex)),
        )
        return secrets.compare_digest(digest.hex(), hash_hex)
    except (ValueError, TypeError):
        return False


def validate_credentials(email: str, password: str) -> tuple[str, str]:
    email = email.strip().lower()
    if not _EMAIL_RE.match(email) or len(email) > 255:
        raise AuthError("邮箱格式不正确")
    if len(password) < 8 or len(password) > 128:
        raise AuthError("密码至少 8 位")
    return email, password


# ---------- 验证码 ----------

def _assert_email_send_limit(email: str) -> None:
    now = time.monotonic()
    times = _send_times.get(email)
    if not times:
        return
    while times and now - times[0] > 3600:
        times.popleft()
    if times and now - times[-1] < _SEND_MIN_INTERVAL:
        raise AuthError("发送太频繁，请 1 分钟后再试", 429)
    if len(times) >= _SEND_HOURLY_LIMIT:
        raise AuthError("发送次数过多，请 1 小时后再试", 429)


def _assert_ip_send_limit(client_ip: str) -> None:
    if not client_ip:
        return
    now = time.monotonic()
    times = _ip_send_times.get(client_ip)
    if not times:
        return
    while times and now - times[0] > 3600:
        times.popleft()
    if len(times) >= _IP_SEND_HOURLY_LIMIT:
        raise AuthError("请求过于频繁，请 1 小时后再试", 429)


def _check_send_limit(email: str, client_ip: str = "") -> None:
    _assert_ip_send_limit(client_ip)
    _assert_email_send_limit(email)
    now = time.monotonic()
    _send_times.setdefault(email, deque()).append(now)
    if client_ip:
        _ip_send_times.setdefault(client_ip, deque()).append(now)
    _maybe_sweep()


async def assert_send_allowed(session: AsyncSession, email: str, *, client_ip: str = "") -> None:
    """在执行密码哈希与写库前先校验 IP、邮箱频控及全站 SMTP 滚动配额（不计次）。"""
    _assert_ip_send_limit(client_ip)
    _assert_email_send_limit(email)
    from app.config import get_settings
    from app.services.settings import get_effective_smtp

    smtp = await get_effective_smtp(session)
    if smtp.get("host") and smtp.get("user") and smtp.get("password"):
        cap = get_settings().mail_hourly_limit
        if cap > 0:
            now = time.monotonic()
            while _smtp_send_times and now - _smtp_send_times[0] > 3600:
                _smtp_send_times.popleft()
            if len(_smtp_send_times) >= cap:
                raise AuthError("全站发信通道繁忙，请稍后再试或联系管理员激活账号", 429)


async def issue_code(session: AsyncSession, user: User, purpose: str, *, client_ip: str = "") -> bool:
    """签发验证码并发送；返回是否真实发信（False=走落库通道）。"""
    await assert_send_allowed(session, user.email, client_ip=client_ip)
    _check_send_limit(user.email, client_ip)
    # 旧未用码全部作废
    await session.execute(
        update(EmailCode)
        .where(EmailCode.user_id == user.id, EmailCode.purpose == purpose, EmailCode.used_at.is_(None))
        .values(used_at=utcnow())
    )
    code = f"{secrets.randbelow(1000000):06d}"
    row = EmailCode(
        user_id=user.id,
        purpose=purpose,
        code_hash=hashlib.sha256(code.encode()).hexdigest(),
        expires_at=utcnow() + timedelta(minutes=_CODE_TTL_MINUTES),
    )
    session.add(row)
    await session.flush()

    action = "注册验证" if purpose == "register" else "密码重置"
    from app.services.settings import get_effective_smtp

    smtp = await get_effective_smtp(session)
    smtp_enabled = bool(smtp.get("host") and smtp.get("user") and smtp.get("password"))

    sent = await send_email(
        user.email,
        f"AniSignal {action}验证码",
        f"你的验证码是：{code}\n{action}码 {_CODE_TTL_MINUTES} 分钟内有效。\n"
        f"如果这不是你本人的操作，请忽略本邮件。",
        smtp=smtp,
        html_body=code_email(action, code, _CODE_TTL_MINUTES),
    )
    if sent and smtp_enabled:
        _smtp_send_times.append(time.monotonic())
    if not sent:
        row.code_plain = code  # SMTP 未配置/失败：管理端排查通道
        logger.info("verification code for %s retained in db (smtp unavailable)", user.email)
    return sent


async def verify_code(session: AsyncSession, user: User, purpose: str, code: str) -> None:
    row = await session.scalar(
        select(EmailCode)
        .where(
            EmailCode.user_id == user.id,
            EmailCode.purpose == purpose,
            EmailCode.used_at.is_(None),
        )
        .order_by(EmailCode.id.desc())
        .limit(1)
    )
    # 统一错误文案，避免通过提示差异枚举账号或验证码状态
    if row is None or row.expires_at <= utcnow() or row.attempts >= _CODE_MAX_ATTEMPTS:
        raise AuthError("验证码不正确或已过期")
    if not secrets.compare_digest(
        hashlib.sha256(code.strip().encode()).hexdigest(), row.code_hash
    ):
        row.attempts += 1
        await session.commit()
        raise AuthError("验证码不正确或已过期")
    row.used_at = utcnow()


# ---------- 会话 ----------

async def create_session(session: AsyncSession, user: User) -> str:
    from app.config import get_settings

    token = secrets.token_urlsafe(32)
    session.add(
        UserSession(
            user_id=user.id,
            token_hash=hashlib.sha256(token.encode()).hexdigest(),
            expires_at=utcnow() + timedelta(days=get_settings().session_days),
        )
    )
    await session.commit()
    return token


async def get_user_by_token(session: AsyncSession, token: str) -> User | None:
    row = await session.scalar(
        select(UserSession).where(
            UserSession.token_hash == hashlib.sha256(token.encode()).hexdigest()
        )
    )
    if row is None:
        return None
    from app.config import get_settings

    now = utcnow()
    settings = get_settings()
    abs_deadline = row.created_at + timedelta(days=settings.session_max_days)
    if row.expires_at <= now or abs_deadline <= now:
        return None
    user = await session.get(User, row.user_id)
    if user is None or user.status != "active":
        return None
    # 滑动续期（受 created_at + session_max_days 绝对上限约束）
    row.last_seen_at = now
    row.expires_at = min(now + timedelta(days=settings.session_days), abs_deadline)
    await session.commit()
    return user


async def revoke_current_session(session: AsyncSession, token: str) -> None:
    await session.execute(
        delete(UserSession).where(
            UserSession.token_hash == hashlib.sha256(token.encode()).hexdigest()
        )
    )
    await session.commit()


async def revoke_all_sessions(session: AsyncSession, user_id: int) -> None:
    await session.execute(delete(UserSession).where(UserSession.user_id == user_id))
    await session.commit()


# ---------- 管理员短命可撤销会话（HttpOnly Cookie，不将静态 Token 写入浏览器） ----------

def _admin_session_key(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def create_admin_session(redis=None) -> str:
    token = secrets.token_urlsafe(32)
    digest = _admin_session_key(token)
    if redis is not None:
        try:
            await redis.set(f"anisignal:admin-sess:{digest}", "1", ex=ADMIN_SESSION_TTL_SECONDS)
            return token
        except Exception:  # noqa: BLE001 - Redis 异常时回退进程内存储
            pass
    now = time.monotonic()
    for k, exp in list(_admin_sessions.items()):
        if exp <= now:
            _admin_sessions.pop(k, None)
    if len(_admin_sessions) >= _MAX_ADMIN_SESSIONS:
        oldest = min(_admin_sessions, key=_admin_sessions.get)
        _admin_sessions.pop(oldest, None)
    _admin_sessions[digest] = now + ADMIN_SESSION_TTL_SECONDS
    return token


async def verify_admin_session(token: str, redis=None) -> bool:
    if not token or len(token) > 256:
        return False
    digest = _admin_session_key(token)
    if redis is not None:
        try:
            if await redis.exists(f"anisignal:admin-sess:{digest}"):
                return True
        except Exception:  # noqa: BLE001 - 降级查进程内兜底表
            pass
    exp = _admin_sessions.get(digest)
    if exp is None:
        return False
    if exp <= time.monotonic():
        _admin_sessions.pop(digest, None)
        return False
    return True


async def revoke_admin_session(token: str, redis=None) -> None:
    if not token:
        return
    digest = _admin_session_key(token)
    _admin_sessions.pop(digest, None)
    if redis is not None:
        try:
            await redis.delete(f"anisignal:admin-sess:{digest}")
        except Exception:  # noqa: BLE001
            pass


# ---------- 登录防爆破 ----------

def _login_key(email: str, client_ip: str = "") -> str:
    return f"{email}\0{client_ip}" if client_ip else email


def _check_login_lock(email: str, client_ip: str = "") -> None:
    now = time.monotonic()
    key = _login_key(email, client_ip)
    # 不要用 setdefault：登录成功也会走这里，给每个邮箱插一个空 deque 等于又开一个
    # 无界增长面（任意邮箱都能塞一条）
    fails = _login_failures.get(key)
    if not fails:
        return
    while fails and now - fails[0] > _LOGIN_FAIL_WINDOW:
        fails.popleft()
    if len(fails) >= _LOGIN_FAIL_LIMIT:
        raise AuthError("失败次数过多，请 15 分钟后再试", 429)


def record_login_failure(email: str, client_ip: str = "") -> None:
    _maybe_sweep()
    key = _login_key(email, client_ip)
    # 两轮清理之间最多多容纳一批新键；全是锁定条目时拒绝新增，不能无限增长或解锁旧账号。
    if key not in _login_failures and len(_login_failures) >= _MAX_TRACKED_KEYS + _STATE_OPS_PER_SWEEP:
        raise AuthError("登录请求过多，请稍后再试", 429)
    _login_failures.setdefault(key, deque()).append(time.monotonic())


def clear_login_failures(email: str, client_ip: str = "") -> None:
    _login_failures.pop(_login_key(email, client_ip), None)
