"""插件接入密钥只授权本实例的会话，不授予站点管理员权限。"""

import hashlib
import json
import secrets
from datetime import datetime, timedelta

from sqlalchemy import func, select, update

from app.clock import to_naive_utc, utcnow
from app.models import BotClient, BotDelivery, BotTarget, SiteSetting, User
from app.services.public_cache import BOT_RUNTIME_PREFIX, get_cache_redis
from app.services.settings import get_setting, set_setting

LEGACY_CLIENT = "legacy"


def setting_key(name: str, client_id: str) -> str:
    return name if client_id == LEGACY_CLIENT else f"{name}_{client_id}"


async def authenticate(session, token: str) -> str | None:
    if token.startswith("asu_"):
        parts = token.split("_", 2)
        if len(parts) != 3:
            return None
        row = await session.scalar(select(BotClient).join(User, User.id == BotClient.user_id).where(
            BotClient.id == parts[1], BotClient.enabled.is_(True), User.status == "active", User.is_verified.is_(True)))
        if row and secrets.compare_digest(hashlib.sha256(token.encode()).hexdigest(), row.token_hash):
            return row.id
        return None
    clients = await get_setting(session, "bot_clients") or {}
    legacy = clients.get(LEGACY_CLIENT, {})
    expected = (await get_setting(session, "bot_bridge") or {}).get("tools_key", "")
    # 已绑定用户的接入不再接受旧插件密钥，轮换/撤销不会被旧密钥绕过。
    legacy_bound = await session.get(BotClient, LEGACY_CLIENT)
    if expected and not legacy_bound and legacy.get("enabled", True) and secrets.compare_digest(token, expected):
        return LEGACY_CLIENT
    if not token.startswith("asb_"):
        return None
    parts = token.split("_", 2)
    if len(parts) != 3:
        return None
    client = clients.get(parts[1], {})
    if await session.get(BotClient, parts[1]):
        return None
    digest = hashlib.sha256(token.encode()).hexdigest()
    if client.get("enabled") and secrets.compare_digest(digest, client.get("key_hash", "")):
        return parts[1]
    return None


def user_token(row: BotClient) -> str:
    token = f"asu_{row.id}_{secrets.token_urlsafe(32)}"
    row.token_hash = hashlib.sha256(token.encode()).hexdigest()
    row.token_tail = token[-4:]
    row.rotated_at = utcnow()
    return token


async def create_user_client(session, user: User, name: str, *, client_id: str | None = None):
    row = BotClient(id=client_id or secrets.token_hex(12), user_id=user.id, name=name, enabled=True)
    token = user_token(row)
    session.add(row)
    await session.commit()
    return row, token


async def revoke_user_client(session, row: BotClient):
    row.enabled = False
    owned = select(BotTarget.id).where(BotTarget.client_id == row.id)
    await session.execute(update(BotDelivery).where(BotDelivery.target_id.in_(owned),
        BotDelivery.status.in_(["pending", "failed"])).values(status="cancelled", receipt=None, error="用户已撤销接入 Token", updated_at=utcnow()))
    await session.execute(update(BotTarget).where(BotTarget.client_id == row.id).values(enabled=False))
    await session.commit()


async def identity(session, client_id: str) -> dict:
    row = await session.get(BotClient, client_id)
    if row:
        from app.services.account_limits import quota_view
        user = await session.get(User, row.user_id)
        return {"client_id": row.id, "name": row.name, "user": {"id": user.id,
            "display_name": user.display_name or user.email.split("@", 1)[0]}, "legacy": False,
            "quota": await quota_view(session, row.user_id)}
    config = (await get_setting(session, "bot_clients") or {}).get(client_id, {})
    return {"client_id": client_id, "name": config.get("name", "现有 AstrBot"), "user": None, "legacy": True}


async def client_settings(session, name: str, ids) -> dict[str, dict]:
    keys = {setting_key(name, client_id): client_id for client_id in ids}
    if not keys:
        return {}
    rows = await session.execute(select(SiteSetting.key, SiteSetting.value).where(SiteSetting.key.in_(keys)))
    return {keys[key]: value for key, value in rows if isinstance(value, dict)}


