/**
 * 活动日历个人状态：兑换码「已领」、日程「已完成」、时区偏好。
 * - 访客持久化到 localStorage；
 * - 已登录账号自动与 `/api/account/calendar-state` 双向同步（登录时合并本地打卡，不丢数据）；
 * - SSR 阶段始终使用默认空状态 + 北京时间，客户端 onMounted 后水合，杜绝水合不一致。
 */

import {
  DEFAULT_CALENDAR_TIMEZONE,
  isValidTimezoneId,
  type CalendarTimezoneId,
} from '~/utils/calendar'
import {
  MAX_CLAIMED_CODES,
  MAX_COMPLETED_SCHEDULES,
  makeCodeKey,
  mergeCalendarStates,
  rebaseCalendarState,
  normalizeCalendarState,
  type CalendarStatePayload,
} from '~/utils/calendar-state'

const STORAGE_KEY = 'anisignal:calendar-state:v2:'
const guestKey = STORAGE_KEY + 'guest'
let syncTimer: ReturnType<typeof setTimeout> | undefined
let generation = 0
let queue = Promise.resolve()

export function useCalendarState(manageSession = false) {
  const claimedCodes = useState<string[]>('calendar-claimed-codes', () => [])
  const completedSchedules = useState<number[]>('calendar-completed-schedules', () => [])
  const timezone = useState<CalendarTimezoneId>('calendar-timezone', () => DEFAULT_CALENDAR_TIMEZONE)
  const hydrated = useState<boolean>('calendar-state-hydrated', () => false)
  const owner = useState<number | null>('calendar-owner', () => null)
  const base = useState<CalendarStatePayload>('calendar-base', () => normalizeCalendarState(null))
  const syncStatus = useState<'local' | 'pending' | 'synced' | 'failed'>('calendar-status', () => 'local')
  const { user, loaded } = useAuth()

  const claimedSet = computed(() => new Set(claimedCodes.value))
  const completedSet = computed(() => new Set(completedSchedules.value))

  function currentPayload(): CalendarStatePayload {
    return {
      claimed_codes: claimedCodes.value.slice(-MAX_CLAIMED_CODES),
      completed_schedules: completedSchedules.value.slice(-MAX_COMPLETED_SCHEDULES),
      timezone: timezone.value,
    }
  }

  function applyPayload(payload: CalendarStatePayload) {
    claimedCodes.value = payload.claimed_codes
    completedSchedules.value = payload.completed_schedules
    timezone.value = payload.timezone
  }

  function readCache(key: string) {
    try { return JSON.parse(localStorage.getItem(key) || 'null') }
    catch { return null }
  }

  function persistLocal() {
    try {
      localStorage.setItem(STORAGE_KEY + (owner.value ?? 'guest'), JSON.stringify({
        current: currentPayload(), base: base.value,
      }))
      return true
    } catch { return false }
  }

  async function sync(uid: number, version: number) {
    syncStatus.value = 'pending'
    const active = () => generation === version && user.value?.id === uid
    try {
      for (let attempt = 0; attempt < 3; attempt++) {
        const remote = normalizeCalendarState(await $fetch('/api/account/calendar-state', {
          query: { account_id: uid }, timeout: 10000, retry: 0,
        }))
        if (!active()) return
        const local = currentPayload()
        const merged = rebaseCalendarState(base.value, local, remote)
        if (JSON.stringify(merged) !== JSON.stringify(remote)) {
          try {
            await $fetch('/api/account/calendar-state', {
              method: 'PUT', timeout: 10000, body: { ...merged, account_id: uid, base: remote },
            })
          } catch (error: any) {
            if (active() && error.status === 409) continue
            throw error
          }
        }
        if (!active()) return
        const current = currentPayload()
        base.value = merged
        if (JSON.stringify(local) !== JSON.stringify(current)) {
          applyPayload(rebaseCalendarState(local, current, merged))
          persistLocal()
          return
        }
        applyPayload(merged)
        persistLocal()
        syncStatus.value = 'synced'
        return
      }
    } catch { /* 离线修改留在对应账号的本地缓存中 */ }
    if (active()) syncStatus.value = 'failed'
  }

  function enqueue(uid: number, version: number) {
    queue = queue.then(() => {
      if (version === generation) return sync(uid, version)
    })
  }

  function scheduleRemoteSync() {
    const uid = owner.value
    if (!uid || uid !== user.value?.id) return
    clearTimeout(syncTimer)
    syncStatus.value = 'pending'
    const version = generation
    syncTimer = setTimeout(() => enqueue(uid, version), 350)
  }

  function switchOwner(uid: number | null) {
    clearTimeout(syncTimer)
    generation++
    queue = Promise.resolve()
    owner.value = uid
    const cached = readCache(STORAGE_KEY + (uid ?? 'guest'))
    base.value = normalizeCalendarState(cached?.base)
    applyPayload(normalizeCalendarState(cached?.current))
    hydrated.value = true
    syncStatus.value = 'local'
    if (!uid) return
    // 旧版共享缓存无法确认归属，只有新版明确属于访客的记录可导入一次。
    const guest = readCache(guestKey)
    if (guest) {
      applyPayload(mergeCalendarStates(normalizeCalendarState(guest.current), currentPayload()).merged)
      if (persistLocal()) localStorage.removeItem(guestKey)
    }
    enqueue(uid, generation)
  }

  if (import.meta.client && manageSession) {
    onMounted(() => {
      watch(() => loaded.value ? user.value?.id ?? null : undefined, (uid) => {
        if (uid !== undefined) switchOwner(uid)
      }, { immediate: true, flush: 'sync' })
      window.addEventListener('focus', scheduleRemoteSync)
      window.addEventListener('online', scheduleRemoteSync)
    })
    onUnmounted(() => {
      window.removeEventListener('focus', scheduleRemoteSync)
      window.removeEventListener('online', scheduleRemoteSync)
    })
  }

  function isCodeClaimed(code: string, community?: string | null): boolean {
    const key = makeCodeKey(code, community)
    return claimedSet.value.has(key) || claimedSet.value.has(code.trim().toUpperCase())
  }

  function toggleCodeClaimed(code: string, community?: string | null) {
    const key = makeCodeKey(code, community)
    const bare = code.trim().toUpperCase()
    const next = new Set(claimedCodes.value)
    if (next.has(key) || next.has(bare)) {
      next.delete(key)
      next.delete(bare)
    } else {
      next.add(key)
    }
    claimedCodes.value = Array.from(next).slice(-MAX_CLAIMED_CODES)
    persistLocal()
    scheduleRemoteSync()
  }

  function isScheduleCompleted(scheduleId: number): boolean {
    return completedSet.value.has(scheduleId)
  }

  function toggleScheduleCompleted(scheduleId: number) {
    const next = new Set(completedSchedules.value)
    if (next.has(scheduleId)) next.delete(scheduleId)
    else next.add(scheduleId)
    completedSchedules.value = Array.from(next).slice(-MAX_COMPLETED_SCHEDULES)
    persistLocal()
    scheduleRemoteSync()
  }

  function setTimezone(tz: CalendarTimezoneId) {
    if (!isValidTimezoneId(tz)) return
    timezone.value = tz
    persistLocal()
    scheduleRemoteSync()
  }

  return {
    claimedCodes,
    completedSchedules,
    timezone,
    hydrated,
    syncStatus,
    retrySync: scheduleRemoteSync,
    isCodeClaimed,
    toggleCodeClaimed,
    isScheduleCompleted,
    toggleScheduleCompleted,
    setTimezone,
  }
}
