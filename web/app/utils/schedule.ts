/**
 * 首页日程速览的纯计算：进行中活动的进度 / 剩余时间，与"即将到来"列表。
 * 时间一律按北京时间展示；后端时间串是 UTC（无时区后缀按 UTC 解析）。
 */

import type { CalendarDto, CalendarEntry, HomeChanges, RedeemCodeDto } from '../composables/usePublicApi'

const MINUTE = 60_000
const HOUR = 60 * MINUTE
const DAY = 24 * HOUR
const BEIJING_OFFSET = 8 * HOUR
const WEEKDAYS = ['日', '一', '二', '三', '四', '五', '六']

/** 剩余不足这个时长的进行中活动标为"即将结束"。 */
export const ENDING_SOON_MS = 4 * DAY

export const KIND_LABELS: Record<string, string> = {
  activity: '活动',
  maintenance: '维护',
  pool: '卡池',
  broadcast: '直播',
  delay: '变更',
  deadline: '截止',
}

export function toTimestamp(value: string | null | undefined): number {
  if (!value) return Number.NaN
  return Date.parse(/Z$|[+-]\d{2}:\d{2}$/.test(value) ? value : `${value}Z`)
}

const pad = (n: number) => String(n).padStart(2, '0')

/** 北京时间的日期部件：月 / 日 / 星期 / 时分。 */
export function beijingParts(ts: number) {
  const d = new Date(ts + BEIJING_OFFSET)
  return {
    year: d.getUTCFullYear(),
    month: d.getUTCMonth() + 1,
    day: d.getUTCDate(),
    weekday: `周${WEEKDAYS[d.getUTCDay()]}`,
    hm: `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`,
  }
}

/** 北京时间 MM/DD HH:mm */
export function fmtShort(ts: number): string {
  const p = beijingParts(ts)
  return `${pad(p.month)}/${pad(p.day)} ${p.hm}`
}

/** 相对时间：刚刚 / 12 分钟前 / 3 小时前 / 5 天前；超过 30 天回到 MM/DD。 */
export function relativeTime(ts: number, now: number): string {
  if (!Number.isFinite(ts)) return ''
  const diff = now - ts
  if (diff < MINUTE) return '刚刚'
  if (diff < HOUR) return `${Math.floor(diff / MINUTE)} 分钟前`
  if (diff < DAY) return `${Math.floor(diff / HOUR)} 小时前`
  if (diff < 30 * DAY) return `${Math.floor(diff / DAY)} 天前`
  return fmtShort(ts).slice(0, 5)
}

/** 剩余时长：3天9时 / 5时20分 / 12分 / 已结束 */
export function fmtRemaining(ms: number): string {
  if (ms <= 0) return '已结束'
  const days = Math.floor(ms / DAY)
  const hours = Math.floor((ms % DAY) / HOUR)
  const minutes = Math.floor((ms % HOUR) / MINUTE)
  if (days > 0) return hours > 0 ? `${days}天${hours}时` : `${days}天`
  if (hours > 0) return minutes > 0 ? `${hours}时${minutes}分` : `${hours}时`
  return `${Math.max(1, minutes)}分`
}

/** 按北京日历日计算的相对日期：今天 / 明天 / N 天后 */
export function relativeDay(ts: number, now: number): string {
  const dayIndex = (t: number) => Math.floor((t + BEIJING_OFFSET) / DAY)
  const diff = dayIndex(ts) - dayIndex(now)
  if (diff <= 0) return '今天'
  if (diff === 1) return '明天'
  return `${diff} 天后`
}

export interface ActivityProgress {
  entry: CalendarEntry
  /** 已进行的比例，0–100 */
  percent: number
  remainingMs: number
  endTs: number
  endingSoon: boolean
}

/** 进行中且起止时间都已知的活动，按结束时间升序（最先结束的排前）。 */
export function ongoingActivities(entries: CalendarEntry[], now: number): ActivityProgress[] {
  return entries
    .map((entry) => {
      const start = toTimestamp(entry.start_at)
      const end = toTimestamp(entry.end_at)
      if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start || now < start || now >= end) return null
      const remainingMs = end - now
      return {
        entry,
        percent: Math.min(100, Math.max(0, Math.round(((now - start) / (end - start)) * 100))),
        remainingMs,
        endTs: end,
        endingSoon: remainingMs < ENDING_SOON_MS,
      }
    })
    .filter((item): item is ActivityProgress => item !== null)
    .sort((a, b) => a.endTs - b.endTs)
}

