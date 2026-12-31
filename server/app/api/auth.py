"""账号 API：注册/验证/登录/登出/改密/找回。"""

import logging
import secrets

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import _check_admin_cookie_csrf
from app.clock import utcnow
from app.db import get_session
from app.models import User
from app.services.auth import (
    ADMIN_SESSION_COOKIE,
    ADMIN_SESSION_TTL_SECONDS,
    AuthError,
    SESSION_COOKIE,
    assert_send_allowed,
    clear_login_failures,
    create_admin_session,
    create_session,
    hash_password,
    issue_code,
    record_login_failure,
    revoke_admin_session,
    revoke_all_sessions,
    revoke_current_session,
    validate_credentials,
    verify_admin_session,
    verify_code,
    verify_password,
    _assert_ip_send_limit,
    _check_login_lock,
)
from app.config import get_settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth")
admin_session_router = APIRouter(prefix="/api/admin")

# 防枚举：注册/找回的响应不区分"邮箱已存在/不存在"
_REGISTER_OK = {"message": "如果邮箱可用，验证码已发送，请查收（含垃圾邮件箱）"}


def _auth_error(exc: AuthError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=str(exc))


def _client_ip(request: Request) -> str:
    """提取可信代理传递的客户端 IP（Nitro 反代固定写入 x-forwarded-for）。"""
    xff = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if xff:
        return xff[:64]
    real_ip = (request.headers.get("x-real-ip") or "").strip()
    if real_ip:
        return real_ip[:64]
    return (request.client.host if request.client else "")[:64]


@router.post("/register")
async def register(body: dict, request: Request, session: AsyncSession = Depends(get_session)):
    try:
        email, password = validate_credentials(str(body.get("email", "")), str(body.get("password", "")))
    except AuthError as exc:
        raise _auth_error(exc)

    client_ip = _client_ip(request)
    try:
        _assert_ip_send_limit(client_ip)
    except AuthError as exc:
        raise _auth_error(exc)

    existing = await session.scalar(select(User).where(User.email == email))
    if existing is not None:
        if existing.is_verified:
            # 已激活账号：不暴露存在性，也不发码
            return _REGISTER_OK
        # 未验证的重复注册不覆盖密码，防预劫持；真实密码在邮箱验证通过时确认
        user = existing
    else:
        try:
            await assert_send_allowed(session, email, client_ip=client_ip)
        except AuthError as exc:
            raise _auth_error(exc)
        user = User(email=email, password_hash=hash_password(password))
        session.add(user)
        await session.flush()
    try:
        await issue_code(session, user, "register", client_ip=client_ip)
    except AuthError as exc:
        await session.rollback()
        raise _auth_error(exc)
    await session.commit()
    return _REGISTER_OK


@router.post("/verify")
async def verify(body: dict, request: Request, response: Response, session: AsyncSession = Depends(get_session)):
    email = str(body.get("email", "")).strip().lower()
    code = str(body.get("code", ""))
    raw_password = body.get("password")
    new_password: str | None = None
    if raw_password is not None and str(raw_password) != "":
        try:
            _, new_password = validate_credentials(email, str(raw_password))
        except AuthError as exc:
            raise _auth_error(exc)
    user = await session.scalar(select(User).where(User.email == email))
    if user is None or user.is_verified or user.status != "active":
        raise HTTPException(status_code=400, detail="验证码不正确或已过期")
    try:
        await verify_code(session, user, "register", code)
    except AuthError as exc:
        raise _auth_error(exc)
    if new_password is not None:
        user.password_hash = hash_password(new_password)
    user.is_verified = True
    user.last_login_at = utcnow()
    token = await create_session(session, user)
    _set_session_cookie(request, response, token, user)
    return {"message": "验证成功，已登录", "email": user.email}


@router.post("/resend")
async def resend(body: dict, request: Request, session: AsyncSession = Depends(get_session)):
    client_ip = _client_ip(request)
    try:
        _assert_ip_send_limit(client_ip)
    except AuthError as exc:
        raise _auth_error(exc)
    email = str(body.get("email", "")).strip().lower()
    user = await session.scalar(select(User).where(User.email == email))
    if user is None or user.is_verified:
        return _REGISTER_OK
    try:
        await issue_code(session, user, "register", client_ip=client_ip)
    except AuthError as exc:
        await session.rollback()
        raise _auth_error(exc)
    await session.commit()
    return _REGISTER_OK


@router.post("/login")
async def login(body: dict, request: Request, response: Response, session: AsyncSession = Depends(get_session)):
    email = str(body.get("email", "")).strip().lower()
    password = str(body.get("password", ""))
    client_ip = _client_ip(request)
    try:
        _check_login_lock(email, client_ip)
    except AuthError as exc:
        raise _auth_error(exc)
    user = await session.scalar(select(User).where(User.email == email))
    if user is None or not verify_password(password, user.password_hash):
        try:
            record_login_failure(email, client_ip)
        except AuthError as exc:
            raise _auth_error(exc)
        # 统一文案：不区分"账号不存在"与"密码错误"
        raise HTTPException(status_code=401, detail="邮箱或密码不正确")
    if user.status != "active":
        raise HTTPException(status_code=403, detail="账号不可用")
    if not user.is_verified:
        raise HTTPException(status_code=403, detail="邮箱未验证，请先完成验证")
    clear_login_failures(email, client_ip)
    user.last_login_at = utcnow()
    token = await create_session(session, user)
    _set_session_cookie(request, response, token, user)
    return {"message": "登录成功", "email": user.email}


