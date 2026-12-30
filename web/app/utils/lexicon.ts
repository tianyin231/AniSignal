/**
 * AniSignal 全站术语与展示标签的单一真相源（Single Source of Truth）。
 * 遵循 docs/ui-copy-guidelines.md：克制、准确、无歧义的书面产品语；中英数字间保留半角空格。
 */

export type PlatformKey =
  | 'bilibili'
  | 'weibo'
  | 'x'
  | 'youtube'
  | 'web'
  | 'web_page'
  | 'github'
  | 'kuro'
  | 'miyoushe'
  | 'kuro_cn'
  | 'kuro_global'
  | 'rss'
  | 'game_official'
  | 'xiaoheihe'
  | 'steam'
  | 'vndb'

export interface PlatformInfo {
  label: string
  short: string
  badge: string
  region: string
}

export const PLATFORM_META: Record<PlatformKey, PlatformInfo> = {
  bilibili: { label: 'B 站', short: 'B', badge: 'bg-pink-500', region: '国内' },
  weibo: { label: '微博', short: '博', badge: 'bg-red-600', region: '国内' },
  x: { label: 'X', short: 'X', badge: 'bg-zinc-900 dark:bg-zinc-700', region: '海外' },
  rss: { label: 'RSS 订阅', short: 'RSS', badge: 'bg-teal-700', region: '通用' },
  web_page: { label: '网页监测', short: '页', badge: 'bg-cyan-600', region: '通用' },
  github: { label: 'GitHub', short: 'GH', badge: 'bg-zinc-900 dark:bg-zinc-700', region: '海外' },
  youtube: { label: 'YouTube', short: 'YT', badge: 'bg-red-500', region: '海外' },
  game_official: { label: '游戏官网', short: '官', badge: 'bg-emerald-600', region: '官方' },
  web: { label: '官网', short: '网', badge: 'bg-sky-600', region: '通用' },
  kuro: { label: '库街区', short: '库', badge: 'bg-teal-600', region: '国内' },
  miyoushe: { label: '米游社', short: '米', badge: 'bg-sky-500', region: '国内' },
  xiaoheihe: { label: '小黑盒', short: '盒', badge: 'bg-zinc-800 dark:bg-zinc-700', region: '国内' },
  kuro_cn: { label: '库街区·国服', short: '库', badge: 'bg-sky-600', region: '国服' },
  kuro_global: { label: '库街区·国际服', short: '际', badge: 'bg-cyan-600', region: '国际服' },
  steam: { label: 'Steam', short: 'S', badge: 'bg-slate-800 dark:bg-slate-600', region: '国际服' },
  vndb: { label: 'VNDB', short: 'VN', badge: 'bg-indigo-600', region: '海外' },
}

export function platformInfo(platform: string): PlatformInfo {
  return PLATFORM_META[platform as PlatformKey] ?? {
    label: platform,
    short: platform.slice(0, 1).toUpperCase() || '?',
    badge: 'bg-slate-500',
    region: '通用',
  }
}

export function platformLabel(platform: string): string {
  return PLATFORM_META[platform as PlatformKey]?.label ?? platform
}

export function platformRegion(platform: string): string {
  return PLATFORM_META[platform as PlatformKey]?.region ?? '通用'
}

/** 管理端采集目标平台有序映射 */
const ADMIN_PLATFORM_ORDER: PlatformKey[] = [
  'game_official',
  'rss',
  'web_page',
  'github',
  'bilibili',
  'miyoushe',
  'xiaoheihe',
  'kuro_cn',
  'kuro_global',
  'steam',
  'vndb',
  'youtube',
  'x',
]

export const ADMIN_PLATFORM_LABELS: Record<string, string> = Object.fromEntries(
  ADMIN_PLATFORM_ORDER.map(key => [key, PLATFORM_META[key].label]),
)

