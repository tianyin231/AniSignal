# pyscn Python 代码质量基线报告与分阶段治理规划

- **日期**：2026-11-30
- **状态**：Stage 0 / 1 / 2 / 3 / 4 已全部落地验证（2026-11-30，1,377 项全量后端单测通过；`server/app` 综合分 `82 / 100`，`integrations/` `70 (C) → 89 (B+)`；`admin.py` / `account.py` 按子域拆完，社区模块度 `Q` 升至 `0.3754`，`CC ≥ 40`、`认知 ≥ 100`、`嵌套 ≥ 7`、高耦合类、Type-1 克隆、分层违规与历史循环全部清零）
- **工具版本**：[`ludo-technologies/pyscn`](https://github.com/ludo-technologies/pyscn) `v1.33.2`
- **关联规划**：[`docs/plans/2026-11-27-codebase-consolidation-plan.md`](2026-11-27-codebase-consolidation-plan.md)
- **关联护栏**：[`server/tests/test_architecture.py`](../../server/tests/test_architecture.py)

---

## 第一部分：pyscn 代码质量中文基线报告

### 1. 扫描基准与运行说明

| 扫描范围 | 运行方式 | 文件数 | 函数数 | 类数 | 内部导入解析 | 综合评分 | 评级 |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **`server/app`（主基线）** | 在 `server/` 目录执行 `uvx pyscn@latest analyze app` | **182** | **1,730** | **226** | **1,294 / 1,294（0 未解析）** | **80 / 100** | **B** |
| `server/` 含 `alembic` | 在 `server/` 目录执行 `uvx pyscn@latest analyze .` | 194 | 1,754 | 226 | 100% 解析 | 82 / 100 | B |
| `integrations/` + `deploy/` | 在仓库根执行 `uvx pyscn@latest analyze integrations deploy` | 5 | 90 | 3 | 100% 解析 | **70 / 100** | **C** |

- **代码体量（`server/app`）**：总计 `45,627` 行（有效源码行 SLOC `38,506`｜逻辑行 LLOC `25,052`｜注释 `644` 行 + 文档字符串 `1,210` 行｜空行 `5,267` 行；`tests/` 与 `.venv/` 默认自动跳过）。
- **必须从 `server/` 包根运行的原因**：若在仓库根目录直接执行 `pyscn analyze .`，顶级包 `app.*` 无法解析（会出现 `1280 of 1299 internal imports remain unresolved` 告警），导致依赖深度虚低为 `2`、架构合规虚高为 `100%`、健康分虚高至 `88/100`。以 `server/` 为包根方能反映真实依赖图与分层状态。

---

### 2. 八大维度评分总览（`server/app`）

| 维度 | 中文含义 | 得分 | 关键实测指标 |
| :--- | :--- | :---: | :--- |
| **Complexity** | 环路与认知复杂度 | **75 / 100** | 平均 CC `5.31`｜中位数 CC `3`（13 SLOC）｜平均认知 `7.64`｜最高 CC `116`｜高风险 `147` 个（8.5%） |
| **Dead Code** | 控制流死代码 | **100 / 100** | **0 处问题**（`critical: 0`、`warning: 0`；放宽至 `--min-severity info` 复核仍为 `0` 处） |
| **Duplication** | 代码克隆 / 重复度 | **90 / 100** | 重复源码 `2,525` 行（**5.53%**）｜`104` 克隆组 / `137` 克隆对 / `162` 唯一片段｜平均相似度 `76.7%` |
| **Coupling (CBO)** | 类间耦合度 | **85 / 100** | 226 类｜平均 CBO `1.95`｜最高 `9`｜高耦合仅 `1` 类（`XiaoheiheCollector`）｜中耦合 `39` 类 |
| **Cohesion (LCOM4)** | 类方法内聚度 | **100 / 100** | 218 类｜平均 LCOM4 `1.01`｜最高 `3`｜高风险 `0` 类｜中风险 `1` 类（`Settings`） |
| **Dependencies** | 模块依赖拓扑 | **75 / 100** | 182 模块 / 1,216 边｜**0 顶层循环依赖**｜最大深度 **14 跳（15 节点）**｜平均不稳定性 `0.553` |
| **Architecture** | 架构分层与职责 | **91 / 100** | 合规率 **91.4%**（校验 1,408 条边）｜`89` 条违规（`8` 分层错误 + `76` SRP 警告 + `5` 包内聚警告） |
| **Communities** | 模块社区聚集度 | **52 / 100** | Leiden 算法识别 `12` 社区（5 大业务群）｜模块度 `Q = 0.365`｜桥接模块 `156` 个（风险分 48） |

> **补充交叉视角（`pyscn` vs `test_architecture.py`）**：`pyscn` 仅构建模块顶层导入图，检出 **0 个顶层循环依赖**；而项目自带的 AST 护栏 [`server/tests/test_architecture.py`](../../server/tests/test_architecture.py) 会扫描含函数内延迟导入在内的完整依赖图，当前棘轮白名单 `KNOWN_LEGACY_CYCLES` 仍保留 **4 对历史延迟导入循环**（`bot <-> bot_policy`、`collect <-> queue`、`events <-> fulfillment`、`extract <-> redeem_codes`）。后续治理将两套视角一并纳入收口。

---

### 3. 核心指标明细与热点定位

#### 3.1 复杂度与目录分布

- **作用域分布**：1,730 个作用域中低风险 `1,477`（85.4%）、中风险 `106`（6.1%）、高风险 `147`（8.5%）；`CC ≥ 20` 共 `74` 个，认知复杂度 `≥ 25` 共 `151` 个，源码超 100 行函数 `44` 个，嵌套深度 `≥ 7` 共 `2` 个。
- **高风险集中度**：`app/services` 占 **74.1%**（109 / 147，平均 CC `6.15`，最高 `116`，最深嵌套 `8`），`app/api` 占 **15.6%**（23 个），`app/collectors` 占 6.8%（10 个），其余目录极低。

**热点模块 Top 10（按高风险函数数与最高 CC 排序）**：

| 排名 | 模块 | 总行数 | 函数数 | 平均 CC | 平均认知 | 最高 CC | 高风险数 |
| :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| 1 | [`server/app/services/mcp_tools.py`](../../server/app/services/mcp_tools.py) | 1,492 | 32 | 9.16 | 13.22 | 32 | **9** |
| 2 | [`server/app/api/account.py`](../../server/app/api/account.py) | 1,362 | 43 | 6.02 | 8.91 | 30 | **7** |
| 3 | [`server/app/services/bot_briefs.py`](../../server/app/services/bot_briefs.py) | 766 | 36 | 7.36 | 11.83 | 40 | **6** |
| 4 | [`server/app/services/curation.py`](../../server/app/services/curation.py) | 974 | 25 | 7.32 | 14.20 | 34 | **6** |
| 5 | [`server/app/services/web_parser.py`](../../server/app/services/web_parser.py) | 848 | 24 | 8.75 | 16.96 | 30 | **6** |
| 6 | [`server/app/services/bot.py`](../../server/app/services/bot.py) | 1,138 | 36 | **12.92** | **21.36** | **116** | **5** |
| 7 | [`server/app/api/admin.py`](../../server/app/api/admin.py) | **1,745** | **61** | 5.92 | 7.46 | 41 | **5** |
| 8 | [`server/app/services/fulfillment.py`](../../server/app/services/fulfillment.py) | 754 | 16 | 10.06 | 14.12 | 58 | **4** |
| 9 | [`server/app/services/content_diff.py`](../../server/app/services/content_diff.py) | 802 | 28 | 6.46 | 10.79 | 30 | **4** |
| 10 | [`server/app/services/periodic_reports.py`](../../server/app/services/periodic_reports.py) | 914 | 17 | 9.71 | 16.35 | 26 | **4** |

**复杂度最高函数 Top 12**：

| 排名 | 函数 | 位置 | CC | 认知 | 嵌套 | SLOC |
| :---: | :--- | :--- | :---: | :---: | :---: | :---: |
| 1 | `query_target` | `server/app/services/bot.py:179-437` | **116** | 214 | 4 | 249 |
| 2 | `prepare_delivery` | `server/app/services/bot.py:696-870` | **95** | 158 | 4 | 168 |
| 3 | `_run_collection_unlocked` | `server/app/services/collect.py:371-776` | **92** | **227** | 5 | **374** |
| 4 | `run_bot_notifications` | `server/app/services/bot.py:940-1138` | **63** | 189 | 6 | 192 |
| 5 | `import_news` | `server/app/services/news_import.py:43-265` | **63** | 112 | 3 | 216 |
| 6 | `build_fulfillment_snapshot` | `server/app/services/fulfillment.py:420-581` | **58** | 42 | 2 | 157 |
| 7 | `build_webhook_request` | `server/app/services/webhooks.py:101-403` | **55** | 135 | 4 | 282 |
| 8 | `run_webhook_notifications` | `server/app/services/webhooks.py:551-757` | **49** | 200 | **8** | 191 |
| 9 | `list_contents._build_list_response` | `server/app/api/public.py:286-409` | **44** | 61 | 3 | 118 |
| 10 | `list_stories` | `server/app/services/news_publication.py:103-174` | **42** | 78 | 3 | 70 |
| 11 | `update_target` | `server/app/api/admin.py:560-694` | **41** | 90 | 4 | 131 |
| 12 | `process_delivery` | `server/app/services/notifications.py:613-752` | **41** | 60 | 3 | 133 |

此外，嵌套深度达到 7 层的另一处为 `server/app/services/bot_media.py:116-133` 的 `render_notification_image.download`（Nest=7，CC=7，Cog=26）。

#### 3.2 代码克隆分类与真实有效项

- **Type-1 精确克隆（5 组，100% 真实有效）**：
  1. `app/models/enums.py:65-73` ↔ `app/schemas/content.py:11-21`：`ContentType(StrEnum)` 重复定义（后者已 import `app.models.enums`，可直接复用）。
  2. `app/services/curation.py:925-928` ↔ `app/services/similarity.py:269-272`：`_plain()` 调 `bleach.clean` 剥离 HTML 逻辑完全重复。
  3. `app/services/fulfillment.py:311-318` ↔ `:351-358`：查询 `ContentReview.fulfillment` 提示字典的 SQL 片段重复。
  4. `app/services/webhooks.py:275-283` ↔ `:394-402`：`X-AniSignal-Timestamp` / `X-AniSignal-Signature` HMAC-SHA256 签名块重复。
  5. `app/worker/settings.py:293-300` ↔ `:321-328`：Redis 分布式锁 Lua 释放块重复（连同加锁模板在 Type-2 `#23` 重复）。
- **高价值 Type-2 / Type-4 业务克隆**：
  - `app/services/queue.py:168-245`：`LocalQueue` 内 6 个 `enqueue_*` 方法重复相同的 `SessionLocal` + `create_task` + `_tasks.add/discard` 样板。
  - `app/services/content_diff.py:573-648`：`compute_version_diff` 内 5 处重复的行截断检查与 `hunk_lines.append` 循环。
  - `app/services/webhooks.py:196-208` ↔ `:318-330`：钉钉卡片/消息体在周期报告与常规通知分支内重复拼装。
  - `app/api/account.py:496-505` / `1045-1054` / `1336-1345` & `app/api/reports.py:363-372`：4 处用户归属资源删除校验样板。
  - `app/services/ai.py:564-578` / `654-666` & `app/services/content_brief.py:256-282`：3 处 LLM 调用与 JSON 提取样板。
- **应过滤的框架噪声**：`app/models/*.py` 之间大量 65%–70% 相似度的 Type-4 克隆属于 SQLAlchemy 2 声明式字段样板，不应为了压低数字强行抽象。

#### 3.3 类耦合、内聚、依赖链与架构核查

- **CBO / LCOM4**：仅 `XiaoheiheCollector`（CBO=9）为高耦合类，其余中等耦合多为采集器基建依赖或 ORM 声明；唯一 `LCOM4=3` 的 `Settings` 是标准 `pydantic-settings` 聚合类，属合理设计无需拆分。
- **最长依赖链（14 跳 / 15 节点）**：
  `api.main -> api.reports -> periodic_reports -> webhooks -> instant_notifications -> fulfillment_notifications (或 revision_notifications) -> notifications -> account_limits -> custom_policy -> collectors.base -> schemas.content -> models.enums -> communities -> db -> config`
- **8 条分层违规复核**：
  - **2 条真实跨层依赖**：`app.schemas.api -> app.services.urls`、`app.schemas.api -> app.services.web_parser`（Schema 层直接引用了服务层模块）。
  - **6 条工具命名启发式误判**：`app.collectors.youtube_api`、`app.collectors.web_page`、`app.parsers.web_page` 因文件名含 `_api` / `web_` 被 `pyscn` 默认误分类到 `presentation` 层。
- **Leiden 模块社区（Q = 0.365，5 大业务群）**：
  - `community_5`（46 模块）：公开/管理展示、事件、精选、履约、商品发现、检索、MCP、Webhook
  - `community_3`（44 模块）：全平台采集器与解析器、`collect`、`ingest`、`custom_feeds`、`web_parser`、`api.account`
  - `community_4`（34 模块）：Bot 交互与账号定制策略（`api.bot*`、`services.bot*`、`account_limits`、`custom_policy`）
  - `community_6`（30 模块）：鉴权、邮件/即时通知、周期报告、队列、调度器、数据库基础
  - `community_1`（21 模块）：AI 资讯编辑流、开源看板及被高频引用的 `app.clock`

#### 3.4 `integrations/` 与 `deploy/` 独立扫描（70 / 100 · C 级）

- 核心扣分项是 [`integrations/astrbot_plugin_anisignal/main.py`](../../integrations/astrbot_plugin_anisignal/main.py) 的 `AniSignalPlugin`（840 行，**CBO = 15**，使耦合维度仅得 `15/100`）；
- 次要热点为 [`integrations/astrbot_plugin_anisignal/configuration.py`](../../integrations/astrbot_plugin_anisignal/configuration.py) 的 `_coerce_field`（CC=27，认知=57，嵌套=5）与 `main.py` 的 `send_brief_message`（CC=12，认知=36）；
- `deploy/napcat/napcat-oom-guard.py` 紧凑干净（CC=10，0 死代码，0 克隆）。

---

## 第二部分：分阶段渐进式治理路线图

### 总体治理原则（延续 `2026-11-27` 收束铁律）

1. **先去噪建准绳，再动业务代码**：先补齐 `pyscn` 配置文件消除 6 条命名误报，避免被假告警误导；同步坚持 `test_architecture.py` 的分层与循环棘轮，保证每次改动都可量化复测。
2. **绝不为分数“换壳增行”**：不拆 `Settings`（LCOM4=3 属合理配置类）、不强行合并 ORM 声明式字段、不为凑指标把清晰代码拆成碎片薄壳。
3. **小步提交、每步绿灯**：每个阶段拆成独立小 PR/提交，每次改动后必跑后端全量单测 `uv run --directory server pytest -q` 与 `pyscn` 复扫对照指标变化，不破坏既有 HTTP/MCP 契约与存量数据库数据。

---

### Stage 0｜建立准确度量基线与门禁配置 ✅ 已落地（2026-11-30）

**目标**：让 `pyscn` 的输出与 AniSignal 真实架构边界对齐，后续每一阶段改造都能拿到不失真的前后对比分数。

**具体步骤**：
1. 在 `server/` 下新增 `server/.pyscn.toml`（或在项目文档/CI 中固化命令）：
   - 显式声明 `project_root = "."`（确保在 `server/` 目录运行时零告警、100% 解析内部导入）。
   - 显式配置分层规则：将 `app.api.*` 映射为 `presentation`、`app.services.*` 与 `app.worker.*` / `app.scheduler.*` 映射为 `application`、`app.models.*` 与 `app.schemas.*` 映射为 `domain`、`app.collectors.*` / `app.parsers.*` / `app.db` / `app.config` / `app.clock` 映射为 `infrastructure`，彻底消除 `youtube_api` 与 `web_page` 的 6 条命名启发式误报。
2. 记录 Stage 0 校准后的基线得分，作为后续 Stage 1–4 的验收基准。

**预期效果**：消除 6 条虚假 `error` 级分层违规，架构报告只保留真正需要治理的 `app.schemas.api -> app.services.*` 等问题。

---

### Stage 1｜低成本速赢：清理全部精确克隆与最深嵌套 ✅ 已落地（2026-11-30）

> **实测落地效果（`server/app`）**：有效源码净减 **-51 行**（`38,506 → 38,455 SLOC`），Type-1 精确克隆 **`5 → 0`**（清零），克隆组 **`104 → 95`**，源码重复率 **`5.53% → 5.00%`**（-246 重复行），全仓最大嵌套深度 **`8 → 6`**（`≥7` 层深嵌套函数 `2 → 0` 清零；`run_webhook_notifications` CC `49 → 11`、认知 `200 → 15`、嵌套 `8 → 2`；`bot_media.download` 嵌套 `7 → 3`），架构合规率 **`91% → 94%`**（6 条命名误报清零）。

**目标**：不动模块对外接口，集中清理 5 组 Type-1 精确克隆、2 组最直观的内部样板重复与 2 处嵌套 `≥7` 层的函数，快速收获代码减重与可读性提升。

**具体步骤**：
1. **清理全部 5 组 Type-1 精确克隆**：
   - `server/app/schemas/content.py:11-21`：删除重复定义的 `ContentType(StrEnum)`，改为 `from app.models.enums import ContentType, Identity, Platform`（`# noqa: F401` 重导出以保持外部导入兼容）。
   - `server/app/services/html.py`：新增 `strip_html_plain(value: str) -> str`，让 `curation.py:925` 与 `similarity.py:269` 共用。
   - `server/app/services/fulfillment.py:311-358`：提取 `_load_fulfillment_hints(session, raw_ids)`，供单商品与批量列表加载共用。
   - `server/app/services/webhooks.py:275-283` & `:394-402`：提取 `_apply_webhook_signature(headers, raw_bytes, secret, ts)`。
   - `server/app/worker/settings.py:276-328`：提取异步上下文管理器 `_redis_task_lock(redis, key, ttl)`，统一收口早报与周期报告两个任务的 Redis 分布式锁获取与 Lua 释放。
2. **收口 2 组高收益内部样板克隆**：
   - `server/app/services/queue.py:168-245`：在 `LocalQueue` 中抽出 `_spawn_session_job(self, prefix: str, ref: object, fn)`，将 6 个 `enqueue_*` 方法从 ~75 行压减至 ~25 行。
   - `server/app/services/content_diff.py:552-659`：在 `compute_version_diff` 中提取内部助手 `emit_line(op, old_no, new_no, text, segments=None)`，消除 5 处重复循环（同步将函数认知复杂度从 `83` 降至 `<30`）。
3. **压平全仓仅有的 2 处 `≥7` 层深嵌套**：
   - `server/app/services/webhooks.py:551-757`（`run_webhook_notifications`，Nest=8，Cog=200）：将内层单用户 / 单 Webhook 处理提取为 `_process_user_webhooks()` 与 `_dispatch_single_webhook()`，循环体改用提前 `continue` 早退，嵌套压至 `≤4` 层。
   - `server/app/services/bot_media.py:116-133`（`render_notification_image.download`，Nest=7）：改用早退守卫与独立图片字节校验函数，嵌套压至 `≤3` 层。

**验证闭环**：
- `uv run --directory server pytest -q`（重点覆盖 `test_architecture.py`、`test_content_diff.py`、`test_webcal_rss_webhooks.py`、`test_local_queue.py`、`test_fulfillment_*.py`）
- `pyscn` 复扫确认：Type-1 克隆降至 **0 组**，全仓最大嵌套深度从 `8` 降至 **`≤6`**，代码重复率降至 `<4.8%`。

---

### Stage 2｜切断长依赖链、修复真实跨层依赖与 4 对历史循环 ✅ 已落地（2026-11-30）

> **实测落地效果（`server/app`）**：`pyscn` 分层违规 **`8 → 0`（100% 分层合规）**，`test_architecture.py` 中 `schemas` 层收紧为全面禁止依赖 `api`/`services`，`KNOWN_LEGACY_CYCLES` 历史延迟导入循环 **`4 → 0` 清零**（提取 `app/schemas/validators.py`、`app/services/ai_jobs.py`、`app/services/bot_push.py`，下沉 `CollectorError`/`CollectorDeferred` 至 `collect_errors.py`、`DEFAULT_COMMUNITY` 至 `models/base.py`、`json_fingerprint` 至 `schemas/ids.py`、`refresh_content_fulfillment` 归位至 `events.py`，`reserve_delivery` 改为依赖注入回调），最大依赖深度 **`14 → 11`**，`Dependencies` 得分 **`75 → 80`**。

**目标**：从根源改善 `Dependencies`（75 → 88+）、`Architecture`（消除剩余 2 条真实跨层错误）与 `Communities`（52 → 65+），同时清零 `test_architecture.py` 中的 `KNOWN_LEGACY_CYCLES` 历史债。

**具体步骤**：
1. **斩断 14 跳最长依赖链（核心高杠杆点）**：
   - **断开 `custom_policy -> collectors.base`**：将 `CollectorError` 与 `CollectorDeferred` 下沉到现有零依赖纯叶模块 [`server/app/services/collect_errors.py`](../../server/app/services/collect_errors.py)（并在 `app/collectors/base.py` 保留重导出兼容）；或将 `claim_collection_budget` / `record_collection_requests` 从 `custom_policy.py` 拆出至 `collection_budget.py`，使配额查询链路（`notifications -> account_limits -> custom_policy`）不再牵连采集器层。
   - **消除中层服务对 `app.models.__init__` 聚合入口的整包导入**：将 `custom_policy.py`、`account_limits.py` 等高扇入链路节点中的 `from app.models import ...` 改为精准子模块导入（如 `from app.models.custom_feed import ...`、`from app.models.setting import SiteSetting`），避免一次性拉起 21 个模型文件。
2. **修复 2 条真实跨层依赖（`app.schemas.api -> app.services.*`）**：
   - 将纯函数 URL 校验（`safe_link`、`safe_media_url`、`safe_link_list` 等无 DB/IO 依赖部分）与网页监控配置规范化纯函数（`normalize_web_config`）下沉至底层无状态原语模块（如 `app/schemas/validators.py` 或 `app/utils/`），并在原 `app/services/urls.py` / `app/services/web_parser.py` 重导出保持兼容。
   - 完成后同步收紧 `server/tests/test_architecture.py` 中 `schemas` 层的允许规则，防止未来再出现 `schemas -> services` 反向依赖。
3. **逐一消除 `KNOWN_LEGACY_CYCLES` 中的 4 对历史延迟导入循环**（每消一对立即从 `test_architecture.py` 移除并触发棘轮验收）：
   - `extract <-> redeem_codes`：将 `redeem_codes.py:487` 调用的 `_push_to_targets` 下沉至公共通知分发辅助（或由调用方编排）。
   - `bot <-> bot_policy`：将 `prepare_delivery` 拆出至独立模块 `bot_delivery.py`（或改为回调注入），使 `bot_policy.py:51` 不再回指 `bot.py`。
   - `events <-> fulfillment`：梳理 `fulfillment.py:745` 反向调用 `events._aggregate_product` 的入口（多为单商品刷新入口），将编排层上提到独立协调函数或 `events.py` 侧。
   - `collect <-> queue`：`LocalQueue.enqueue_collect` 不直接硬编码 `from app.services.collect import run_collection`，改为在 `app/local.py` 启动装配时注入采集执行回调。

**验证闭环**：
- `uv run --directory server pytest -q`（`test_architecture.py` 棘轮清单逐步清零）
- `pyscn` 复扫确认：最大依赖深度由 `14` 降至 **`≤9`**，真实分层违规归零（合规率升至 `>95%`）。

---

### Stage 3｜拆分前 5 大超高复杂度核心业务函数 ✅ 已落地（2026-11-30）

> **实测落地效果（`server/app`，1,377 项全量单测绿灯）**：全仓 **`CC ≥ 50` 函数 `7 → 0` 清零**、**`认知 ≥ 100` 函数 `7 → 0` 清零**，全仓最高 CC **`116 → 44`**（-62.1%）、最高认知复杂度 **`227 → 90`**（-60.4%）、平均 CC `5.31 → 5.16`、平均认知 `7.64 → 7.14`，超 100 行函数 **`44 → 36`**（最长函数 `374 → 246` SLOC），代码重复率进一步降至 **`4.79%`**（克隆组 `104 → 92`；`webhooks.py` 单文件健康分 **95 / 100 A 级**、重复率 **`0.0%`**）。
>
> 各目标函数改造前后对比：
> - `bot.py::query_target`：CC `116 → 9`、认知 `214 → 10`、嵌套 `4 → 1`、SLOC `249 → 25`
> - `bot.py::prepare_delivery`：CC `95 → 37`、认知 `158 → 59`、SLOC `168 → 77`
> - `bot.py::run_bot_notifications`：CC `63 → 9`、认知 `189 → 18`、嵌套 `6 → 2`、SLOC `192 → 42`
> - `webhooks.py::build_webhook_request`：CC `55 → 11`、认知 `135 → 20`、嵌套 `4 → 2`、SLOC `282 → 42`
> - `collect.py::_run_collection_unlocked`：CC `92 → 7`、认知 `227 → 13`、嵌套 `5 → 3`、SLOC `374 → 99`
> - `news_import.py::import_news`：CC `63 → 14`、认知 `112 → 9`、嵌套 `3 → 2`、SLOC `216 → 55`
> - `fulfillment.py::build_fulfillment_snapshot`：CC `58 → 22`、认知 `42 → 8`、SLOC `157 → 31`
>
> *说明*：Stage 0 引入 `server/.pyscn.toml` 后开启了 `community_layer_alignment` 扣分项（`Communities` 由 `52 → 37`，校准后基线综合分为 `79`），经 Stage 1–3 治理后综合分回升至 `80 / 100 (B)`；`Complexity` 维度分仍停在 `75` 是因为 `pyscn` 按全仓达到 `CC ≥ 20` 或 `认知 ≥ 25` 的函数总数分档（当前 `148` 个，分散于其余数十个业务模块），但极端超高复杂度热点已全部消除。

**目标**：直接攻坚复杂度最极端的 5 个业务模块（7 个 `CC ≥ 50` 核心函数，CC `55–116`，认知复杂度 `112–227`），显著降低后续业务迭代改出 Bug 的概率。

**按投入产出比排序的拆分顺序**：

1. **优先 #1：`server/app/services/bot.py` 三大巨型函数**（单文件包揽全仓 CC 第 1、2、4 名）
   - `query_target`（CC=116，249 SLOC）：源码已是清晰的 6 路 `if/elif tool == ...` 分发（`trending`、`calendar`、`codes`、`products`、`revisions`、默认摘要），按策略模式拆分为 6 个独立处理器函数 + `_QUERY_HANDLERS: dict[str, QueryHandler]` 映射表，主函数收束至 ~25 行、CC `<10`。
   - `prepare_delivery`（CC=95，168 SLOC）：按两阶段拆为 `_check_delivery_eligibility()`（开关、时效、日程失效判定，返回 `reason | None`）与 `_refresh_delivery_brief()`（按 `kind` 刷新内容/去重检查）。
   - `run_bot_notifications`（CC=63，192 SLOC）：将 `for target_id in ids:` 内 187 行循环体提取为 `_run_single_bot_target(session, target_id, ...)`，并把频道/私聊投递分支独立成辅助函数。
2. **优先 #2：`server/app/services/webhooks.py` `build_webhook_request`（CC=55，282 SLOC）**
   - 拆出 `_build_periodic_report_webhook()` 与各渠道独立构造器表 `_WEBHOOK_BUILDERS`（`bark`、`feishu`、`dingtalk`、`wecom`、`discord`、`ntfy`、`generic`），同步彻底消除钉钉渠道在周期报告与常规推送间的 Type-2 重复（组 `#36`）。
3. **优先 #3：`server/app/services/collect.py` `_run_collection_unlocked`（CC=92，认知=227，374 SLOC，全仓最长函数）**
   - 按采集生命周期拆分为 5 个语义清晰的阶段函数：
     - `_prepare_collect_run()`（加载目标、周边官号身份校准、创建 `CollectRun`）
     - `_execute_collector_fetch()`（平台退避、预算占用、调用采集器与异常映射）
     - `_ingest_and_filter_items()`（相关性过滤与幂等入库）
     - `_run_post_ingest_hooks()`（事件归并、AI 评审/简报入队、即时通知触发）
     - `_finalize_collect_run()`（统计写回、退避时间更新与日志落盘）
4. **优先 #4：`server/app/services/news_import.py` `import_news`（CC=63，216 SLOC）与 `fulfillment.py` `build_fulfillment_snapshot`（CC=58，157 SLOC）**
   - `import_news`：按导入表顺序拆为 `_import_sources`、`_import_articles`、`_import_facts_and_stories`、`_import_reports` 四个阶段函数。
   - `build_fulfillment_snapshot`：按三个独立维度拆为 `_build_official_axis`、`_build_consumer_axis`、`_build_quality_axis`。

**验证闭环**：
- 每拆分一个文件即运行对应核心单测组（`test_bot_*.py`、`test_webcal_rss_webhooks.py`、`test_collect_*.py`、`test_news_*.py`、`test_fulfillment_*.py`）+ 全量 `pytest -q`。
- 单个模块复扫：`uvx pyscn@latest analyze app/services/bot.py` 确认最高 CC 降至 `<25`。

---

### Stage 4｜高杠杆专项治理、AstrBot 插件解耦与巨型路由按子域拆分 ✅ 已落地（2026-11-30）

> **实测落地效果（1,377 项全量后端单测绿灯）**：
> - **`server/app`（190 文件）**：综合健康分 **`80 → 82 / 100 (B)`**；`Duplication` **`90 → 95 / 100`**（重复率 `4.79% → 4.02%`，克隆组 `92 → 82`）；`Dependencies` **`80 → 85 / 100`**（`enums -> communities` 链尾切断且纳入 `test_architecture.py` 纯叶护栏，最大深度 `11 → 10`）；全仓高耦合类 **`1 → 0` 清零**（`XiaoheiheCollector` 减耦，平均 CBO `1.96 → 1.93`）；**`CC ≥ 40` 函数 `5 → 0` 清零**，全仓最高 CC **`44 → 38`**、最高认知 **`90 → 83`**、平均 CC **`5.16 → 4.97`**、平均认知 **`7.14 → 6.66`**、高风险函数 **`148 → 126`**（-22 个）、超 100 行函数 **`36 → 24`**（最长函数 `246 → 209` SLOC）。
> - **巨型路由拆分成效**：`admin.py`（`1,766 → 460` 行，跨社区出边 `28 → 10`）拆出 `admin_targets.py`、`admin_events.py`、`admin_products.py`；`account.py`（`1,358 → 588` 行，跨社区出边 `17 → 9`）拆出 `account_custom_feeds.py`、`account_webhooks.py`。拆分后 5 个子路由自动归位至各自所属业务社区，社区模块度 `Q` 从 **`0.3657` 升至 `0.3754`**，宏观社区图跨社区边从 **`30` 降至 `20`（-33%）**，全部 `app/api/*.py` 模块退出热点榜前 8。
> - **`integrations/` + `deploy/`**：综合健康分 **`70 / 100 (C) → 89 / 100 (B+)`**（**+19 分**）；`Coupling (CBO)` **`15 → 100 / 100`**（`AniSignalPlugin` 耦合度清零，平均 CBO `5.00 → 1.00`）；`Duplication` **`95 → 100 / 100`**（`1.39%`）；`Complexity` **`75 → 80 / 100`**（平均 CC `5.28 → 4.48`，高风险函数 **`2 → 0` 清零**）。

**已完成落地项**：
1. **断尾与减耦**：将 `COMMUNITY_LABELS` 归位至 `app.communities`（`app.models.enums` 成为零依赖纯叶模块），并将 `XiaoheiheCollector` 冷却/响应解析/RSS 回退提取为模块级辅助函数。
2. **收口剩余高价值业务克隆**：统一 `app/api/deps.py` 的 `delete_owned_record`（合并 `account.py` / `reports.py` 4 处删除校验）、收口 `worker/settings.py` 6 处 Redis 分布式锁与 3 处可重试任务、提取 `ai.py::run_tracked_chat` 与 `redeem_codes.py::persist_and_notify_redeem_code`，并合并 `collect.py::filter_relevant` 重复分支。
3. **压缩热点函数与核心模块**：拆解 `public.py`、`news_publication.py`、`notifications.py`、`bot_briefs.py`、`admin.py` 的全部 `CC ≥ 40` 函数，并集中压降 `mcp_tools.py`、`curation.py`、`web_parser.py`、`account.py` 高风险函数。
4. **AstrBot 插件解耦**：将 `integrations/astrbot_plugin_anisignal/configuration.py` `_coerce_field` 改为表驱动类型校验器；将 `main.py` 中的 HTTP 请求、卡片/消息链构建、时间/任务生命周期提取为模块级纯辅助，显著降低 `AniSignalPlugin` 类耦合度。
5. **巨型路由按业务子域拆分**：按既有的 `admin_*.py` / `account_*.py` 规范拆出 `admin_targets.py`、`admin_events.py`、`admin_products.py` 与 `account_custom_feeds.py`、`account_webhooks.py` 并统一挂载于 `app/api/main.py`，同时改用精准模型子模块导入，所有 HTTP 路径与契约 100% 保持不变。

---

### 阶段目标与实际收益总览

| 阶段 | 状态 | 核心聚焦 | 实测 `pyscn` 改善（`server/app` 与 `integrations/`） |
| :--- | :---: | :--- | :--- |
| **Stage 0** | ✅ 已完成 | `server/.pyscn.toml` 分层校准 | 清除 6 条命名误报，架构合规 `91.4% → 93.5%`，建立真实基线 |
| **Stage 1** | ✅ 已完成 | 5 组 Type-1 克隆 + `queue`/`content_diff` + 压平 7–8 层嵌套 | Type-1 克隆 `5 → 0`，最大嵌套 `8 → 6`（`≥7` 清零），重复率 `5.53% → 5.00%` |
| **Stage 2** | ✅ 已完成 | 断 14 跳长链 + 2 条真实跨层 + 4 对历史延迟导入循环 | 最大依赖深度 `14 → 11`（`Dependencies` `75 → 80`），分层违规 `8 → 0`（合规 `94.2%`），`KNOWN_LEGACY_CYCLES` `4 → 0` 清零 |
| **Stage 3** | ✅ 已完成 | 拆分 `bot` / `webhooks` / `collect` / `news_import` / `fulfillment` 巨函数 | 最高 CC `116 → 44`，最高认知 `227 → 90`，`CC ≥ 50` 与 `认知 ≥ 100` 双清零，重复率降至 `4.79%`（克隆组 `104 → 92`） |
| **Stage 4** | ✅ 全部完成 | `enums` 断尾、`Xiaoheihe` 减耦、业务克隆、热点前 5、AstrBot 解耦与巨型路由拆分 | `server/app` 综合分 **`82`**（`Duplication 95`、`Dependencies 85`、`高耦合 0`、`CC ≥ 40` 清零、最高 CC **`38`**、平均 CC **`4.97`**、高风险 **`126`**、模块度 `Q` **`0.3754`**）；`integrations/` **`70 (C) → 89 (B+)`**（`CBO 15 → 100`） |
