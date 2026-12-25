/**
 * 活动日历横向甘特时间轴的纯布局计算：
 * - 按指定时区生成日期刻度与「现在」竖线百分比；
 * - 按游戏分区归组泳道，并在每条泳道内贪心排布非重叠轨道（区间条 + 里程碑点事件）；
 * - 区分进行中/即将开始/已结束与临期预警（<4 天）。
 */

import type { CalendarEntry } from '../composables/usePublicApi'
import {
  DEFAULT_CALENDAR_TIMEZONE,
  dayInZone,
  shiftIsoDay,
  timestamp,
  zoneStartOfDayMs,
  type CalendarTimezoneId,
} from './calendar.ts'
import { ENDING_SOON_MS, fmtRemaining } from './schedule.ts'

const WEEKDAYS = ['日', '一', '二', '三', '四', '五', '六']

export interface TimelineAxisDay {
  date: string
  dayNum: number
  month: number
  weekday: string
  isWeekend: boolean
  isToday: boolean
  isMonthStart: boolean
  monthLabel: string
}

export interface TimelineBar {
  entry: CalendarEntry
  leftPct: number
  widthPct: number
  clippedLeft: boolean
  clippedRight: boolean
  isPoint: boolean
  /** 点事件与聚合胶囊的最大百分比宽度（与排布防碰撞占位严格一致，杜绝文字重叠）。 */
  maxWidthPct?: number
  /** 当点事件靠近右边界时，把文字标签放在节点左侧避免裁切。 */
  alignRight: boolean
  status: 'ongoing' | 'upcoming' | 'ended'
  endingSoon: boolean
  badgeText: string
  progressPct: number | null
  track: number
  /** 当同日点事件过多被折叠聚合时，承载该日其余被折叠日程。 */
  clusterDay?: string
  clusterEntries?: CalendarEntry[]
}

export interface TimelineLane {
  community: string
  bars: TimelineBar[]
  trackCount: number
  /** 泳道内实际日程总数（聚合折叠前，确保角标与总数口径一致）。 */
  totalCount: number
}

export interface TimelineModel {
  startDay: string
  endDay: string
  daysCount: number
  axisDays: TimelineAxisDay[]
  nowPct: number | null
  lanes: TimelineLane[]
  totalBars: number
}

export interface BuildTimelineOptions {
  startDay: string
  daysCount: number
  entries: CalendarEntry[]
  now: number
  timeZone?: CalendarTimezoneId | string
  communityOrder?: string[]
  /** 同一游戏同一天超过该数量的单点日程，其余折叠为 1 个同日聚合胶囊；默认 0 不折叠。 */
  clusterPointThreshold?: number
}

export interface EffectiveScheduleBounds {
  startMs: number
  endMs: number | null
  isPoint: boolean
}

/** 计算日程在目标时区下的有效起止毫秒（全天日程的结束日按该时区当天 24:00 计，保证时间轴与详情倒计时完全一致）。 */
export function effectiveScheduleBounds(
  entry: CalendarEntry,
  timeZone: CalendarTimezoneId | string = DEFAULT_CALENDAR_TIMEZONE,
): EffectiveScheduleBounds | null {
  if (!entry.start_at) return null
  const rawStart = timestamp(entry.start_at)
  if (!Number.isFinite(rawStart)) return null

  const hasEnd = Boolean(entry.end_at) && entry.kind !== 'deadline'
  const rawEnd = hasEnd ? timestamp(entry.end_at!) : Number.NaN
  if (hasEnd && (!Number.isFinite(rawEnd) || rawEnd < rawStart)) return null

  const isPoint = !hasEnd || rawEnd === rawStart
  if (isPoint) {
    return { startMs: rawStart, endMs: null, isPoint: true }
  }
  if (entry.all_day) {
    const startMs = zoneStartOfDayMs(dayInZone(rawStart, timeZone), timeZone)
    const endMs = zoneStartOfDayMs(shiftIsoDay(dayInZone(rawEnd, timeZone), 1), timeZone)
    return { startMs, endMs, isPoint: false }
  }
  return { startMs: rawStart, endMs: rawEnd, isPoint: false }
}

