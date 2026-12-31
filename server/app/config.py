"""Application configuration, driven by environment variables (prefix ANISIGNAL_)."""

from functools import lru_cache
import ipaddress

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ANISIGNAL_", env_file=".env", extra="ignore"
    )

    database_url: str = "mysql+asyncmy://root@localhost:3306/anisignal"
    database_password: str = ""
    redis_url: str = "redis://localhost:6379/0"

    # fake-ip 等透明代理场景可显式放行的出站网段（逗号分隔，如 198.18.0.0/15；回环与云元数据永远禁止）
    egress_allow_cidrs: str = ""

    @property
    def resolved_database_url(self) -> str:
        if not self.database_password:
            return self.database_url
        parsed = make_url(self.database_url)
        if parsed.password is not None:
            return self.database_url
        return parsed.set(password=self.database_password).render_as_string(hide_password=False)

    @property
    def egress_allow_networks(self) -> tuple[ipaddress._BaseNetwork, ...]:
        nets = []
        for raw in self.egress_allow_cidrs.split(","):
            raw = raw.strip()
            if raw:
                nets.append(ipaddress.ip_network(raw, strict=False))
        return tuple(nets)

    # 单管理员 Token；生产必须通过环境变量覆盖
    admin_token: str = ""

    # 对外站点基址（生成 RSS 等外部引用链接用；留空则回落到请求基址）
    public_base_url: str = ""

    # 容器部署默认启用统一资讯读取。
    news_unified_enabled: bool = False

    # AI 密钥池 env 兜底（逗号分隔；DB site_settings 的 api_keys 优先）
    ai_api_keys: str = ""

    # YouTube Data API v3 key（配置后 YouTube 目标改走官方接口，RSS 作为失败回退）
    youtube_api_key: str = ""

    # GitHub 只读令牌（完全可选；留空默认匿名采集，Releases 限流时自动回退公开 Atom）
    github_token: str = ""

    # 运营方配置的一路公开 RSS/Atom 或独立小黑盒只读网关（DB site_settings 优先，此处兜底）。
    xiaoheihe_feed_url: str = ""
    xiaoheihe_bridge_url: str = ""
    xiaoheihe_bridge_token: str = ""

    # 随机壁纸源（逗号分隔公开 HTTPS 302 图源，按序故障切换；留空沿用内置默认多源，填 local/off 仅用站内风景图）
    wallpaper_urls: str = ""
    wallpaper_mobile_urls: str = ""

    @property
    def resolved_wallpaper_urls(self) -> tuple[str, ...] | None:
        raw = self.wallpaper_urls.strip()
        if not raw:
            return None
        if raw.lower() in {"local", "none", "off", "false", "0"}:
            return ()
        return tuple(item.strip() for item in raw.split(",") if item.strip())

    @property
    def resolved_wallpaper_mobile_urls(self) -> tuple[str, ...]:
        raw = self.wallpaper_mobile_urls.strip()
        if not raw or raw.lower() in {"local", "none", "off", "false", "0"}:
            return ()
        return tuple(item.strip() for item in raw.split(",") if item.strip())

    # 允许的跨域来源（逗号分隔；web 部署地址变化时在此追加）
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    # 本地测试模式（python -m app.local 自动开启）：
    # SQLite + 进程内任务执行，不需要 MySQL / Redis / Docker
    local_mode: bool = False

    # bilibili CLI
    bili_bin: str = "bili"
    bili_timeout_seconds: float = 120.0
    bili_max_retries: int = 2
    # 私有 Cookie 文件只读挂载；留空沿用匿名采集，凭据不进入数据库或镜像。
    bili_cookie_file: str = ""

    # 鸣潮官方账号等账号 UID 走配置，禁止硬编码（见项目 skill 合规红线）
    wuthering_waves_bili_mid: str = "1955897084"
    # 碧蓝航线官方 B 站账号（UID 2026-09-02 经 bili CLI 核验，认证"碧蓝航线官方账号"）
    azur_lane_bili_mid: str = "233114659"
    # 崩坏星穹铁道官方 B 站账号（UID 2026-09-05 经 bili CLI 核验，认证"崩坏：星穹铁道官方账号"）
    star_rail_bili_mid: str = "1340190821"
    # 明日方舟官方 B 站账号（UID 2026-09-06 经 bili CLI 核验，认证"明日方舟官方账号"）
    arknights_bili_mid: str = "161775300"
    genshin_bili_mid: str = "401742377"
    endfield_bili_mid: str = "1265652806"
    # 2026-11-07 逐个核对 B站企业认证。
    zenless_bili_mid: str = "1636034895"
    petit_planet_bili_mid: str = "3546622923377024"
    nexus_anima_bili_mid: str = "3546886017387331"
    roco_bili_mid: str = "626796832"
    azur_promilia_bili_mid: str = "3546569016085336"
    neverness_bili_mid: str = "3546636978489848"
    infinity_nikki_bili_mid: str = "3461576715667734"

    # YouTube 官方频道白名单："频道ID:名称" 逗号分隔（分区归属由采集目标的 community 决定）
    official_youtube_channels: str = (
        "UC0Bi5KMcECRVYis5Gb_ZYZQ:Wuthering Waves 官方频道,"
        "UCPeJaqP6WgxUVDcpYkXZKMQ:Azur Lane Official,"
        "UC2PeMPA8PAOp-bynLoCeMLA:Honkai Star Rail 官方频道,"
        "UCR0J2NYGuC8epsa1O4DMmXQ:Arknights Official,"
        "UCiS882YPwZt1NfaM0gR0D9Q:Genshin Impact 官方频道,"
        "UCowPaVRBzg8CE6K4CB6LJfw:Arknights Endfield 官方频道,"
        "UCmmgZwsqQRD6PKeo87uq1bA:NIKKE 国际服官方频道"
    )

    # 只有已核对的组织账号标为官方；开发者个人账号保持用户身份。
    official_x_accounts: str = "openai:OpenAI,deepseek_ai:DeepSeek,genshinimpact:原神官方,akendfield:终末地官方,nikke_en:NIKKE 国际服官方"

    # 米游社默认游戏 ID（2 = 原神），管理员看板可按目标覆盖
    miyoushe_default_gids: int = 2

    # 调度器
    scheduler_poll_seconds: float = 30.0
    scheduler_jitter_ratio: float = 0.1
    scheduler_failure_backoff_max: int = 5

    # 平台礼貌间隔（秒）：同平台两次采集的最小间隔
    platform_min_interval_seconds: float = 5.0

    # 每平台单次采集条数上限
    collect_limit: int = 20

    # HTTP collector 公共参数
    http_timeout_seconds: float = 30.0
    http_max_retries: int = 2

    # 邮件发送（通用 SMTP；未配置 host 时验证码只落库，管理端只能查注册码）
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "AniSignal <noreply@anisignal.local>"
    smtp_starttls: bool = True
    smtp_tls_mode: str = ""
    # 全站验证码邮件每小时真实发信上限（防止随机邮箱刷爆发信配额；0 表示不限）
    mail_hourly_limit: int = 100

    # 账号会话有效期（天）与绝对上限（天，防止长期活跃的旧会话无限续期）
    session_days: int = 30
    session_max_days: int = 90

    # AI 层（OpenAI 兼容接口；管理端 site_settings 优先于此处 env）
    ai_base_url: str = ""
    ai_api_key: str = ""
    ai_model: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