@router.post("/logout")
async def logout(request: Request, response: Response, session: AsyncSession = Depends(get_session)):
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        await revoke_current_session(session, token)
    response.delete_cookie(SESSION_COOKIE, secure=_secure_request(request), httponly=True, samesite="lax")
    sync_hidden_cookie(request, response, None)
    return {"message": "已退出"}


def _user_payload(user: User, *, is_admin: bool = False) -> dict:
    return {
        "id": user.id,
        "email": user.email,
        "display_name": user.display_name,
        "avatar": user.avatar,
        "is_verified": user.is_verified,
        "is_admin": is_admin,
        "created_at": user.created_at,
        "last_login_at": user.last_login_at,
    }


async def _is_admin_user(session: AsyncSession, user: User | None) -> bool:
    if user is None or user.status != "active" or not user.is_verified:
        return False
    from app.services.settings import get_admin_user_ids

    return user.id in await get_admin_user_ids(session)


@router.get("/me")
async def me(request: Request, session: AsyncSession = Depends(get_session)):
    user = await _current_user(request, session)
    if user is None:
        raise HTTPException(status_code=401, detail="未登录")
    return _user_payload(user, is_admin=await _is_admin_user(session, user))


@router.get("/session")
async def session_state(request: Request, response: Response, session: AsyncSession = Depends(get_session)):
    """页面判断登录态用：未登录是正常状态，返回 user=null 而不是 401，访客的浏览器控制台不报错。"""
    response.headers["Cache-Control"] = "no-store"
    user = await _current_user(request, session)
    # 换账号、别处改了屏蔽或会话已失效时，在这里把浏览器中的屏蔽镜像校正为当前账号的设置。
    sync_hidden_cookie(request, response, user)
    is_admin = await _is_admin_user(session, user) if user else False
    return {"user": _user_payload(user, is_admin=is_admin) if user else None}


