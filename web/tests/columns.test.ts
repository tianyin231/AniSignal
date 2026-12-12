import assert from 'node:assert/strict'
import test from 'node:test'
import { columnDays, releaseGroups, versionLabel, type ColumnEntry, type ColumnItem } from '../app/utils/columns.ts'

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
