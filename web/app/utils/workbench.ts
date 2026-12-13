import { toTimestamp } from './schedule.ts'
import type { RedeemCodeDto } from '../composables/usePublicApi'

export function validCode(code: RedeemCodeDto & { expired?: boolean }, now: number) {
  if (code.expired) return false
  if (code.expires_at) return toTimestamp(code.expires_at) > now
  return toTimestamp(code.published_at || code.created_at) + 14 * 86400000 > now
}

export function editionProgress(start: string | null | undefined, end: string | undefined, now: number) {
  const from = toTimestamp(start)
  const to = toTimestamp(end)
  if (!from || !to || to <= from || now < from || now >= to) return null
  return { days: Math.ceil((to - now) / 86400000), percent: Math.round((now - from) * 100 / (to - from)) }
}

export function commandMatches(query: string, text: string) {
  const normalize = (s: string) => s.normalize('NFKC').toLowerCase().trim()
  const label = normalize(text)
  return normalize(query).split(/\s+/).every(word => label.includes(word))
}

export function commandIndex(index: number, step: 1 | -1, size: number) {
  if (!size) return -1
  if (index < 0) return step === 1 ? 0 : size - 1
  return (index + size + step) % size
}