export const TARGET_TYPE_LABELS: Record<string, string> = {
  feed: 'RSS 订阅',
  page_watch: '单页变更',
  list_watch: '列表更新',
  releases: '版本发布',
  trending: '趋势榜单',
  keyword_search: '关键词搜索',
  account_videos: '账号视频',
  account_dynamics: '账号动态',
  notices: '官方公告',
  channel_rss: '频道 RSS',
}

export const CONTENT_TYPE_LABELS: Record<string, string> = {
  video: '视频',
  dynamic: '动态',
  post: '帖子',
  notice: '公告',
  rss_item: 'RSS 订阅',
  web_page: '网页监测',
  release: '版本发布',
  repo: '开源项目',
}

export const TIER_META = {
  core: {
    label: '全部收录',
    desc: '全量入库，不经标题必含词与热度过滤',
  },
  general: {
    label: '条件筛选',
    desc: '按标题必含词与热度门槛筛选入库',
  },
  none: {
    label: '无匹配',
    desc: '',
  },
} as const

export type TierKey = keyof typeof TIER_META

export function tierLabel(tier: string): string {
  return TIER_META[tier as TierKey]?.label ?? tier
}

export type MonitorGroupKey = 'web' | 'code' | 'media' | 'game'

export interface MonitorGroup {
  key: MonitorGroupKey
  label: string
}

export const MONITOR_GROUPS: readonly MonitorGroup[] = [
  { key: 'web', label: '网页与订阅' },
  { key: 'code', label: '开源项目' },
  { key: 'media', label: '视频与社区' },
  { key: 'game', label: '游戏平台' },
] as const

export interface MonitorKindMeta {
  key: string
  platform: PlatformKey
  group: MonitorGroupKey
  label: string
  /** 仅在创建选择节点展示，不超过 14 字 */
  desc: string
  fieldLabel: string
  placeholder: string
}

export const MONITOR_SCENARIOS = [
  { key: 'gh_releases', title: '追踪开源项目发版' },
  { key: 'page_watch', title: '留意官网价格或公告变动' },
  { key: 'uid', title: '接收 UP 主更新提醒' },
  { key: 'feed', title: '汇集博客新文章' },
  { key: 'steam_app', title: '跟踪游戏更新公告' },
  { key: 'channel_rss', title: '订阅 YouTube 频道新视频' },
] as const

export const MONITOR_KINDS: readonly MonitorKindMeta[] = [
  {
    key: 'feed',
    platform: 'rss',
    group: 'web',
    label: 'RSS 订阅',
    desc: '订阅 RSS 或 Atom 源',
    fieldLabel: '订阅地址',
    placeholder: 'https://example.com/feed.xml',
  },
  {
    key: 'page_watch',
    platform: 'web_page',
    group: 'web',
    label: '单页变更',
    desc: '监测固定页面正文或表格变动',
    fieldLabel: '目标网页地址',
    placeholder: 'https://example.com/changelog',
  },
  {
    key: 'list_watch',
    platform: 'web_page',
    group: 'web',
    label: '列表更新',
    desc: '监测目录或公告页新增文章',
    fieldLabel: '列表页地址',
    placeholder: 'https://example.com/news',
  },
  {
    key: 'gh_releases',
    platform: 'github',
    group: 'code',
    label: 'GitHub 版本',
    desc: '追踪仓库正式版与预发布版本',
    fieldLabel: 'GitHub 仓库',
    placeholder: 'owner/repo 或 https://github.com/owner/repo',
  },
  {
    key: 'keyword',
    platform: 'bilibili',
    group: 'media',
    label: 'B 站关键词',
    desc: '按关键词追踪 B 站新投稿',
    fieldLabel: '搜索关键词',
    placeholder: '例如：独立游戏 发售、机械键盘 评测',
  },
  {
    key: 'uid',
    platform: 'bilibili',
    group: 'media',
    label: 'B 站 UP 主',
    desc: '追踪指定 B 站账号视频与动态',
    fieldLabel: 'UP 主 UID',
    placeholder: '纯数字，空间主页地址里的数字编号',
  },
  {
    key: 'channel_rss',
    platform: 'youtube',
    group: 'media',
    label: 'YouTube 频道',
    desc: '追踪 YouTube 频道更新',
    fieldLabel: '频道链接、@handle 或频道 ID',
    placeholder: 'https://www.youtube.com/@xxx、@xxx 或 UC...',
  },
  {
    key: 'xhh_account',
    platform: 'xiaoheihe',
    group: 'media',
    label: '小黑盒账号',
    desc: '追踪指定小黑盒用户发帖',
    fieldLabel: '小黑盒 UID 或主页链接',
    placeholder: '例如 12345678 或 https://xiaoheihe.cn/app/user/profile/12345678',
  },
  {
    key: 'xhh_keyword',
    platform: 'xiaoheihe',
    group: 'media',
    label: '小黑盒关键词',
    desc: '按关键词检索小黑盒帖子',
    fieldLabel: '小黑盒搜索关键词',
    placeholder: '例如：兑换码、联名键盘、鸣潮',
  },
  {
    key: 'hot_posts',
    platform: 'xiaoheihe',
    group: 'media',
    label: '小黑盒热帖',
    desc: '关注小黑盒热门帖子榜单',
    fieldLabel: '',
    placeholder: '',
  },
  {
    key: 'steam_app',
    platform: 'steam',
    group: 'game',
    label: 'Steam 游戏',
    desc: '追踪 Steam 游戏更新公告',
    fieldLabel: 'Steam AppID 或商店链接',
    placeholder: '例如 3513350 或 https://store.steampowered.com/app/3513350/',
  },
] as const

