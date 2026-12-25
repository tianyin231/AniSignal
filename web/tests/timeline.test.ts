import test from 'node:test'
import assert from 'node:assert/strict'
import {
  calendarDays,
  dayInZone,
  formatTimeInZone,
  zoneStartOfDayMs,
} from '../app/utils/calendar.ts'
import { buildTimeline, effectiveScheduleBounds } from '../app/utils/timeline.ts'
import {
  codeServerLabel,
  codeSourceBadge,
  formatCodeExpiry,
  makeCodeKey,
  mergeCalendarStates,
  rebaseCalendarState,
  normalizeCalendarState,
} from '../app/utils/calendar-state.ts'
import type { CalendarEntry } from '../app/composables/usePublicApi'

test('日历同步只重放本地变更，双端撤销不被旧缓存恢复', () => {
  const base = normalizeCalendarState({ claimed_codes: ['a', 'b'], completed_schedules: [1, 2] })
  const local = normalizeCalendarState({ claimed_codes: ['a', 'c'], completed_schedules: [1, 3] })
  const remote = normalizeCalendarState({ claimed_codes: ['b', 'd'], completed_schedules: [2, 4], timezone: 'Asia/Tokyo' })
  assert.deepEqual(rebaseCalendarState(base, local, remote), {
    claimed_codes: ['d', 'c'], completed_schedules: [4, 3], timezone: 'Asia/Tokyo',
  })
  assert.deepEqual(rebaseCalendarState(base, base, remote), remote)
})

function entry(id: number, start_at: string, end_at: string | null, extra: Partial<CalendarEntry> = {}): CalendarEntry {
  return {
    id,
    content_id: id,
    title: `日程 ${id}`,
    kind: 'activity',
    community: 'wuwa',
    start_at,
    end_at,
    all_day: false,
    delayed: false,
    url: null,
    ...extra,
  }
}

test('多时区日期与时间转换准确处理偏移与夏令时', () => {
  // 2026-09-30T15:30:00Z:
  // - 上海 UTC+8 -> 2026-09-30 23:30
  // - 东京 UTC+9 -> 2026-10-01 00:30
  // - 美东 EDT UTC-4 -> 2026-09-30 11:30
  const utc = '2026-09-30T15:30:00'
  assert.equal(dayInZone(utc, 'Asia/Shanghai'), '2026-09-30')
  assert.equal(dayInZone(utc, 'Asia/Tokyo'), '2026-10-01')
  assert.equal(dayInZone(utc, 'America/New_York'), '2026-09-30')
  assert.equal(formatTimeInZone(utc, 'Asia/Shanghai'), '09-30 23:30')
  assert.equal(formatTimeInZone(utc, 'Asia/Tokyo'), '10-01 00:30')
  assert.equal(formatTimeInZone(utc, 'America/New_York'), '09-30 11:30')

  // 夏令时与冬令时零点校验
  assert.equal(new Date(zoneStartOfDayMs('2026-10-01', 'Asia/Shanghai')).toISOString(), '2026-09-30T16:00:00.000Z')
  assert.equal(new Date(zoneStartOfDayMs('2026-07-01', 'America/New_York')).toISOString(), '2026-07-01T04:00:00.000Z')
  assert.equal(new Date(zoneStartOfDayMs('2026-12-01', 'America/New_York')).toISOString(), '2026-12-01T05:00:00.000Z')

  // 月历按不同时区落到不同格
  const tokyoOct = calendarDays('2026-10', [entry(1, utc, null)], 'Asia/Tokyo')
  assert.equal(tokyoOct.find(d => d.date === '2026-10-01')!.milestones.length, 1)
  const shanghaiOct = calendarDays('2026-10', [entry(1, utc, null)], 'Asia/Shanghai')
  assert.equal(shanghaiOct.find(d => d.date === '2026-10-01')!.milestones.length, 0)
  assert.equal(shanghaiOct.find(d => d.date === '2026-09-30')!.milestones.length, 1)
})