@router.put("/profile")
async def update_profile(
    body: dict,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    user = await _current_user(request, session)
    if user is None:
        raise HTTPException(status_code=401, detail="未登录")
    """修改昵称与头像（头像为预设样式库 key，白名单校验）。"""
    display_name = body.get("display_name")
    avatar = body.get("avatar")
    if display_name is not None:
        display_name = str(display_name).strip()
        if len(display_name) > 24:
            raise HTTPException(status_code=400, detail="昵称不超过 24 个字符")
        user.display_name = display_name or None
    if avatar is not None:
        from app.services.avatars import AVATAR_IDS

        avatar = str(avatar)
        if avatar not in AVATAR_IDS:
            raise HTTPException(status_code=400, detail="不支持的头像样式")
        user.avatar = avatar
    await session.commit()
    return {"display_name": user.display_name, "avatar": user.avatar}


@router.post("/password/change")
async def change_password(
    body: dict,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
):
    user = await _current_user(request, session)
    if user is None:
        raise HTTPException(status_code=401, detail="未登录")
    old = str(body.get("old_password", ""))
    new = str(body.get("new_password", ""))
    if not verify_password(old, user.password_hash):
        raise HTTPException(status_code=400, detail="原密码不正确")
    try:
        _, new = validate_credentials(user.email, new)
    except AuthError as exc:
        raise _auth_error(exc)
    user.password_hash = hash_password(new)
    await revoke_all_sessions(session, user.id)  # 改密后全部会话失效
    token = await create_session(session, user)
    _set_session_cookie(request, response, token, user)  # 当前设备免重登
    return {"message": "密码已修改"}


@router.post("/password/forgot")
async def forgot(body: dict, request: Request, session: AsyncSession = Depends(get_session)):
    client_ip = _client_ip(request)
    try:
        _assert_ip_send_limit(client_ip)
    except AuthError as exc:
        raise _auth_error(exc)
    email = str(body.get("email", "")).strip().lower()
    user = await session.scalar(select(User).where(User.email == email))
    if user is None or not user.is_verified:
        return _REGISTER_OK  # 防枚举
    try:
        await issue_code(session, user, "reset", client_ip=client_ip)
    except AuthError as exc:
        await session.rollback()
        raise _auth_error(exc)
    await session.commit()
    return _REGISTER_OK


@router.post("/password/reset")
async def reset(body: dict, session: AsyncSession = Depends(get_session)):
    email = str(body.get("email", "")).strip().lower()
    code = str(body.get("code", ""))
    new = str(body.get("new_password", ""))
    user = await session.scalar(select(User).where(User.email == email))
    if user is None or user.status != "active":
        raise HTTPException(status_code=400, detail="验证码不正确或已过期")
    try:
        await verify_code(session, user, "reset", code)
        _, new = validate_credentials(email, new)
    except AuthError as exc:
        raise _auth_error(exc)
    user.password_hash = hash_password(new)
    await revoke_all_sessions(session, user.id)
    return {"message": "密码已重置，请用新密码登录"}


@admin_session_router.post("/session")
async def create_admin_cookie_session(
    request: Request,
    response: Response,
    x_admin_token: str | None = Header(default=None),
):
    """用静态管理员 Token 换取短命、可撤销的 HttpOnly 会话 Cookie，避免静态 Token 落入浏览器 JS。"""
    expected = get_settings().admin_token
    if not x_admin_token or not expected or expected == "change-me" or not secrets.compare_digest(x_admin_token, expected):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid admin token")
    token = await create_admin_session(getattr(request.app.state, "redis", None))
    secure = _secure_request(request)
    response.set_cookie(
        ADMIN_SESSION_COOKIE,
        token,
        max_age=ADMIN_SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=secure,
    )
    response.delete_cookie("anisignal_admin_token", secure=secure, samesite="lax")
    return {"authenticated": True, "mode": "session"}


@admin_session_router.get("/session")
async def admin_session_state(
    request: Request,
    response: Response,
    x_admin_token: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
):
    """管理端登录态检查：未登录返回 200 authenticated=false，不暴露凭据且不产生 401 噪声。"""
    response.headers["Cache-Control"] = "no-store"
    expected = get_settings().admin_token
    if x_admin_token and expected and expected != "change-me" and secrets.compare_digest(x_admin_token, expected):
        return {"authenticated": True, "mode": "token"}
    admin_sess = request.cookies.get(ADMIN_SESSION_COOKIE)
    if admin_sess and await verify_admin_session(admin_sess, getattr(request.app.state, "redis", None)):
        return {"authenticated": True, "mode": "session"}
    user = await _current_user(request, session)
    if await _is_admin_user(session, user):
        return {"authenticated": True, "mode": "user"}
    return {"authenticated": False, "mode": None}


@admin_session_router.delete("/session")
async def delete_admin_cookie_session(request: Request, response: Response):
    """撤销服务端管理员会话并清除 Cookie。"""
    _check_admin_cookie_csrf(request)
    admin_sess = request.cookies.get(ADMIN_SESSION_COOKIE)
    if admin_sess:
        await revoke_admin_session(admin_sess, getattr(request.app.state, "redis", None))
    secure = _secure_request(request)
    response.delete_cookie(ADMIN_SESSION_COOKIE, secure=secure, httponly=True, samesite="lax")
    response.delete_cookie("anisignal_admin_token", secure=secure, samesite="lax")
    return {"authenticated": False}


def _secure_request(request: Request) -> bool:
    """经 HTTPS 访问时才标 Secure；纯 HTTP 入口（本机或局域网 IP 直连）仍能登录。"""
    if request.url.scheme == "https":
        return True
    if request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https":
        return True
    host = (
        request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    ).split(",")[0].split(":")[0].strip().lower()
    if host not in {"", "127.0.0.1", "localhost", "::1"} and get_settings().public_base_url.strip().lower().startswith("https://"):
        return True
    return False


def _set_session_cookie(request: Request, response: Response, token: str, user: User) -> None:
    settings = get_settings()
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.session_days * 24 * 3600,
        httponly=True,
        samesite="lax",
        secure=_secure_request(request),
    )
    sync_hidden_cookie(request, response, user, force=True)


def sync_hidden_cookie(request: Request, response: Response, user: User | None, *, force: bool = False) -> None:
    """让屏蔽镜像 Cookie 与账号设置一致；页面脚本要读取它来隐藏顶栏频道，因此不设 HttpOnly。"""
    from app.services.hidden_communities import HIDDEN_COOKIE, account_blocks, hidden_cookie_value

    value = hidden_cookie_value(account_blocks(user))
    current = request.cookies.get(HIDDEN_COOKIE) or ""
    if value == current and not (force and value):
        return
    if value:
        response.set_cookie(HIDDEN_COOKIE, value, max_age=get_settings().session_days * 24 * 3600,
                            samesite="lax", secure=_secure_request(request))
    else:
        response.delete_cookie(HIDDEN_COOKIE, secure=_secure_request(request), samesite="lax")


async def _current_user(request: Request, session: AsyncSession) -> User | None:
    from app.services.auth import get_user_by_token

    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    return await get_user_by_token(session, token)


async def get_optional_user(request: Request, session: AsyncSession = Depends(get_session)) -> User | None:
    """FastAPI 依赖：登录可选的公开/混合端点使用。"""
    return await _current_user(request, session)


async def get_current_user(request: Request, session: AsyncSession = Depends(get_session)) -> User:
    """FastAPI 依赖：需要登录的端点使用。"""
    user = await _current_user(request, session)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="未登录")
    return user


