import type { PublicSource } from '../composables/usePublicApi'

import type { CollectTarget } from './admin-types'

export const targetFilters = [
  ['all', '全部状态'],
  ['issues', '采集异常'],
  ['unchanged', '近 7 天无变化'],
  ['filtered', '全部过滤'],
  ['slow', '采集耗时较长'],
  ['pending', '待首次采集'],
  ['paused', '已停用'],
] as const
export type TargetFilter = typeof targetFilters[number][0]

type HealthFields = Pick<CollectTarget, 'enabled' | 'last_success_at' | 'consecutive_failures' | 'last_error'
  | 'weekly_unchanged' | 'weekly_filtered_all' | 'weekly_slow_seconds'>

export function matchesTargetFilter(item: HealthFields, filter: TargetFilter): boolean {
  if (filter === 'all') return true
  if (filter === 'paused') return !item.enabled
  if (!item.enabled) return false
  const failed = item.consecutive_failures > 0 || Boolean(item.last_error)
  switch (filter) {
    case 'issues': return failed
    case 'pending': return !failed && !item.last_success_at
    case 'unchanged': return !failed && !!item.last_success_at && !!item.weekly_unchanged
    case 'filtered': return !!item.weekly_filtered_all
    case 'slow': return !!item.weekly_slow_seconds
  }
}

export interface SourceGroup {
  key: string
  items: PublicSource[]
  /** 组内最近一次成功采集 */
  latest: string | null
}

const newest = (items: PublicSource[]) => items.reduce<string | null>((latest, item) =>
  item.last_success_at && (!latest || item.last_success_at > latest) ? item.last_success_at : latest, null)

/** 来源健康的展示顺序：异常的单独拎出（失败次数多的在前），其余按分区归组；停用的留在组内末尾，不计入异常。 */
export function sourceHealth(items: PublicSource[]) {
  const enabled = items.filter(item => item.enabled)
  const failing = enabled.filter(item => item.consecutive_failures > 0)
    .sort((a, b) => b.consecutive_failures - a.consecutive_failures)
  const pending = enabled.filter(item => !item.last_success_at && !item.consecutive_failures).length
  const buckets = new Map<string, PublicSource[]>()
  for (const item of items) {
    if (item.enabled && item.consecutive_failures > 0) continue
    const key = item.community ?? ''
    const bucket = buckets.get(key)
    if (bucket) bucket.push(item)
    else buckets.set(key, [item])
  }
  const groups: SourceGroup[] = [...buckets].map(([key, list]) => ({
    key,
    items: [...list].sort((a, b) => Number(b.enabled) - Number(a.enabled)),
    latest: newest(list.filter(item => item.enabled)),
  }))
  return {
    failing, groups, pending, healthy: enabled.length - failing.length - pending,
    disabled: items.length - enabled.length, total: items.length, latest: newest(enabled),
  }
}
