import { test } from 'node:test'
import assert from 'node:assert/strict'
import { commandIndex, commandMatches, editionProgress, validCode } from '../app/utils/workbench.ts'
import { normalizeCalendarState, mergeCalendarStates } from '../app/utils/calendar-state.ts'
import { MONITOR_KINDS, MONITOR_SCENARIOS } from '../app/utils/lexicon.ts'

test('常玩视角去重，账号已有选择优先，切回全部仍保留选择', () => {
  const local = normalizeCalendarState({ favorites: { games: ['wuwa', 'wuwa', null], enabled: true } })
  const remote = normalizeCalendarState({ favorites: { games: ['hsr'], enabled: false } })
  assert.deepEqual(local.favorites, { games: ['wuwa'], enabled: true })
  assert.deepEqual(mergeCalendarStates(local, remote).merged.favorites, remote.favorites)
  assert.equal(mergeCalendarStates(local, normalizeCalendarState({})).dirty, true)
  assert.equal(normalizeCalendarState({ favorites: { games: [], enabled: true } }).favorites?.enabled, false)
})

test('仅显示有效兑换码，周期天数向上取整', () => {
  const now = Date.now()
  const iso = (delta: number) => new Date(now + delta).toISOString()
  const code = { code: 'GO', expires_at: null, created_at: iso(-15 * 86400000), url: null }
  assert.equal(validCode(code, now), false)
  assert.equal(validCode({ ...code, expires_at: iso(1) }, now), true)
  assert.equal(validCode({ ...code, expires_at: iso(0) }, now), false)
  assert.equal(validCode({ ...code, published_at: iso(-1) }, now), true)
  assert.deepEqual(editionProgress(iso(-1000), iso(1000), now), { days: 1, percent: 50 })
  assert.equal(editionProgress(null, undefined, now), null)
})

test('快捷搜索兼容全角、多个关键词和键盘循环选择', () => {
  assert.ok(commandMatches('鸣潮 Ｖ４.０', '鸣潮 v4.0 永明的烬焰'))
  assert.equal(commandMatches('星穹', '鸣潮'), false)
  assert.equal(commandIndex(-1, -1, 3), 2)
  assert.equal(commandIndex(2, 1, 3), 0)
  assert.equal(commandIndex(0, -1, 0), -1)
})

test('场景模板仅指向已支持的监控类型', () => {
  for (const scenario of MONITOR_SCENARIOS) assert.ok(MONITOR_KINDS.some(k => k.key === scenario.key))
})
