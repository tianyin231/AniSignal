import test from 'node:test'
import assert from 'node:assert/strict'
import { beijingParts, compactTime, elapsedTime, fmtRemaining, homeChanges, ongoingActivities, relativeDay, relativeTime, toTimestamp, upNextItems, weekAgenda } from '../app/utils/schedule.ts'
import type { CalendarEntry } from '../app/composables/usePublicApi'

function entry(id: number, start_at: string | null, end_at: string | null, extra: Partial<CalendarEntry> = {}): CalendarEntry {
  return { id, content_id: id, title: `活动 ${id}`, kind: 'activity', start_at, end_at, all_day: false, delayed: false, url: null, ...extra }
}

test('首页优先展示截止、原文修订和周边各一条，排除已过期和未开始的活动', () => {
  const now = Date.now()
  const at = (hours: number) => new Date(now + hours * 3600000).toISOString()
  const calendar = {
    ongoing: [entry(1, at(-10), at(47)), entry(2, at(-12), at(-1)), entry(3, at(-2), at(49))],
    upcoming: [entry(4, at(3), null, { kind: 'deadline' }), entry(5, at(2), at(4))],
    recent: [], ended: [],
  }
  const changes = {
    revisions: [{ content_id: 6, title: '更新', community: 'wuwa', parsed_at: at(-2), change_label: '标题变更' }],
    products: [{ slug: 'key', name: '键盘', community: 'wuwa', updated_at: at(-3), label: '开始发货' }],
  }
  assert.deepEqual(homeChanges(calendar, changes, now).map(x => x.to),
    ['/contents/4', '/contents/6#revisions', '/products/key', '/contents/1'])
  assert.deepEqual(homeChanges(null, null, now), [])
})

// 2026-10-18 18:20 北京时间
const NOW = toTimestamp('2026-10-18T10:20:00')

test('进行中活动按结束时间排序，进度与剩余时间按北京时间计算', () => {
  const list = ongoingActivities([
    entry(1, '2026-10-15T02:00:00', '2026-11-01T01:59:00'),
    entry(2, '2026-10-07T20:00:00', '2026-10-21T19:59:00', { kind: 'pool' }),
    entry(3, '2026-10-19T00:00:00', '2026-10-25T00:00:00'), // 尚未开始
    entry(4, '2026-10-01T00:00:00', null), // 结束时间未知
  ], NOW)
  assert.deepEqual(list.map(item => item.entry.id), [2, 1])
  assert.equal(list[0]!.percent, 76)
  assert.equal(fmtRemaining(list[0]!.remainingMs), '3天9时')
  assert.equal(list[0]!.endingSoon, true)
  assert.equal(list[1]!.percent, 20)
  assert.equal(list[1]!.endingSoon, false)
})

test('剩余时长文案', () => {
  assert.equal(fmtRemaining(0), '已结束')
  assert.equal(fmtRemaining(30_000), '1分')
  assert.equal(fmtRemaining(5 * 3_600_000 + 20 * 60_000), '5时20分')
  assert.equal(fmtRemaining(2 * 86_400_000), '2天')
})

test('北京日历日的相对日期与星期', () => {
  assert.equal(relativeDay(toTimestamp('2026-10-18T15:59:00'), NOW), '今天')
  assert.equal(relativeDay(toTimestamp('2026-10-18T16:00:00'), NOW), '明天')
  assert.equal(relativeDay(toTimestamp('2026-10-20T15:59:59'), NOW), '2 天后')
  const parts = beijingParts(toTimestamp('2026-10-20T15:59:59'))
  assert.deepEqual([parts.month, parts.day, parts.weekday, parts.hm], [10, 20, '周二', '23:59'])
})

test('即将到来合并日程与兑换码，跳过已过去的项目并按时间截断', () => {
  const items = upNextItems(
    {
      ongoing: [],
      recent: [],
      ended: [],
      upcoming: [
        entry(10, '2026-10-23T12:00:00', null, { kind: 'deadline', title: '互动抽奖截止' }),
        entry(11, '2026-10-21T20:00:00', null, { title: '标准寻访更新' }),
        entry(12, '2026-10-17T00:00:00', null, { title: '已经开始' }),
      ],
    },
    [{ code: 'WUWA2026', expires_at: '2026-10-19T15:59:00', created_at: '2026-10-15T00:00:00', url: null }],
    NOW,
    2,
  )
  assert.deepEqual(items.map(item => item.title), ['兑换码 WUWA2026', '标准寻访更新'])
  assert.equal(items[1]!.kind, '活动开始')
})

test('相对时间按分钟、小时、天递进，超过 30 天回到日期', () => {
  const now = Date.parse('2026-11-01T12:00:00Z')
  assert.equal(relativeTime(now - 20_000, now), '刚刚')
  assert.equal(relativeTime(now + 60_000, now), '刚刚')
  assert.equal(relativeTime(now - 12 * 60_000, now), '12 分钟前')
  assert.equal(relativeTime(now - 3 * 3600_000, now), '3 小时前')
  assert.equal(relativeTime(now - 5 * 86400_000, now), '5 天前')
  assert.equal(relativeTime(Date.parse('2026-09-01T12:00:00Z'), now), '09/01')
  assert.equal(relativeTime(Number.NaN, now), '')
})

test('未来一周按北京日期归组，窗口外计入其后数量', () => {
  const base = Date.UTC(2030, 0, 1, 4) // 北京时间 2030/01/01 12:00
  const at = (hours: number) => new Date(base + hours * 3_600_000).toISOString()
  const entry = (id: number, kind: string, start: number, end: number | null) =>
    ({ id, content_id: id, title: `t${id}`, kind, start_at: at(start), end_at: end === null ? null : at(end), all_day: false, delayed: false, url: null })
  const calendar = {
    ongoing: [entry(1, 'activity', -48, 30), entry(2, 'pool', -48, 24 * 12)],
    upcoming: [entry(3, 'broadcast', 6, 8), entry(4, 'deadline', 13, null)],
    recent: [], ended: [],
  }
  const { days, later } = weekAgenda(calendar, [{ code: 'ABC', expires_at: at(1) }] as never, base)
  assert.equal(days.length, 7)
  assert.deepEqual(days[0]!.items.map(i => i.kind), ['兑换码到期', '直播开始'])
  assert.deepEqual(days[1]!.items.map(i => i.kind), ['截止', '活动结束'])
  assert.equal(later, 1)
})

test('紧凑时间只省略可由当天推断的部分', () => {
  const now = Date.UTC(2030, 0, 2, 4)
  assert.equal(compactTime('2030/01/02 09:05', now), '今天 09:05')
  assert.equal(compactTime('2030/01/01 23:59', now), '昨天 23:59')
  assert.equal(compactTime('2029/12/30 08:00', now), '2029/12/30 08:00')
  assert.equal(compactTime('2030/01/20 08:00', now), '01/20 08:00')
  assert.equal(compactTime('发布时间未知', now), '发布时间未知')
})


test('投递诊断不推算缺失或倒置的耗时', () => {
  const start = new Date()
  const after = (seconds: number) => new Date(start.getTime() + seconds * 1000).toISOString().slice(0, -1)
  assert.equal(elapsedTime(after(0), null), '')
  assert.equal(elapsedTime(after(2), after(1)), '')
  assert.equal(elapsedTime(after(0), after(7)), '7 秒')
  assert.equal(elapsedTime(after(0), after(120)), '2 分钟')
  assert.equal(elapsedTime(after(0), after(4100)), '1 小时 8 分')
})