test('甘特时间轴：跨月刻度、现在竖线、非重叠轨道排布与边界裁切', () => {
  // 窗口：2026-10-29 起 14 天（跨 10/11 月），现在为北京时间 2026-11-01 12:00
  const now = Date.parse('2026-11-01T04:00:00Z')
  const model = buildTimeline({
    startDay: '2026-10-29',
    daysCount: 14,
    now,
    timeZone: 'Asia/Shanghai',
    communityOrder: ['hsr', 'wuwa'],
    entries: [
      // 1: 窗口前开始、窗口中结束（左裁切，剩 2 天 -> 临期）
      entry(1, '2026-10-20T02:00:00', '2026-11-03T04:00:00', { community: 'wuwa', kind: 'pool' }),
      // 2: 与 1 重叠 -> 应落入轨道 1
      entry(2, '2026-10-30T02:00:00', '2026-11-20T04:00:00', { community: 'wuwa', kind: 'activity' }),
      // 3: 紧接在 1 结束之后开始 -> 应复用轨道 0
      entry(3, '2026-11-05T02:00:00', '2026-11-09T02:00:00', { community: 'wuwa', kind: 'activity' }),
      // 4: 崩铁前瞻点事件（无结束时间，靠右边缘 -> alignRight=true）
      entry(4, '2026-11-10T11:30:00', null, { community: 'hsr', kind: 'broadcast' }),
      // 5: 窗口外活动 -> 不出现在模型中
      entry(5, '2026-12-01T02:00:00', '2026-12-10T02:00:00', { community: 'genshin' }),
    ],
  })

  assert.equal(model.startDay, '2026-10-29')
  assert.equal(model.endDay, '2026-11-11')
  assert.equal(model.axisDays.length, 14)
  assert.equal(model.axisDays[0]!.isMonthStart, true)
  assert.equal(model.axisDays.find(d => d.date === '2026-11-01')!.isMonthStart, true)
  assert.equal(model.axisDays.find(d => d.date === '2026-11-01')!.isToday, true)
  assert.ok(model.nowPct !== null && model.nowPct > 20 && model.nowPct < 30)

  // 按 communityOrder 排序，且排除窗口外无日程分区
  assert.deepEqual(model.lanes.map(l => l.community), ['hsr', 'wuwa'])
  assert.equal(model.totalBars, 4)

  const wuwaLane = model.lanes[1]!
  assert.equal(wuwaLane.trackCount, 2)
  const bar1 = wuwaLane.bars.find(b => b.entry.id === 1)!
  const bar2 = wuwaLane.bars.find(b => b.entry.id === 2)!
  const bar3 = wuwaLane.bars.find(b => b.entry.id === 3)!
  assert.equal(bar1.clippedLeft, true)
  assert.equal(bar1.clippedRight, false)
  assert.equal(bar1.endingSoon, true)
  assert.equal(bar1.status, 'ongoing')
  assert.equal(bar2.clippedRight, true)
  assert.notEqual(bar1.track, bar2.track)
  // bar3 在 bar1 结束后才开始，应复用轨道 0
  assert.equal(bar3.track, bar1.track)

  const hsrBar = model.lanes[0]!.bars[0]!
  assert.equal(hsrBar.isPoint, true)
  assert.equal(hsrBar.alignRight, true)
  assert.equal(hsrBar.status, 'upcoming')
})

test('甘特时间轴：同日密集单点事件按阈值聚合（不产生 +1 项），短时区间转点胶囊且轨道零重叠', () => {
  const now = Date.parse('2026-11-01T04:00:00Z')
  const model = buildTimeline({
    startDay: '2026-10-29',
    daysCount: 14,
    now,
    timeZone: 'Asia/Shanghai',
    clusterPointThreshold: 2,
    entries: [
      // 11-02 有 5 条单点 -> 保留 2 条 + 聚合 3 条（>= 2）
      entry(1, '2026-11-02T02:00:00', null, { kind: 'activity' }),
      entry(2, '2026-11-02T03:00:00', null, { kind: 'activity' }),
      entry(3, '2026-11-02T04:00:00', null, { kind: 'activity' }),
      entry(4, '2026-11-02T05:00:00', null, { kind: 'deadline' }),
      entry(5, '2026-11-02T06:00:00', null, { kind: 'broadcast' }),
      // 11-05 只有 3 条单点（超出 1 条） -> 不应折叠成 "+1 项"，全部直接展开
      entry(6, '2026-11-05T02:00:00', null, { kind: 'activity' }),
      entry(7, '2026-11-05T03:00:00', null, { kind: 'activity' }),
      entry(8, '2026-11-05T04:00:00', null, { kind: 'activity' }),
      // 4 小时短直播 -> 转为可读点胶囊（不渲染单字切片）
      entry(9, '2026-11-01T08:00:00', '2026-11-01T12:00:00', { kind: 'broadcast' }),
    ],
  })

  assert.equal(model.totalBars, 9)
  const lane = model.lanes[0]!
  assert.equal(lane.totalCount, 9)
  const clusters = lane.bars.filter(b => b.clusterEntries)
  assert.equal(clusters.length, 1)
  assert.equal(clusters[0]!.clusterDay, '2026-11-02')
  assert.equal(clusters[0]!.clusterEntries!.length, 3)

  const shortBroadcast = lane.bars.find(b => b.entry.id === 9)!
  assert.equal(shortBroadcast.isPoint, true)
  assert.ok(shortBroadcast.maxWidthPct && shortBroadcast.maxWidthPct > 20)

  // 同轨道内任意两条点胶囊在水平占位百分比上必须严格不重叠
  for (let i = 0; i < lane.bars.length; i++) {
    for (let j = i + 1; j < lane.bars.length; j++) {
      const a = lane.bars[i]!
      const b = lane.bars[j]!
      if (a.track !== b.track) continue
      const aStart = a.isPoint && a.alignRight ? a.leftPct - (a.maxWidthPct ?? 0) : a.leftPct
      const aEnd = a.isPoint ? (a.alignRight ? a.leftPct : a.leftPct + (a.maxWidthPct ?? 0)) : a.leftPct + a.widthPct
      const bStart = b.isPoint && b.alignRight ? b.leftPct - (b.maxWidthPct ?? 0) : b.leftPct
      const bEnd = b.isPoint ? (b.alignRight ? b.leftPct : b.leftPct + (b.maxWidthPct ?? 0)) : b.leftPct + b.widthPct
      assert.ok(aEnd <= bStart || bEnd <= aStart, `track ${a.track} overlap: [${aStart},${aEnd}] vs [${bStart},${bEnd}]`)
    }
  }
})

