/** 日历和专栏默认聚合，来源专栏仍允许显式指定主题分区。 */
export function routeScope(path: string, query: string, key: string, domain?: string, gameOnly = false) {
  if (query === 'all' || (!query && ['/', '/calendar', '/columns', '/search'].includes(path))) return 'all'
  if ((gameOnly || /^\/(official|events|products|steam|calendar)(\/|$)/.test(path)) && (domain === 'news' || domain === 'feed')) return 'all'
  return key
}
