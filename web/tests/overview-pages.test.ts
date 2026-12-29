import test from 'node:test'
import assert from 'node:assert/strict'
import { parseCommitTitle, plainNotes } from '../app/utils/project.ts'
import { sourceHealth } from '../app/utils/source-health.ts'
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

test('来源健康：异常按失败次数排前，停用的不算异常也不计入正常', () => {
  const now = Date.now()
  const at = (minutes: number) => new Date(now - minutes * 60_000).toISOString().slice(0, 19)
  const health = sourceHealth([
    source('甲', { last_success_at: at(30) }),
    source('乙', { consecutive_failures: 2, last_success_at: at(5) }),
    source('丙', { consecutive_failures: 9, community: 'hsr' }),
    source('丁', { enabled: false, consecutive_failures: 4 }),
    source('戊', { last_success_at: at(10) }),
  ])
  assert.deepEqual(health.failing.map(item => item.name), ['丙', '乙'])
  assert.deepEqual(health.groups.map(group => [group.key, group.items.map(item => item.name)]), [['wuwa', ['甲', '戊', '丁']]])
  assert.equal(health.healthy, 2)
  assert.equal(health.total, 5)
  assert.equal(health.latest, at(5))
  assert.equal(health.groups[0]!.latest, at(10))
  assert.deepEqual(sourceHealth([]), { failing: [], groups: [], healthy: 0, total: 0, latest: null })
})