export const CUSTOM_KIND_LABELS: Record<string, string> = {
  ...Object.fromEntries(MONITOR_KINDS.map(k => [k.key, k.label])),
  uid: 'B 站 UP 主',
  keyword: 'B 站关键词',
  notices: '官方公告',
  account_dynamics: '官方动态',
}

export const BOT_DELIVERY_KINDS: Record<string, string> = {
  daily: '每日早报', updates: '重要动态', critical: '关键动态', revisions: '官方修订', intent: '语义意图',
  manual: '手动发送', reminder: '定时提醒', calendar: '日历提醒', chat_push: '群聊主动推送',
}
export const BOT_DELIVERY_STATES = {
  unknown: '待核对', failed: '发送失败', pending: '待发送', sending: '发送中',
  accepted: '已接收', cancelled: '已取消', confirmed: '人工确认',
} as const
export type BotDeliveryState = keyof typeof BOT_DELIVERY_STATES

export const PAGE_ALERT_LABELS = {
  any: '所有变更',
  appears: '关键词出现',
  disappears: '关键词消失',
} as const
export type PageAlertWhen = keyof typeof PAGE_ALERT_LABELS

/** 将网页解析引擎内部标识映射为用户可读语义 */
export function webExtractorLabel(extractor: string): string {
  const key = (extractor || '').toLowerCase()
  if (key.includes('selector') || key.includes('xpath') || key.includes('css')) return '指定区域'
  if (key.includes('table')) return '表格提取'
  if (key.includes('list') || key.includes('link')) return '列表解析'
  if (key.includes('trafilatura') || key.includes('readability') || key.includes('html2text') || key.includes('dom')) return '正文提取'
  return extractor || '自动提取'
}

export interface AdminNavItem {
  to: string
  label: string
}

export interface AdminNavGroup {
  key: string
  label: string
  items: readonly AdminNavItem[]
}

export const ADMIN_NAV_GROUPS: readonly AdminNavGroup[] = [
  {
    key: 'overview',
    label: '概览',
    items: [
      { to: '/admin', label: '总览' },
    ],
  },
  {
    key: 'sources',
    label: '信源与采集',
    items: [
      { to: '/admin/targets', label: '分区与信源' },
      { to: '/admin/proxies', label: '采集代理' },
      { to: '/admin/customs', label: '用户监控' },
    ],
  },
  {
    key: 'content',
    label: '内容与数据',
    items: [
      { to: '/admin/contents', label: '内容管理' },
      { to: '/admin/events', label: '事件审核' },
      { to: '/admin/products', label: '商品管理' },
      { to: '/admin/rules', label: '分类词典' },
      { to: '/admin/aihot', label: 'AI 资讯' },
    ],
  },
  {
    key: 'system',
    label: '用户与系统',
    items: [
      { to: '/admin/users', label: '用户管理' },
      { to: '/admin/bot', label: '机器人通知' },
      { to: '/admin/ai', label: 'AI 配置' },
      { to: '/admin/settings', label: '站点设置' },
    ],
  },
] as const

