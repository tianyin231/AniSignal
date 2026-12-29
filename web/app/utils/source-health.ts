import type { PublicSource } from '../composables/usePublicApi'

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
  const buckets = new Map<string, PublicSource[]>()
  for (const item of items) {
    if (failing.includes(item)) continue
    const key = item.community ?? ''
    buckets.set(key, [...(buckets.get(key) ?? []), item])
  }
  const groups: SourceGroup[] = [...buckets].map(([key, list]) => ({
    key,
    items: [...list].sort((a, b) => Number(b.enabled) - Number(a.enabled)),
    latest: newest(list),
  }))
  return { failing, groups, healthy: enabled.length - failing.length, total: items.length, latest: newest(enabled) }
}
