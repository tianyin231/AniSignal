import type { ApiProduct, ApiProductSignal, FulfillmentSnapshot } from '~/composables/usePublicApi'
import { fmtTime } from './admin-types.ts'

type SortableProduct = Pick<ApiProduct, 'id' | 'monitor_status'> & { fulfillment: Pick<FulfillmentSnapshot, 'updated_at'> }

/** 履约信号的新变化优先；没有信号的商品放在后面。 */
export function sortProductsBySignal<T extends SortableProduct>(items: T[]): T[] {
  const time = (product: T) => Date.parse(product.fulfillment.updated_at || '') || 0
  const rank = (product: T) => product.monitor_status === 'archived' ? 1 : 0
  return [...items].sort((left, right) => rank(left) - rank(right) || time(right) - time(left) || right.id - left.id)
}

/** 采纳方式与证据状态分开，自动结论不能标成人工确认。 */
export function productSignalReviewLabel(signal: Pick<ApiProductSignal, 'review_status' | 'review_method'>) {
  if (signal.review_status === 'verified') {
    return { ai: '自动采纳', rule: '官方来源', manual: '人工确认', pending: '已采纳' }[signal.review_method || 'pending']
  }
  return { candidate: '自动跟踪', rejected: '已驳回', conflict: '证据冲突' }[signal.review_status]
}

export interface ProductStep {
  key: 'presale' | 'balance' | 'ship' | 'unboxing'
  label: string
  text: string
  note?: string
  /** past 日期已过；now 正处于该时段；next 尚未到来；unknown 登记文字里没有可识别的日期 */
  state: 'past' | 'now' | 'next' | 'unknown'
}

const DAY_MS = 86_400_000
const BEIJING_OFFSET_MS = 8 * 3_600_000

/** 登记日期多为手填（2026-06-20、2026 年 6 月、8/1 至 8/10 之类），取其中能识别的起止；只写到月份时按整月计。 */
export function parseRegisteredSpan(value: string): { start: number, end: number } | null {
  const hits = [...value.matchAll(/(\d{4})\s*[-年/.]\s*(\d{1,2})(?:\s*[-月/.]\s*(\d{1,2}))?/g)].map((match) => {
    const year = Number(match[1])
    const month = Number(match[2]) - 1
    const day = match[3] ? Number(match[3]) : 0
    if (month < 0 || month > 11 || day > 31) return null
    const start = Date.UTC(year, month, day || 1) - BEIJING_OFFSET_MS
    return { start, end: day ? start + DAY_MS : Date.UTC(year, month + 1, 1) - BEIJING_OFFSET_MS }
  }).filter(hit => hit !== null)
  if (!hits.length) return null
  return { start: Math.min(...hits.map(hit => hit.start)), end: Math.max(...hits.map(hit => hit.end)) }
}

type ScheduledProduct = Pick<ApiProduct, 'presale_at' | 'balance_window' | 'original_ship_at' | 'ship_note' | 'brief'>

/** 商品进度：登记的预售 / 尾款 / 原定发货时间，加上已采到的首个开箱日期。只陈述日期先后，不推断实际发货。 */
export function productSteps(product: ScheduledProduct, now = Date.now()): ProductStep[] {
  const steps: ProductStep[] = []
  const add = (key: ProductStep['key'], label: string, value: string | null, note?: string | null) => {
    if (!value?.trim()) return
    const span = parseRegisteredSpan(value)
    steps.push({
      key,
      label,
      text: value.trim().replace(/(\d{4})-(\d{2})-(\d{2})/g, '$1/$2/$3'),
      note: note?.trim() || undefined,
      state: !span ? 'unknown' : now >= span.end ? 'past' : now >= span.start ? 'now' : 'next',
    })
  }
  add('presale', '预售', product.presale_at)
  add('balance', '尾款', product.balance_window)
  add('ship', '原定发货', product.original_ship_at, product.ship_note)
  const brief = product.brief
  if (brief) {
    steps.push({
      key: 'unboxing',
      label: '实物开箱',
      text: brief.unboxing_accounts && brief.unboxing_from ? `${fmtTime(brief.unboxing_from).slice(0, 10)} 起` : brief.unboxing_note || '尚无开箱分享',
      state: brief.unboxing_accounts ? 'past' : 'next',
    })
  }
  return steps
}
