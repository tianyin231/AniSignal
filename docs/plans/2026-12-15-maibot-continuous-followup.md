# MaiBot 插件：默认关闭「融入日常聊天」时的短时连续追问备忘

> 状态：已于 2026-12-15 实现并补齐 6 项边界单测。
> 适用场景：会话保持 `interaction.prefer_anisignal = false`（默认关闭，不自动融入日常闲聊），但用户刚主动调用过 AniSignal，随后在同一会话内短时间连续 `@机器人` 追问其他分区或细节（未点击 QQ「引用回复」，也未再次输入 `AniSignal`）。

## 现象与背景（2026-12-15 实测）

1. 用户先通过显式提及 `AniSignal` 或引用 AniSignal 消息触发过一次查询并完成原生推送直发（例如 `00:15:41` 发出碧蓝航线动态）。
2. 紧接着 28 秒后（`00:16:10`），同一发言人直接 `@机器人 崩铁的呢` / `@机器人 原神的呢`（未引用、未再写 `AniSignal`）。
3. 在 `prefer_anisignal = false` 下，由于上一轮已通过 `wait`/`reply` 结束且新消息既不匹配 `_ANISIGNAL_REQUEST` 也无 `quote` 属性，[plugin.py](../../integrations/maibot_plugin_anisignal/plugin.py) 的 `hook_planner_before_request` 会将 `anisignal_*` 工具全部隐藏，导致 Planner `tool_search` 失败。

## 后续建议实现方案（轻量、可控、零副作用）

1. **只读会话级短时粘滞窗口（仅针对同一发言人）**：
   - 在 `AniSignalPlugin` 维护轻量内存映射 `_recent_anisignal_turns: dict[tuple[str, str], float]`（键为 `(stream_id, actor_id)`，值为最近一次 `anisignal_query` / `anisignal_expand` 成功执行的 `time.monotonic()` 时间戳，并限制总条目上限如 `2048` 防内存增长）。
   - 仅当 **同时满足以下条件** 时，`_requested_in_planner` 返回 `{"kind": "continuous_followup"}`（只读模式，仅开放 `anisignal_query` 与 `anisignal_expand`，绝不开放 `subscription`/`reminder`/`push`）：
     - 当前待处理消息未命中 `_ANISIGNAL_DECLINED`（用户说「别用 AniSignal」立即失效并清除该发言人的窗口）；
     - 距离该 `(stream_id, actor_id)` 最近一次成功调用 AniSignal 不超过 `120` 秒（可配置常量 `FOLLOWUP_WINDOW_SECONDS = 120`）；
     - 该条入站消息在 `hook_track_activity` 中明确 `@` 了当前机器人（`addressed is True`），避免旁人或普通闲聊误触发；
     - 窗口内同一会话自上次 AniSignal 工具返回后插入的其他消息不超过 3 条（避免话题早已切走后误带出工具）。
2. **提示词与缓存策略**：
   - 仅在命中 `continuous_followup` 时注入一条简短规则：「用户刚在 2 分钟内使用过 AniSignal 并继续 @ 你追问；若仍属于游戏/AI 情报查询可直接调用 `anisignal_query`/`anisignal_expand`，若已切换普通闲聊则忽略 AniSignal 工具。」
   - 不额外拉取 `/context`，保持低延迟。
3. **测试验收点（写入 `server/tests/test_maibot_plugin.py`）**：
   - `prefer_anisignal=False` 下，用户 A 刚查完碧蓝 30 秒内再次 `@机器人 崩铁的呢` → 自动开放只读 `anisignal_query` / `anisignal_expand`；
   - 同一时间内用户 B 普通发言或用户 A 未 `@` 机器人闲聊 → 不触发；
   - 超过 120 秒、或用户说「别用 AniSignal」、或中间穿插 ≥4 条其他话题消息 → 自动失效，恢复隐藏全部 `anisignal_*` 工具。
