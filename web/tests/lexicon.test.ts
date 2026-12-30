import test from 'node:test'
import assert from 'node:assert/strict'
import {
  ADMIN_NAV_GROUPS,
  aiCallStatus,
  ADMIN_PLATFORM_LABELS,
  CUSTOM_KIND_LABELS,
  INTENT_PRESETS,
  INTENT_SCOPE_LABELS,
  INTENT_SENSITIVITY_META,
  MONITOR_GROUPS,
  MONITOR_KINDS,
  PLATFORM_META,
  REPORT_PERIOD_LABELS,
  TARGET_TYPE_LABELS,
  WEBHOOK_MODE_LABELS,
  WEBHOOK_PROVIDER_LABELS,
  platformLabel,
  platformRegion,
  tierLabel,
  webExtractorLabel,
} from '../app/utils/lexicon.ts'
import { customFeedBadge, customKindLabel, pageAlertFilters, pageAlertError } from '../app/utils/custom-feeds.ts'

test('核心平台与目标类型遵循统一书面规范', () => {
  assert.equal(platformLabel('bilibili'), 'B 站')
  assert.equal(platformLabel('rss'), 'RSS 订阅')
  assert.equal(platformLabel('web_page'), '网页监测')
  assert.equal(platformLabel('github'), 'GitHub')
  assert.equal(platformLabel('game_official'), '游戏官网')
  assert.equal(ADMIN_PLATFORM_LABELS.rss, 'RSS 订阅')
  assert.equal(ADMIN_PLATFORM_LABELS.github, 'GitHub')
  assert.equal(ADMIN_PLATFORM_LABELS.game_official, '游戏官网')
  assert.equal(TARGET_TYPE_LABELS.page_watch, '单页变更')
  assert.equal(TARGET_TYPE_LABELS.list_watch, '列表更新')
  assert.equal(TARGET_TYPE_LABELS.releases, '版本发布')
  assert.equal(TARGET_TYPE_LABELS.trending, '趋势榜单')
  assert.equal(TARGET_TYPE_LABELS.feed, 'RSS 订阅')
})

test('定制监控类型统一且所有监控项都归属有效分组', () => {
  const groupKeys = new Set(MONITOR_GROUPS.map(g => g.key))
  for (const kind of MONITOR_KINDS) {
    assert.ok(groupKeys.has(kind.group), `未知分组: ${kind.group}`)
    assert.ok(kind.platform in PLATFORM_META, `未知平台: ${kind.platform}`)
    assert.ok(kind.desc.length > 0 && kind.desc.length <= 16, `决策副标过长: ${kind.desc}`)
  }
  assert.equal(customKindLabel('page_watch'), '单页变更')
  assert.equal(customKindLabel('list_watch'), '列表更新')
  assert.equal(customKindLabel('gh_releases'), 'GitHub 版本')
  assert.equal(customKindLabel('feed'), 'RSS 订阅')
  assert.equal(CUSTOM_KIND_LABELS.uid, 'B 站 UP 主')
  assert.equal(customFeedBadge('web_page').label, '网页监测')
  assert.equal(customFeedBadge('github').short, 'GH')
  assert.equal(customFeedBadge('rss').label, 'RSS 订阅')
})

test('收录策略、区域与网页解析模式映射准确', () => {
  assert.equal(tierLabel('core'), '全部收录')
  assert.equal(tierLabel('general'), '条件筛选')
  assert.equal(platformRegion('kuro_global'), '国际服')
  assert.equal(platformRegion('web_page'), '通用')
  assert.equal(webExtractorLabel('trafilatura'), '正文提取')
  assert.equal(webExtractorLabel('css_selector'), '指定区域')
  assert.equal(webExtractorLabel('list_discovery'), '列表解析')
})

test('后台分组导航包含 4 组且路径无重复', () => {
  assert.equal(ADMIN_NAV_GROUPS.length, 4)
  const paths = ADMIN_NAV_GROUPS.flatMap(g => g.items.map(i => i.to))
  assert.equal(paths.length, 13)
  assert.equal(new Set(paths).size, 13)
})

test('周期报告、语义意图与 Webhook 术语映射完整', () => {
  assert.equal(REPORT_PERIOD_LABELS.daily, '日报')
  assert.equal(REPORT_PERIOD_LABELS.weekly, '周报')
  assert.equal(WEBHOOK_MODE_LABELS.reports, '仅接收周期报告')
  assert.equal(WEBHOOK_MODE_LABELS.intents, '仅语义意图命中')
  assert.equal(WEBHOOK_PROVIDER_LABELS.feishu, '飞书')
  assert.equal(WEBHOOK_PROVIDER_LABELS.generic, '通用 JSON')
  assert.equal(INTENT_SENSITIVITY_META.balanced.label, '平衡')
  assert.equal(INTENT_SCOPE_LABELS.official, '仅官方')
  assert.ok(INTENT_PRESETS.length >= 3)
  for (const preset of INTENT_PRESETS) {
    assert.ok(preset.title.length > 0 && preset.prompt.length >= 10)
  }
})


test('单页变更的提醒词只随单页提交，去空去重后校验长度', () => {
  const rule = { alertWhen: 'appears' as const, alertText: '  开放报名, 售票，开放报名\n' }
  assert.deepEqual(pageAlertFilters('page_watch', rule), { alert_when: 'appears', alert_terms: ['开放报名', '售票'] })
  assert.deepEqual(pageAlertFilters('list_watch', rule), {})
  assert.deepEqual(pageAlertFilters('page_watch', { ...rule, alertWhen: 'any' }), {})
  assert.ok(pageAlertError('page_watch', { ...rule, alertText: '，' }))
  assert.ok(pageAlertError('page_watch', { ...rule, alertText: '字'.repeat(65) }))
  assert.equal(pageAlertError('page_watch', rule), '')
  assert.equal(pageAlertError('feed', { ...rule, alertText: '' }), '')
})


test('调用等待、结果待核对与校验失败单独标记', () => {
  assert.equal(aiCallStatus('ok').label, '成功')
  assert.equal(aiCallStatus('deferred').label, '已暂缓')
  assert.equal(aiCallStatus('pending').label, '处理中')
  assert.equal(aiCallStatus('unknown').label, '结果待核对')
  assert.equal(aiCallStatus('invalid').label, '校验未通过')
  assert.equal(aiCallStatus('failed').label, '失败')
  assert.equal(aiCallStatus('new_status').label, '状态未知')
})
