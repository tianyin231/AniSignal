import assert from 'node:assert/strict'
import test from 'node:test'
import { columnPeriod, defaultEdition, compactMetric, editionDates, scheduleStatus, columnDays, releaseGroups, versionLabel, type ColumnEntry, type ColumnItem } from '../app/utils/columns.ts'

test('往期版本按游戏隔离，按版号排序并支持游戏名、版号与版本名组合检索', () => {
  const labels = new Map([['wuwa', '鸣潮'], ['hsr', '崩坏星穹铁道']])
  const entries = [
    { kind: 'version', community: 'wuwa', name: '4.9' },
    { kind: 'version', community: 'wuwa', name: '4.10', subtitle: '向海而行' },
    { kind: 'version', community: 'hsr', name: '4.9' },
    { kind: 'source', community: 'wuwa', name: '站点' },
    { kind: 'version', community: 'wuwa', name: '4.9.1' },
  ] as ColumnEntry[]
  const groups = releaseGroups(entries, labels)
  assert.deepEqual(groups.get('wuwa')?.map(c => c.name), ['4.10', '4.9.1', '4.9'])
  assert.equal(groups.get('hsr')?.length, 1)
  assert.deepEqual(releaseGroups(entries, labels, '鸣潮 Ｖ4.10 向海').get('wuwa'), [entries[1]])
  assert.equal(releaseGroups(entries, labels, '星穹 向海').size, 0)
  assert.equal(entries[0]!.name, '4.9')
})

test('时间线按北京时间跨日，同日保持后端顺序', () => {
  const items = [
    { id: 3, at: '2026-08-01T16:10:00' },
    { id: 2, at: '2026-08-01T16:10:00' },
    { id: 1, at: '2026-08-01T15:59:59' },
  ] as ColumnItem[]
  const days = columnDays(items)
  assert.deepEqual(days.map(d => d.date), ['2026/08/02', '2026/08/01'])
  assert.deepEqual(days[0]!.entries.map(e => [e.time, e.id]), [['00:10', 3], ['00:10', 2]])
  assert.equal(days[1]!.entries[0]!.time, '23:59')
  assert.deepEqual(columnDays([]), [])
})

test('版本内容标签区分官方公告和社区解读', () => {
  const official = (title: string) => versionLabel({ title, official: true })
  assert.equal(official('Version 4.8 Special Program'), '前瞻')
  assert.equal(official('4.8版本活动问题修复'), '问题处理')
  assert.equal(official('4.8版本限时唤取活动'), '卡池')
  assert.equal(official('4.8版本更新公告'), '更新维护')
  assert.equal(versionLabel({ title: '4.8版本更新公告解读', official: false }), '社区')
})

test('主版本优先，隔离零散记录和官方日期区间', () => {
  const items = [
    { kind: 'version', community: 'wuwa', name: '5.5', sparse: true },
    { kind: 'version', community: 'wuwa', name: '4.8', status: 'active', first_at: '2026-01-01T16:00:00', last_at: '2026-01-03T16:00:00' },
    { kind: 'version', community: 'wuwa', name: '4.9', status: 'archived' },
  ] as ColumnEntry[]
  assert.deepEqual(releaseGroups(items, new Map()).get('wuwa')?.map(c => c.name), ['4.8', '4.9', '5.5'])
  assert.equal(editionDates(items[1]!), '2026/01/02 – 01/04')
})

test('日程倒计时、截止、全天和未知结束时间', () => {
  const now = Date.now()
  const status = (start: number, end?: number, kind = 'activity', all_day = false) => scheduleStatus({
    start_at: new Date(now + start).toISOString(), end_at: end == null ? null : new Date(now + end).toISOString(),
    kind, all_day, id: 1, content_id: 1, delayed: false, url: null, title: '活动',
  }, now)
  assert.equal(status(3600000), '1时后')
  assert.equal(status(-100, 100), '进行中')
  assert.equal(status(-100, -1), '已结束')
  assert.equal(status(-100), '已开始')
  assert.equal(status(-86400001, undefined, 'broadcast'), '已结束')
  assert.equal(status(-86400001, undefined, 'maintenance'), '已结束')
  assert.equal(status(0, undefined, 'deadline'), '已截止')
  assert.equal(status(0, undefined, 'activity', true), '进行中')
})

test('预热版本按上线时间排在进行中版本之前', () => {
  const entries = [
    { kind: 'version', community: 'wuwa', name: '3.8', status: 'active', launch_at: '2026-11-25T16:00:00' },
    { kind: 'version', community: 'wuwa', name: '4.0', status: 'upcoming', launch_at: '2026-12-21T16:00:00' },
    { kind: 'version', community: 'wuwa', name: '3.7', status: 'archived', first_at: '2026-10-01T00:00:00' },
  ] as ColumnEntry[]
  const sorted = releaseGroups(entries, new Map()).get('wuwa')!
  assert.deepEqual(sorted.map(c => c.name), ['4.0', '3.8', '3.7'])
  assert.equal(defaultEdition(sorted).name, '3.8')
  assert.equal(defaultEdition(sorted.filter(c => c.status !== 'active')).name, '4.0')
  assert.equal(columnPeriod(entries[1]!), '预计 12/22 上线')
  assert.equal(columnPeriod({ ...entries[0]!, end_at: '2027-01-06T16:00:00', end_estimated: false }), '11/26 上线 · 至 2027/01/07')
  assert.equal(columnPeriod({ ...entries[0]!, end_at: '2027-01-06T16:00:00', end_estimated: true }), '11/26 上线 · 预计至 2027/01/07')
  assert.equal(compactMetric(284321), '28.4万')
  assert.equal(compactMetric(1108), '1,108')
})