export interface UpNextItem {
  key: string
  title: string
  at: number
  /** 类型文案：截止 / 开始 / 兑换码到期 … */
  kind: string
  allDay: boolean
  community?: string
  contentId?: number
  url?: string | null
  code?: string
}

export interface HomeChange {
  kind: 'deadline' | 'revision' | 'product'
  title: string
  community?: string
  to: string
  at: number
  label: string
  detail: string
}

/** 首屏按类型各取一条，展开后可看到其余变化。所有日期都使用同一个 SSR 时间基准。 */
export function homeChanges(calendar: CalendarDto | null | undefined, changes: HomeChanges | null | undefined, now: number) {
  const deadlines: HomeChange[] = []
  for (const entry of [...(calendar?.ongoing ?? []), ...(calendar?.upcoming ?? [])]) {
    const deadline = entry.kind === 'deadline'
    if (!deadline && (entry.kind === 'maintenance' || !(toTimestamp(entry.start_at) <= now))) continue
    const at = toTimestamp(deadline ? entry.start_at : entry.end_at)
    if (!(at > now && at - now <= 48 * HOUR)) continue
    deadlines.push({
      kind: 'deadline', title: entry.title, community: entry.community, to: `/contents/${entry.content_id}`,
      at, label: '即将截止', detail: entry.all_day ? relativeDay(at, now) : `剩余 ${fmtRemaining(at - now)}`,
    })
  }
  deadlines.sort((a, b) => a.at - b.at)
  const revisions = (changes?.revisions ?? []).map((item): HomeChange => ({
    kind: 'revision', title: item.title, community: item.community, to: `/contents/${item.content_id}#revisions`,
    at: toTimestamp(item.parsed_at), label: '原文修订', detail: item.change_label,
  }))
  const products = (changes?.products ?? []).map((item): HomeChange => ({
    kind: 'product', title: item.name, community: item.community, to: `/products/${encodeURIComponent(item.slug)}`,
    at: toTimestamp(item.updated_at), label: '周边进展', detail: item.label,
  }))
  const buckets = [deadlines, revisions, products]
  const ordered = [...buckets.flatMap(rows => rows.slice(0, 1)), ...buckets.flatMap(rows => rows.slice(1))]
  return ordered.filter((item, i) => Number.isFinite(item.at)
    && ordered.findIndex(other => other.to === item.to && other.title === item.title) === i)
}

/** "即将到来"：未开始的日程（含截止事项）与未过期的兑换码，按发生时间升序。 */
export function upNextItems(
  calendar: CalendarDto | null | undefined,
  codes: RedeemCodeDto[] | null | undefined,
  now: number,
  limit = 5,
): UpNextItem[] {
  const items: UpNextItem[] = []
  for (const entry of calendar?.upcoming ?? []) {
    const at = toTimestamp(entry.start_at)
    if (!Number.isFinite(at) || at <= now) continue
    items.push({
      key: `schedule-${entry.id}`,
      title: entry.title,
      at,
      kind: entry.kind === 'deadline' ? '截止' : `${KIND_LABELS[entry.kind] ?? '日程'}开始`,
      allDay: entry.all_day,
      community: entry.community,
      contentId: entry.content_id,
      url: entry.url,
    })
  }
  for (const code of codes ?? []) {
    const at = toTimestamp(code.expires_at)
    if (!Number.isFinite(at) || at <= now) continue
    items.push({
      key: `code-${code.community ?? ''}-${code.code}`,
      title: `兑换码 ${code.code}`,
      at,
      kind: '兑换码到期',
      allDay: false,
      community: code.community,
      url: code.url,
      code: code.code,
    })
  }
  return items.sort((a, b) => a.at - b.at).slice(0, limit)
}