def _seen_at(data: dict):
    try:
        return to_naive_utc(datetime.fromisoformat(data.get("last_seen")))
    except (TypeError, ValueError, OverflowError):
        return None


async def runtimes(session, ids) -> dict[str, dict]:
    """每次批量读取心跳，缺失或损坏的缓存单独回退数据库。"""
    ids = list(ids)
    values = {}
    redis = get_cache_redis()
    if ids and redis is not None:
        try:
            replies = await redis.mget([f"{BOT_RUNTIME_PREFIX}{key}" for key in ids])
        except Exception:  # noqa: BLE001 - 短时故障不影响管理端读取快照
            replies = []
        for key, raw in zip(ids, replies):
            try:
                data = json.loads(raw) if raw else None
            except (ValueError, TypeError):
                continue
            if isinstance(data, dict) and _seen_at(data) is not None:
                values[key] = data
    values.update(await client_settings(session, "bot_runtime", set(ids) - values.keys()))
    cutoff = utcnow() - timedelta(minutes=2)
    result = {}
    for key in ids:
        data = values.get(key, {})
        seen = _seen_at(data)
        result[key] = {"last_seen": seen.isoformat() if seen else None,
                       "version": data.get("version") or "", "online": bool(seen and seen > cutoff)}
    return result


async def user_client_views(session, user_id: int | None) -> list[dict]:
    if user_id is None:
        return []
    return await client_views(session, user_id=user_id)


async def issue_key(session, name: str, client_id: str | None = None) -> tuple[str, str]:
    clients = dict(await get_setting(session, "bot_clients") or {})
    client_id = client_id or secrets.token_hex(12)
    token = f"asb_{client_id}_{secrets.token_urlsafe(32)}"
    previous = clients.get(client_id, {})
    clients[client_id] = {**previous, "name": name, "enabled": previous.get("enabled", True),
                          "created_at": previous.get("created_at", utcnow().isoformat()),
                          "key_hash": hashlib.sha256(token.encode()).hexdigest()}
    if client_id == LEGACY_CLIENT:
        bridge = dict(await get_setting(session, "bot_bridge") or {})
        bridge["tools_key"] = token
        await set_setting(session, "bot_bridge", bridge)
    await set_setting(session, "bot_clients", clients)
    return client_id, token


async def client_views(session, *, user_id: int | None = None) -> list[dict]:
    """账户页始终先按所有者限定接入，管理页额外合并旧版接入。"""
    query = select(BotClient.id, BotClient.name, BotClient.user_id, BotClient.enabled, BotClient.token_tail,
                   BotClient.created_at, BotClient.rotated_at).order_by(BotClient.user_id, BotClient.created_at.desc())
    legacy = {}
    if user_id is not None:
        query = query.where(BotClient.user_id == user_id)
    else:
        legacy = dict(await get_setting(session, "bot_clients") or {})
        if (await get_setting(session, "bot_bridge") or {}).get("tools_key"):
            legacy.setdefault(LEGACY_CLIENT, {"name": "现有 AstrBot", "enabled": True})
    owned = (await session.execute(query)).all()
    ids = [row.id for row in owned]
    for key in ids:
        legacy.pop(key, None)
    counts = dict((await session.execute(
        select(BotTarget.client_id, func.count()).where(BotTarget.client_id.in_(ids)).group_by(BotTarget.client_id)
    )).all()) if ids else {}
    runtime = await runtimes(session, [*legacy, *ids])
    rows = [
        {"id": key, "name": config["name"], "enabled": config.get("enabled", True)}
        for key, config in legacy.items()
    ]
    for row in owned:
        item = {"id": row.id, "name": row.name, "enabled": row.enabled, "token_tail": row.token_tail,
                "created_at": row.created_at, "rotated_at": row.rotated_at, "target_count": counts.get(row.id, 0)}
        if user_id is None:
            item["owner_id"] = row.user_id
        rows.append(item)
    for item in rows:
        item.update(runtime[item["id"]])
        item["online"] = bool(item["enabled"] and item["online"])
    return rows
