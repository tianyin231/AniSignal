import test from 'node:test'
import assert from 'node:assert/strict'
import { parseCommitTitle, plainNotes, selectProjectCommits, type ProjectCommit } from '../app/utils/project.ts'
import { matchesTargetFilter, sourceHealth } from '../app/utils/source-health.ts'
import type { PublicSource } from '../app/composables/usePublicApi'

const source = (name: string, extra: Partial<PublicSource> = {}): PublicSource => ({
  name, platform: 'bilibili', target_type: 'account_videos', enabled: true, last_success_at: null, consecutive_failures: 0, community: 'wuwa', ...extra,
})

test('提交标题拆成类型与正文，不合约定的原样保留', () => {
  assert.deepEqual(parseCommitTitle('fix(web): 修复活动时间轴'), { type: 'fix', label: '修复', text: '修复活动时间轴' })
  assert.deepEqual(parseCommitTitle('release: v1.19.0（AniSignal）'), { type: 'release', label: '发布', text: 'v1.19.0（AniSignal）' })
  assert.equal(parseCommitTitle('feat!: 破坏性变更').label, '新增')
  assert.equal(parseCommitTitle('chore: 升级依赖').label, '维护')
  assert.deepEqual(parseCommitTitle('Merge branch main'), { type: 'other', label: '更新', text: 'Merge branch main' })
  assert.equal(parseCommitTitle('fix: ').text, 'fix: ')
})

test('发布说明去掉 Markdown 标记，保留文字与换行', () => {
  assert.equal(plainNotes('## 主要更新\r\n\r\n\r\n- **网页监测**：新增 `page_watch`，见 [说明](https://example.com/a)'), '主要更新\n\n· 网页监测：新增 page_watch，见 说明')
  assert.equal(plainNotes('2 * 3 * 4 与 a_b_c 不受影响'), '2 * 3 * 4 与 a_b_c 不受影响')
})

test('开源更新流在全部视图限制单个插件条数防刷屏，切到单仓后展示完整记录', () => {
  const mk = (sha: string, day: number): ProjectCommit => ({
    sha, url: `https://github.com/x/y/commit/${sha}`, title: `fix: ${sha}`, body: null,
    committed_at: `2026-12-${String(day).padStart(2, '0')}T10:00:00Z`,
    author: { name: 'dev', url: null, avatar_url: null },
  })
  const repos = [
    { key: 'anisignal' as const, primary: true, commits: [mk('m1', 10), mk('m2', 9), mk('m3', 8)] },
    { key: 'plugin' as const, primary: false, commits: [mk('p1', 20), mk('p2', 19), mk('p3', 18), mk('p4', 17)] },
    { key: 'maibot' as const, primary: false, commits: [mk('b1', 16), mk('b2', 15), mk('b3', 14)] },
  ]
  const all = selectProjectCommits(repos, 'all', 15, 2)
  assert.deepEqual(all.map(c => c.sha), ['p1', 'p2', 'b1', 'b2', 'm1', 'm2', 'm3'])
  const onlyPlugin = selectProjectCommits(repos, 'plugin', 15, 2)
  assert.deepEqual(onlyPlugin.map(c => c.sha), ['p1', 'p2', 'p3', 'p4'])
})

test('来源健康：异常按失败次数排前，停用的不算异常也不计入正常', () => {
  const now = Date.now()
  const at = (minutes: number) => new Date(now - minutes * 60_000).toISOString().slice(0, 19)
  const health = sourceHealth([
    source('甲', { last_success_at: at(30) }),
    source('乙', { consecutive_failures: 2, last_success_at: at(5) }),
    source('丙', { consecutive_failures: 9, community: 'hsr' }),
    source('丁', { enabled: false, consecutive_failures: 4, last_success_at: at(1) }),
    source('己'),
    source('戊', { last_success_at: at(10) }),
  ])
  assert.deepEqual(health.failing.map(item => item.name), ['丙', '乙'])
  assert.deepEqual(health.groups.map(group => [group.key, group.items.map(item => item.name)]), [['wuwa', ['甲', '己', '戊', '丁']]])
  assert.equal(health.healthy, 2)
  assert.equal(health.pending, 1)
  assert.equal(health.disabled, 1)
  assert.equal(health.total, 6)
  assert.equal(health.latest, at(5))
  assert.equal(health.groups[0]!.latest, at(10))
  assert.deepEqual(sourceHealth([]), { failing: [], groups: [], healthy: 0, pending: 0, disabled: 0, total: 0, latest: null })
})


test('信源诊断仅展示启用目标，待首次、异常和停用不会混入无变化', () => {
  const active = { enabled: true, consecutive_failures: 0, last_error: null, last_success_at: new Date().toISOString(),
    weekly_unchanged: true, weekly_filtered_all: 20, weekly_slow_seconds: 32 }
  for (const filter of ['all', 'unchanged', 'filtered', 'slow'] as const) assert.ok(matchesTargetFilter(active, filter))
  const pending = { ...active, last_success_at: null }
  const partial = { ...active, last_error: '部分条目解析失败' }
  const paused = { ...active, enabled: false }
  for (const row of [pending, partial, paused]) assert.equal(matchesTargetFilter(row, 'unchanged'), false)
  assert.ok(matchesTargetFilter(pending, 'pending'))
  assert.ok(matchesTargetFilter(partial, 'issues'))
  assert.ok(matchesTargetFilter(paused, 'paused'))
  assert.equal(matchesTargetFilter(paused, 'filtered'), false)
})
