import type { CalendarEntry, RedeemCodeDto } from '../composables/usePublicApi'
import { fmtTime } from './admin-types.ts'

export interface ColumnEntry {
  key: string
  community: string
  kind: 'version' | 'source'
  name: string
  subtitle?: string
  platform?: string
  count: number
  official?: number
  first_at: string
  last_at: string
}

export interface ColumnHighlight {
  kind: 'update' | 'preview' | 'trailer' | 'events'
  id: number
  title: string
  platform: string
  cover: string | null
}

export interface ColumnItem {
  id: number
  title: string
  at: string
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
  codes: RedeemCodeDto[]
  highlights: ColumnHighlight[]
}

/** 往期按同一游戏的版号逐段比较，补发旧版公告不会打乱版序。 */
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
    entries.sort((a, b) => b.name.localeCompare(a.name, 'en', { numeric: true }))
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
export function versionLabel(item: Pick<ColumnItem, 'official' | 'title'>) {
  if (!item.official) return '社区'
  if (/修复|修正|已知问题|补偿|hotfix|known issues/i.test(item.title)) return '问题处理'
  if (/前瞻|特别节目|直播|special program|preview|livestream/i.test(item.title)) return '前瞻'
  if (/卡池|祈愿|跃迁|唤取|招募|寻访/.test(item.title)) return '卡池'
  if (/活动|签到|限时|event\b/i.test(item.title)) return '活动'
  if (/更新|维护|停机|maintenance|patch notes|update\b/i.test(item.title)) return '更新维护'
  if (/\bPV\b|版本PV|trailer/i.test(item.title)) return '预告'
  return '官方'
}