export interface AgendaItem {
  key: string
  title: string
  at: number
  time: string
  /** 节点文案：活动开始 / 活动结束 / 兑换码到期 … */
  kind: string
  /** 结束、截止与到期类节点 */
  closing: boolean
  community?: string
  to?: string
}

export interface AgendaDay {
  key: string
  month: number
  day: number
  label: string
  items: AgendaItem[]
}

/** 从今天起连续数天的日程节点（开始 / 结束 / 截止 / 兑换码到期），以及窗口之后仍待发生的节点数。 */
export function weekAgenda(
  calendar: CalendarDto | null | undefined,
  codes: RedeemCodeDto[] | null | undefined,
  now: number,
  span = 7,
): { days: AgendaDay[], later: number } {
  const dayIndex = (ts: number) => Math.floor((ts + BEIJING_OFFSET) / DAY)
  const first = dayIndex(now)
  const days = Array.from({ length: span }, (_, i): AgendaDay => {
    const parts = beijingParts(now + i * DAY)
    return { key: `${parts.year}-${pad(parts.month)}-${pad(parts.day)}`, month: parts.month, day: parts.day, label: i === 0 ? '今天' : parts.weekday, items: [] }
  })
  let later = 0
  const push = (item: Omit<AgendaItem, 'time'>, allDay = false) => {
    if (!Number.isFinite(item.at) || item.at <= now) return
    const slot = days[dayIndex(item.at) - first]
    if (slot) slot.items.push({ ...item, time: allDay ? '全天' : beijingParts(item.at).hm })
    else later += 1
  }
  for (const entry of [...(calendar?.ongoing ?? []), ...(calendar?.upcoming ?? [])]) {
    const label = KIND_LABELS[entry.kind] ?? '日程'
    const base = { title: entry.title, community: entry.community, to: `/contents/${entry.content_id}` }
    if (entry.kind === 'deadline') {
      push({ ...base, key: `s-${entry.id}`, at: toTimestamp(entry.start_at), kind: '截止', closing: true }, entry.all_day)
      continue
    }
    push({ ...base, key: `s-${entry.id}`, at: toTimestamp(entry.start_at), kind: `${label}开始`, closing: false }, entry.all_day)
    // 直播等当天结束的短日程只保留开始节点
    const start = toTimestamp(entry.start_at)
    const end = toTimestamp(entry.end_at)
    if (!(end - start < DAY)) push({ ...base, key: `e-${entry.id}`, at: end, kind: `${label}结束`, closing: true }, entry.all_day)
  }
  for (const code of codes ?? []) {
    push({ key: `c-${code.community ?? ''}-${code.code}`, title: `兑换码 ${code.code}`, at: toTimestamp(code.expires_at), kind: '兑换码到期', closing: true, community: code.community })
  }
  for (const day of days) day.items.sort((a, b) => a.at - b.at)
  return { days, later }
}

/** 列表里的紧凑时间：今天 / 昨天只留时分，今年省略年份；入参为已格式化的北京时间 YYYY/MM/DD HH:mm。 */
export function compactTime(value: string, now: number): string {
  const match = /^(\d{4})\/(\d{2}\/\d{2}) (\d{2}:\d{2})$/.exec(value)
  if (!match) return value
  const day = (ts: number) => {
    const p = beijingParts(ts)
    return `${p.year}/${pad(p.month)}/${pad(p.day)}`
  }
  const date = `${match[1]}/${match[2]}`
  if (date === day(now)) return `今天 ${match[3]}`
  if (date === day(now - DAY)) return `昨天 ${match[3]}`
  return match[1] === String(beijingParts(now).year) ? `${match[2]} ${match[3]}` : value
}


export function elapsedTime(start?: string | null, end?: string | null): string {
  const seconds = Math.floor((toTimestamp(end) - toTimestamp(start)) / 1000)
  if (!Number.isFinite(seconds) || seconds < 0) return ''
  if (seconds < 60) return seconds === 0 ? '不足 1 秒' : `${seconds} 秒`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes} 分钟`
  return `${Math.floor(minutes / 60)} 小时${minutes % 60 ? ` ${minutes % 60} 分` : ''}`
}