export const REPORT_PERIOD_LABELS: Record<string, string> = {
  daily: '日报',
  weekly: '周报',
}

export const WEBHOOK_PROVIDER_LABELS: Record<string, string> = {
  bark: 'Bark',
  feishu: '飞书',
  dingtalk: '钉钉',
  wecom: '企业微信',
  discord: 'Discord',
  ntfy: 'ntfy',
  generic: '通用 JSON',
}

export const WEBHOOK_MODE_LABELS: Record<string, string> = {
  keywords: '命中关注词与语义意图',
  intents: '仅语义意图命中',
  all: '偏好分区重要事件',
  revisions: '仅官方原文修订',
  reports: '仅接收周期报告',
}

export const INTENT_SENSITIVITY_META = {
  strict: { label: '严格', desc: '仅保留高度匹配的内容' },
  balanced: { label: '平衡', desc: '兼顾准确度与覆盖范围' },
  broad: { label: '宽松', desc: '宁可多收几条也不遗漏' },
} as const

export type IntentSensitivityKey = keyof typeof INTENT_SENSITIVITY_META

export const INTENT_SCOPE_LABELS = {
  all: '全站信源',
  official: '仅官方',
} as const

export type IntentScopeKey = keyof typeof INTENT_SCOPE_LABELS

export interface IntentPreset {
  title: string
  prompt: string
  communities: readonly string[]
  identity_scope: IntentScopeKey
  sensitivity: IntentSensitivityKey
}

export const INTENT_PRESETS: readonly IntentPreset[] = [
  {
    title: '大模型降价与开源权重',
    prompt: '关注 AI 大模型降价、新开源权重发布或重要 API 变更，忽略入门教程和常规体验帖',
    communities: ['ai'],
    identity_scope: 'all',
    sensitivity: 'balanced',
  },
  {
    title: '官方周边预售与延期',
    prompt: '追踪游戏官方周边、手办、联名礼盒开启预售、补款、发售或延期通知，忽略玩家日常晒图',
    communities: [],
    identity_scope: 'official',
    sensitivity: 'balanced',
  },
  {
    title: '热门开源框架大版本',
    prompt: '关注热门 AI Agent、推理引擎与开发工具的大版本发布或破坏性变更，排除小修补丁和入门介绍',
    communities: ['ai', 'git'],
    identity_scope: 'all',
    sensitivity: 'balanced',
  },
] as const

export const EDITION_STATUS = { active: '进行中', upcoming: '前瞻预热', archived: '已归档' }
export const EDITION_HIGHLIGHTS = { update: '更新公告', preview: '版本前瞻', trailer: '版本 PV', events: '活动一览' }
/** 「开源与更新」里提交类型的读者用语 */
export const COMMIT_TYPE_LABELS: Record<string, string> = {
  feat: '新增', fix: '修复', perf: '优化', refactor: '重构', docs: '文档', style: '样式', test: '测试', release: '发布',
}

export const COLUMN_TOPICS = {
  all: '全部类型', update: '更新维护', preview: '前瞻预告', pool: '卡池', activity: '活动', issue: '问题处理', revision: '原文修订',
}

export interface NewsChannelCopy {
  title: string
  en: string
  description: string
  searchLabel: string
  searchPlaceholder: string
  reportsLabel: string
  sourcesTitle: string
  sourcesIntro: string
  defaultTopics: readonly string[]
}

