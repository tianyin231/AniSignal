import type { CalendarEntry, RedeemCodeDto } from '../composables/usePublicApi'
import { fmtRemaining, toTimestamp } from './schedule.ts'
import { COLUMN_TOPICS, type EDITION_STATUS } from './lexicon.ts'
import { fmtTime } from './admin-types.ts'

export interface ColumnEntry {
  key: string
  community: string
  kind: 'version' | 'source'
  name: string
  subtitle?: string
  status?: keyof typeof EDITION_STATUS
  sparse?: boolean
  launch_at?: string | null
  end_at?: string | null
  end_estimated?: boolean
  covers?: { cover: string, platform: string }[]
  revision_count?: number
  activity_count?: number
  platform?: string
  count: number
  official?: number
  first_at: string
  last_at: string
}

interface ColumnMedia {
  at: string
  cover: string | null
  media_count: number
  excerpt: string | null
}

export interface ColumnHighlight extends ColumnMedia {
  kind: 'update' | 'preview' | 'trailer' | 'events'
  id: number
  title: string
  platform: string
  cover_platform: string
}

export interface ColumnItem extends ColumnMedia {
  topic: keyof typeof COLUMN_TOPICS | 'other'
  low_signal: boolean
  event_summary: string | null
  metrics: { view?: number, like?: number, reply?: number } | null
  id: number
  title: string
  platform: string
  content_type: string
  source: string | null
  official: boolean
  url: string | null
  event_id: number | null
  revisions: number
  last_revision_at: string | null
  has_source_revision: boolean
  watch_mode: string | null
  tag_name: string | null
}

export interface ColumnArchive {
  columns: ColumnEntry[]
  current: string | null
  items: ColumnItem[]
  total: number
  schedules: CalendarEntry[]
  codes: (RedeemCodeDto & { expired?: boolean })[]
  events: {
    id: number, title: string, category: string, summary: string | null, conclusion: string | null,
    status_label: string | null, facts: { label: string, value: string }[], has_source_revision: boolean
  }[]
  highlights: ColumnHighlight[]
}

/** 主版本按发版时间倒序，缺少日期时按版号回退。 */
export const defaultEdition = (entries: ColumnEntry[]) => entries.find(c => c.status === 'active' && !c.sparse) ?? entries[0]!

export function releaseGroups(columns: ColumnEntry[], labels: Map<string, string>, search = '') {
  const groups = new Map<string, ColumnEntry[]>()
  const terms = search.normalize('NFKC').toLowerCase().trim().split(/\s+/)
  for (const entry of columns) {
    if (entry.kind !== 'version') continue
    const text = [labels.get(entry.community), entry.community, 'v' + entry.name, entry.subtitle].join(' ').normalize('NFKC').toLowerCase()
    if (!terms.every(term => text.includes(term))) continue
    if (!groups.has(entry.community)) groups.set(entry.community, [])
    groups.get(entry.community)!.push(entry)
  }
  for (const entries of groups.values()) {
    entries.sort((a, b) => Number(!!a.sparse) - Number(!!b.sparse)
      || (b.launch_at || b.first_at || '').localeCompare(a.launch_at || a.first_at || '')
      || b.name.localeCompare(a.name, 'en', { numeric: true }))
  }
  return groups
}

/** 保持服务端排序（包括同一时刻的次序），按北京时间分组。 */
export function columnDays(items: ColumnItem[]) {
  const days = new Map<string, (ColumnItem & { time: string })[]>()
  for (const item of items) {
    const at = fmtTime(item.at)
    const date = at.slice(0, 10)
    if (!days.has(date)) days.set(date, [])
    days.get(date)!.push({ ...item, time: at.slice(11) })
  }
  return Array.from(days, ([date, entries]) => ({ date, entries }))
}

/** 栏内阅读标签只辅助浏览，不改变事件分类。 */
export function versionLabel(item: Pick<ColumnItem, 'official' | 'title'> & Partial<Pick<ColumnItem, 'topic'>>) {
  if (!item.official) return '社区'
  if (item.topic) return item.topic === 'other' ? '官方' : COLUMN_TOPICS[item.topic]
  if (/修复|修正|已知问题|补偿|hotfix|known issues/i.test(item.title)) return '问题处理'
  if (/前瞻|特别节目|直播|special program|preview|livestream/i.test(item.title)) return '前瞻'
  if (/卡池|祈愿|跃迁|唤取|招募|寻访/.test(item.title)) return '卡池'
  if (/活动|签到|限时|event\b/i.test(item.title)) return '活动'
  if (/更新|维护|停机|maintenance|patch notes|update\b/i.test(item.title)) return '更新维护'
  if (/\bPV\b|版本PV|trailer/i.test(item.title)) return '预告'
  return '官方'
}

export function editionDates(entry: ColumnEntry) {
  const start = fmtTime(entry.first_at).slice(0, 10)
  const end = fmtTime(entry.last_at).slice(0, 10)
  return start === end ? start : start + ' – ' + end.slice(start.slice(0, 4) === end.slice(0, 4) ? 5 : 0)
}

export function scheduleStatus(entry: CalendarEntry, now: number) {
  const start = toTimestamp(entry.start_at)
  if (start > now) return fmtRemaining(start - now) + '后'
  if (entry.kind === 'deadline') return '已截止'
  const end = toTimestamp(entry.end_at)
  if (entry.all_day) {
    const day = (time: number) => Math.floor((time + 8 * 3600000) / 86400000)
    return day(end || start) >= day(now) ? '进行中' : '已结束'
  }
  if (!entry.end_at) return now - start > 86400000 ? '已结束' : '已开始'
  return end > now ? '进行中' : '已结束'
}

export function columnPeriod(entry: ColumnEntry) {
  if (!entry.launch_at) return '官方发布 ' + editionDates(entry)
  const date = fmtTime(entry.launch_at).slice(0, 10)
  if (entry.status === 'upcoming') return '预计 ' + date.slice(5) + ' 上线'
  if (!entry.end_at) return date + ' 上线'
  const end = fmtTime(entry.end_at).slice(0, 10)
  const span = date.slice(0, 4) === end.slice(0, 4) ? end.slice(5) : end
  if (entry.status === 'archived') return date + ' – ' + span
  return date.slice(5) + ' 上线 · ' + (entry.end_estimated === false ? '至 ' : '预计至 ') + span
}

export function compactMetric(n: number) {
  return n >= 10000 ? (n / 10000).toFixed(1) + '万' : n.toLocaleString('zh-CN')
}
