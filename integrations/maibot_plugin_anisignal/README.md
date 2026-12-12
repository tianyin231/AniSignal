# AniSignal 情报助手（MaiBot 插件）

在 MaiBot 1.4.4 及以上的 1.4 版本（`maibot-plugin-sdk 2.20+`）中订阅二游、AI 与定制监控资讯，查询每日早报、周边履约进展、活动日历、兑换码与官方原文修订，并向指定群聊或私聊推送图文与早报卡片。

资讯由 [AniSignal](https://github.com/tianyin231/AniSignal) 服务采集与调度，插件负责会话发现、配置同步、查询工具注入、人格开场润色与可靠投递；日常人格与聊天模型继续由 MaiBot 管理。

## 安装方式

从[独立仓库的发布页](https://github.com/tianyin231/MaiBot_Plugin_AniSignal/releases/latest)下载插件压缩包，解压后将插件目录放入目标 Bot 的 `plugins/` 目录。确认 `_manifest.json` 和 `plugin.py` 位于插件目录根部，再重载插件或重启 MaiBot。主仓库中的开发目录是 `integrations/maibot_plugin_anisignal`。

- MaiBot 从 1.4.4 起按声明过滤模型传给工具的参数，插件据此使用宿主提供的会话和发言人身份。
- 插件依赖 `aiohttp` 和 `Pillow`。自建环境可使用插件目录里的 `requirements.txt` 安装。
- PNG 卡片需要 MaiBot 运行环境有可用的中文字体。可在设置页填写中文字体路径。缺少字体时自动切换为文字正文。

## 快速接入

1. 登录 AniSignal 站点，在「账号中心 → 机器人接入」（或管理端 `/admin/bot`）为每个 MaiBot 实例单独生成 Bot Token。Token 对应一个接入实例及其推送队列，请为 AstrBot 和 DSH 分别签发。
2. 打开 MaiBot WebUI，进入侧边栏 **插件扩展 → AniSignal 情报设置**：
   - 在「连接与账号」中填入 AniSignal 的最终服务地址与 Bot Token，点击 **保存并同步**。
   - 在左侧 **已发现的 MaiBot 会话** 列表中点击目标 QQ 群聊或私聊旁的 **添加**（或在目标群聊发送 `/情报会话` 获取完整 UMO，形如 `maibot_qq:GroupMessage:<群号>`）。
   - 按需配置「订阅来源」「自动通知」「回复与模板」「问答权限」，点击 **保存并同步**。
3. 发送 `/情报会话`、`/情报帮助` 或 `/早报` 检查接入。

也可在 MaiBot 的插件原生配置页填写连接设置，对应 `config.toml` 的 `[connection]`。会话明细与模板保存在 MaiBot 为此插件分配的 `data/plugins/tianyin231.anisignal/settings.json` 中。POSIX 系统上的文件权限为 `0600`。

## 常用命令

| 命令 | 用途与前提 |
| --- | --- |
| `/情报会话` | 查看账号绑定状态、同步情况、当前会话 UMO 与你的管理标识 |
| `/情报帮助` 或 `/帮助` | 按当前会话开放的功能列出可用命令与状态 |
| `/早报` | 查询近 24 小时速报（需要 `digest` 工具） |
| `/情报资讯 [关键词]` 或 `/资讯 关键词` | 查询近 7 日资讯（需要 `news` 工具；`/资讯` 无参数留给其他资讯插件避免冲突） |
| `/商品 [关键词]` | 查询商品资料、官方说明与履约证据（需要 `products` 工具） |
| `/修订 [关键词]` | 查询近期官方公告修订（抓暗改，需要 `revisions` 工具） |
| `/展开 2` / `AniSignal 第2条展开` | 按最近一次 AniSignal 清单的第 1～3 条展开完整来源快照 |
| `/情报订阅` | 查看当前会话的订阅设置 |
| `/我的提醒` | 查看自己在当前会话创建的定时提醒 |
| `/聊点什么` | 用今日资讯按当前人格发起话题（需开启互动与 `digest`） |
| `/情报挑战` | 根据今日资讯出三选一趣味题（需开启互动与 `digest`） |

## 群聊自然语言查询与主动推送

MaiBot 1.4.10 的群聊工具上下文缺少真实发言人。请在使用该版本的 MaiBot 源码或容器工作目录，先校验再应用 [群聊兼容补丁](compat/maibot-1.4.10-group-actor.patch)，随后重启 MaiBot。升级宿主时请重新核对适用版本。

~~~sh
patch --dry-run --fuzz=0 -p1 < /path/to/maibot-1.4.10-group-actor.patch
patch --fuzz=0 -p1 < /path/to/maibot-1.4.10-group-actor.patch
~~~

- 普通资讯问题沿用 MaiBot 的联网搜索。需要查 AniSignal 时，可 @ 机器人问「用 AniSignal 查过去一周鸣潮的维护或补偿公告，汇总并附上来源」。会话开启「资讯查询」后，可综合检索已订阅的游戏、AI 快讯、商品履约和定制监控资料，返回匹配总数与可分页的来源。日期范围以北京时间为准，默认近 7 天，单次最多 31 天。
- 要求汇总时，AniSignal 对匹配资料计数、去重并选取最多 12 条代表资料。MaiBot 在固定输入预算内调用一次模型，标明总命中数、汇总依据和原文出处。完整结果可按原条件分页查看。
- 主动推送默认关闭。连接支持该功能的 AniSignal 后，在目标群的「问答权限」开启「允许授权管理者 @ 机器人向本群主动推送」，填写群管理用户标识并保存同步。可用「/情报会话」查看发言人的平台标识。
- 获授权的成员可以 @ 机器人说「用 AniSignal 查过去一周鸣潮的维护或补偿公告，汇总后发到本群」。主动推送使用该群的订阅来源和接入账号的发送额度。每条请求只入队一次，领取前重新检索当前可见资料。

## 注册的 Maisaka 工具

用户指定 AniSignal 来源时，插件按会话权限提供查询、订阅和推送工具。已启用的会话会同时提供当前北京时间与近期 5 条已发通知索引。

- `anisignal_query`：`search` 按条件综合检索，`digest`、`news`、`trending`、`calendar`、`codes`、`products`、`revisions` 用于专项查询。
- `anisignal_push`：按原消息校验群管理权限与发送意图，将所请求的资料或汇总排入当前群的投递队列。
- `anisignal_expand`：按原播报或查询清单编号（1～3）展开详情，不重排编号。
- `anisignal_subscription`：查看或口述修改当前会话订阅（群聊需开启聊天管理并匹配 `manager_ids`）。
- `anisignal_reminder`：在当前会话创建、列出或取消本人的定时提醒。
- 会话状态可用 `/情报会话` 查询，包含会话标识、发言人标识和同步状态。

## 开源许可

与 AniSignal 主仓库一致，采用 `AGPL-3.0-or-later` 协议发布。