test('个人打卡状态规范化与登录合并保留本地数据', () => {
  assert.equal(makeCodeKey(' wuwa2026 ', 'WuWa'), 'wuwa:WUWA2026')
  const normalized = normalizeCalendarState({
    claimed_codes: ['wuwa:A', 'wuwa:A', '', 123],
    completed_schedules: [5, -1, 5, 1.5, 9],
    timezone: 'Invalid/Zone',
  })
  assert.deepEqual(normalized, {
    claimed_codes: ['wuwa:A'],
    completed_schedules: [5, 9],
    timezone: 'Asia/Shanghai',
  })

  const { merged, dirty } = mergeCalendarStates(
    { claimed_codes: ['wuwa:LOCAL'], completed_schedules: [10], timezone: 'Asia/Tokyo' },
    { claimed_codes: ['hsr:REMOTE'], completed_schedules: [20], timezone: 'Asia/Shanghai' },
  )
  assert.equal(dirty, true)
  assert.deepEqual(merged, {
    claimed_codes: ['hsr:REMOTE', 'wuwa:LOCAL'],
    completed_schedules: [20, 10],
    timezone: 'Asia/Tokyo',
  })
})

test('全天日程的有效结束时刻包含结束日当天，时间轴与详情倒计时口径一致', () => {
  const allDay = entry(9, '2026-11-05T16:00:00', '2026-12-05T16:00:00', { all_day: true })
  const shanghai = effectiveScheduleBounds(allDay, 'Asia/Shanghai')!
  assert.equal(shanghai.isPoint, false)
  // 上海 2026-11-06 00:00 ~ 2026-12-07 00:00（包含 12-06 全天）
  assert.equal(new Date(shanghai.startMs).toISOString(), '2026-11-05T16:00:00.000Z')
  assert.equal(new Date(shanghai.endMs!).toISOString(), '2026-12-06T16:00:00.000Z')
})

test('兑换码来源徽章、区服与三层有效期展示逻辑', () => {
  assert.deepEqual(codeSourceBadge({ source_kind: 'official', source_count: 1 }), { label: '官方', tone: 'official' })
  assert.deepEqual(codeSourceBadge({ source_kind: 'community', source_count: 1 }), { label: '社区整理', tone: 'community' })
  assert.deepEqual(codeSourceBadge({ source_kind: 'community', source_count: 3 }), { label: '×3 确认', tone: 'verified' })

  assert.equal(codeServerLabel('cn'), '国服')
  assert.equal(codeServerLabel('global'), '国际服')
  assert.equal(codeServerLabel(null), null)

  const now = Date.parse('2026-11-25T03:00:00Z')
  // 预计过期且不足 24h -> urgent=true
  const est = formatCodeExpiry(
    { expires_at: '2026-11-25T15:59:00', expiry_estimated: true },
    'Asia/Shanghai',
    now,
  )
  assert.equal(est.urgent, true)
  assert.equal(est.estimated, true)
  assert.equal(est.text, '预计 11-25 23:59 过期（前瞻短效）')

  // 无有效期 -> 诚实展示整理日期
  const unknown = formatCodeExpiry(
    { expires_at: null, published_at: '2026-11-24T06:35:00' },
    'Asia/Shanghai',
    now,
  )
  assert.equal(unknown.urgent, false)
  assert.equal(unknown.text, '11-24 整理 · 未注明有效期')
})