export const NEWS_CHANNEL_COPY: Record<string, NewsChannelCopy> = {
  ai: {
    title: 'AI 快讯',
    en: 'AI News',
    description: '追踪 AI 产品与模型动态，区分报道与传闻，保留消息来源与真实发布时间。',
    searchLabel: '搜索 AI 快讯',
    searchPlaceholder: '筛选模型、产品或作者',
    reportsLabel: 'AI 刊物',
    sourcesTitle: 'AI 新闻来源',
    sourcesIntro: '新闻 RSS 与现有平台采集共同提供资料。每篇报道保留原文链接；来源正常表示资料入口可用。',
    defaultTopics: ['OpenAI', 'Codex', 'Claude', 'Gemini', 'DeepSeek', '开源模型', '行业动态'],
  },
  galgame: {
    title: 'Galgame 快讯',
    en: 'Galgame News',
    description: '追踪日厂新作与跳票、官中与 Steam 发售、民间汉化补丁及国产视觉小说动态，成人向条目自动隐藏敏感配图。',
    searchLabel: '搜索 Galgame 快讯',
    searchPlaceholder: '筛选作品、会社或汉化组',
    reportsLabel: 'Galgame 刊物',
    sourcesTitle: 'Galgame 资讯来源',
    sourcesIntro: 'VNDB 发售数据库、媒体 RSS 与平台采集共同提供资料。成人向条目仅保留文字情报并自动隐藏敏感配图。',
    defaultTopics: ['日厂新作', '官中发售', '汉化补丁', '国产Gal', '移植与平台', '业界动态'],
  },
}

export function newsChannelCopy(community: string, fallbackLabel = '资讯'): NewsChannelCopy {
  return NEWS_CHANNEL_COPY[community] ?? {
    title: `${fallbackLabel} 快讯`,
    en: `${fallbackLabel} News`,
    description: `追踪 ${fallbackLabel} 最新动态，区分报道与传闻，保留原始出处与发布时间。`,
    searchLabel: `搜索 ${fallbackLabel} 快讯`,
    searchPlaceholder: '筛选标题、正文或来源',
    reportsLabel: `${fallbackLabel} 刊物`,
    sourcesTitle: `${fallbackLabel} 资讯来源`,
    sourcesIntro: 'RSS 与多平台采集共同提供资料，每篇报道保留原文链接。',
    defaultTopics: [],
  }
}


export const AI_TASK_LABELS: Record<string, string> = {
  review_content: '内容初审',
  intent_filter: '语义意图过滤',
  brief_content: '内容解读',
  periodic_report: '周期报告',
  summarize_event: '事件摘要',
  translate_content: '内容翻译',
  assess_product: '商品履约判断',
  discover_products: '周边自动发现',
  product_images: '周边图片匹配',
  extract_entities: '日程 / 官方码抽取',
  extract_community_codes: '社区前瞻码抽取',
  match_official_content: '跨平台语义匹配',
  bot_brief: 'Bot 简报整理',
  bot_news_dedupe: 'Bot 资讯去重',
  test: '连通测试',
  news_group: '资讯事件归组',
  news_score: '资讯价值评分',
}

const AI_CALL_STATUS: Record<string, { label: string, tone: string }> = {
  ok: { label: '成功', tone: 'bg-brand-soft text-brand-ink' },
  pending: { label: '处理中', tone: 'bg-chip text-muted' },
  deferred: { label: '已暂缓', tone: 'bg-chip text-muted' },
  partial: { label: '部分通过', tone: 'bg-warn/10 text-warn' },
  fallback: { label: '校验回退', tone: 'bg-warn/10 text-warn' },
  unknown: { label: '结果待核对', tone: 'bg-warn/10 text-warn' },
  invalid: { label: '校验未通过', tone: 'bg-hot/10 text-hot' },
  failed: { label: '失败', tone: 'bg-hot/10 text-hot' },
  error: { label: '失败', tone: 'bg-hot/10 text-hot' },
}

export function aiCallStatus(status: string) {
  return AI_CALL_STATUS[status] ?? { label: '状态未知', tone: 'bg-chip text-muted' }
}