export function buildTimeline(options: BuildTimelineOptions): TimelineModel {
  const {
    startDay,
    daysCount,
    entries,
    now,
    timeZone = DEFAULT_CALENDAR_TIMEZONE,
    communityOrder = [],
    clusterPointThreshold = 0,
  } = options

  const safeDays = Math.max(7, Math.min(90, Math.round(daysCount)))
  const endDay = shiftIsoDay(startDay, safeDays - 1)
  const todayStr = dayInZone(now, timeZone)

  const windowStartMs = zoneStartOfDayMs(startDay, timeZone)
  const windowEndMs = zoneStartOfDayMs(shiftIsoDay(startDay, safeDays), timeZone)
  const windowSpanMs = Math.max(1, windowEndMs - windowStartMs)

  const axisDays: TimelineAxisDay[] = Array.from({ length: safeDays }, (_, idx) => {
    const date = shiftIsoDay(startDay, idx)
    const [y = 1970, m = 1, d = 1] = date.split('-').map(Number)
    const dow = new Date(Date.UTC(y, m - 1, d)).getUTCDay()
    return {
      date,
      dayNum: d,
      month: m,
      weekday: WEEKDAYS[dow] ?? '',
      isWeekend: dow === 0 || dow === 6,
      isToday: date === todayStr,
      isMonthStart: idx === 0 || d === 1,
      monthLabel: `${m}月`,
    }
  })

  const nowPct = now >= windowStartMs && now <= windowEndMs
    ? Math.max(0, Math.min(100, ((now - windowStartMs) / windowSpanMs) * 100))
    : null

  // 点事件（直播/截止/短时活动）的视觉最大宽度（百分比），与渲染层 max-width 严格同步以保证零重叠
  const pointFootprintPct = safeDays <= 14 ? 32 : Math.min(26, Math.max(18, (100 / safeDays) * 6.8))
  const minBarWidthPct = Math.max(1.8, (100 / safeDays) * 0.45)
  // 跨度 <= 12 小时的短区间（如 4 小时直播、停服维护）在多日轴上只占十几像素，转为可读点胶囊避免显示单字切片
  const SHORT_INTERVAL_MS = 12 * 3_600_000

  const grouped = new Map<string, Omit<TimelineBar, 'track'>[]>()

  for (const entry of entries) {
    const bounds = effectiveScheduleBounds(entry, timeZone)
    if (!bounds) continue
    const { startMs } = bounds
    const endMs = bounds.endMs ?? startMs
    const isShortInterval = !bounds.isPoint && (endMs - startMs) <= SHORT_INTERVAL_MS
    const isPoint = bounds.isPoint || isShortInterval

    if (bounds.isPoint) {
      if (startMs < windowStartMs || startMs > windowEndMs) continue
    } else {
      if (endMs <= windowStartMs || startMs >= windowEndMs) continue
    }

    let leftPct: number
    let widthPct: number
    let clippedLeft = false
    let clippedRight = false
    let status: TimelineBar['status']
    let endingSoon = false
    let badgeText = ''
    let progressPct: number | null = null

    if (isPoint) {
      leftPct = Math.max(0, Math.min(100, ((startMs - windowStartMs) / windowSpanMs) * 100))
      widthPct = 0
      if (now < startMs) {
        status = 'upcoming'
        const rem = startMs - now
        endingSoon = entry.kind === 'deadline' && rem < ENDING_SOON_MS
        badgeText = entry.kind === 'deadline' ? `${fmtRemaining(rem)}后截止` : `${fmtRemaining(rem)}后`
      } else if (isShortInterval && now < endMs) {
        status = 'ongoing'
        const rem = endMs - now
        endingSoon = rem < ENDING_SOON_MS
        badgeText = `剩 ${fmtRemaining(rem)}`
      } else {
        status = 'ended'
        badgeText = entry.kind === 'deadline' ? '已截止' : isShortInterval ? '已结束' : '已开启'
      }
    } else {
      const clampedStart = Math.max(startMs, windowStartMs)
      const clampedEnd = Math.min(endMs, windowEndMs)
      clippedLeft = startMs < windowStartMs
      clippedRight = endMs > windowEndMs
      leftPct = ((clampedStart - windowStartMs) / windowSpanMs) * 100
      const naturalWidth = ((clampedEnd - clampedStart) / windowSpanMs) * 100
      widthPct = Math.min(100 - leftPct, Math.max(naturalWidth, minBarWidthPct))

      if (now < startMs) {
        status = 'upcoming'
        badgeText = `${fmtRemaining(startMs - now)}后`
      } else if (now >= endMs) {
        status = 'ended'
        badgeText = '已结束'
        progressPct = 100
      } else {
        status = 'ongoing'
        const rem = endMs - now
        endingSoon = rem < ENDING_SOON_MS
        badgeText = `剩 ${fmtRemaining(rem)}`
        progressPct = Math.min(100, Math.max(0, Math.round(((now - startMs) / Math.max(1, endMs - startMs)) * 100)))
      }
    }

    const alignRight = isPoint && leftPct > (100 - pointFootprintPct - 1)
    const community = entry.community || 'other'
    let list = grouped.get(community)
    if (!list) {
      list = []
      grouped.set(community, list)
    }
    list.push({
      entry,
      leftPct,
      widthPct,
      clippedLeft,
      clippedRight,
      isPoint,
      maxWidthPct: isPoint ? Math.max(12, pointFootprintPct - 1) : undefined,
      alignRight,
      status,
      endingSoon,
      badgeText,
      progressPct,
    })
  }

  const orderIndex = new Map(communityOrder.map((key, idx) => [key, idx]))
  const sortedCommunities = Array.from(grouped.keys()).sort((a, b) => {
    const ia = orderIndex.has(a) ? orderIndex.get(a)! : Number.MAX_SAFE_INTEGER
    const ib = orderIndex.has(b) ? orderIndex.get(b)! : Number.MAX_SAFE_INTEGER
    if (ia !== ib) return ia - ib
    return a.localeCompare(b)
  })

  const lanes: TimelineLane[] = []
  let totalBars = 0

  for (const community of sortedCommunities) {
    const rawBars = grouped.get(community)!
    // 同泳道内优先把临期与进行中日程排在顶部轨道，多游戏折叠预览时第一时间呈现核心安排。
    const priorityRank = (bar: Omit<TimelineBar, 'track'>) => {
      if (bar.endingSoon) return 0
      if (bar.status === 'ongoing') return 1
      if (bar.status === 'upcoming') return 2
      return 3
    }
    rawBars.sort((a, b) =>
      priorityRank(a) - priorityRank(b)
      || a.leftPct - b.leftPct
      || Number(a.isPoint) - Number(b.isPoint)
      || b.widthPct - a.widthPct
      || a.entry.id - b.entry.id,
    )

    // 同日密集点事件：仅当超出数量 >= 2 时才聚合成 1 枚同日胶囊，绝不产生无意义的「+1 项」行
    let barsToPlace = rawBars
    if (clusterPointThreshold > 0) {
      const pointsByDay = new Map<string, Omit<TimelineBar, 'track'>[]>()
      const kept: Omit<TimelineBar, 'track'>[] = []

      for (const bar of rawBars) {
        if (!bar.isPoint || !bar.entry.start_at) {
          kept.push(bar)
          continue
        }
        const dayKey = dayInZone(bar.entry.start_at, timeZone)
        let bucket = pointsByDay.get(dayKey)
        if (!bucket) {
          bucket = []
          pointsByDay.set(dayKey, bucket)
        }
        bucket.push(bar)
      }

      for (const [dayKey, dayPoints] of pointsByDay.entries()) {
        if (dayPoints.length >= clusterPointThreshold + 2) {
          kept.push(...dayPoints.slice(0, clusterPointThreshold))
          const overflow = dayPoints.slice(clusterPointThreshold)
          const anchor = overflow[0]!
          kept.push({
            ...anchor,
            endingSoon: overflow.some(b => b.endingSoon),
            badgeText: '',
            clusterDay: dayKey,
            clusterEntries: overflow.map(b => b.entry),
          })
        } else {
          kept.push(...dayPoints)
        }
      }
      // 聚类后重排保持顶部优先展示临期与进行中日程
      kept.sort((a, b) =>
        (a.clusterEntries ? 4 : priorityRank(a)) - (b.clusterEntries ? 4 : priorityRank(b))
        || a.leftPct - b.leftPct
        || Number(a.isPoint) - Number(b.isPoint)
        || b.widthPct - a.widthPct
        || a.entry.id - b.entry.id,
      )
      barsToPlace = kept
    }

    const trackSpans: Array<Array<[number, number]>> = []
    const placed: TimelineBar[] = []
    const GAP_PCT = 1.0

    for (const bar of barsToPlace) {
      const spanStart = bar.isPoint && bar.alignRight
        ? Math.max(0, bar.leftPct - pointFootprintPct)
        : bar.leftPct
      const spanEnd = bar.isPoint
        ? (bar.alignRight ? bar.leftPct : Math.min(100, bar.leftPct + pointFootprintPct))
        : Math.min(100, bar.leftPct + bar.widthPct)

      let track = -1
      for (let t = 0; t < trackSpans.length; t++) {
        const collides = trackSpans[t]!.some(([s, e]) => spanStart < e + GAP_PCT && spanEnd + GAP_PCT > s)
        if (!collides) {
          track = t
          trackSpans[t]!.push([spanStart, spanEnd])
          break
        }
      }
      if (track === -1) {
        track = trackSpans.length
        trackSpans.push([[spanStart, spanEnd]])
      }
      placed.push({ ...bar, track })
    }

    lanes.push({
      community,
      bars: placed,
      trackCount: Math.max(1, trackSpans.length),
      totalCount: rawBars.length,
    })
    totalBars += rawBars.length
  }

  return {
    startDay,
    endDay,
    daysCount: safeDays,
    axisDays,
    nowPct,
    lanes,
    totalBars,
  }
}
