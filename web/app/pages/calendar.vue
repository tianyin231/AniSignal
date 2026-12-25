<script setup lang="ts">
import { LayoutGroup, motion } from 'motion-v'
import {
  ArrowUpRight,
  CalendarDays,
  CalendarPlus,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Circle,
  Copy,
  EyeOff,
  GanttChart,
  Globe,
  ListChecks,
  RefreshCw,
  SlidersHorizontal,
  Ticket,
  X,
} from 'lucide-vue-next'
import { communityClasses, communityMeta, useHiddenCommunities } from '~/composables/useGameSection'
import type { CalendarEntry, CodesDto } from '~/composables/usePublicApi'
import {
  CALENDAR_TIMEZONES,
  calendarDays,
  dayInZone,
  formatTimeInZone,
  shiftCalendarMonth,
  shiftIsoDay,
  timezoneMeta,
  type CalendarMilestone,
  type CalendarTimezoneId,
} from '~/utils/calendar'
import { copyText } from '~/utils/clipboard'
import { codeServerLabel, codeSourceBadge, formatCodeExpiry } from '~/utils/calendar-state'
import { ENDING_SOON_MS, KIND_LABELS, fmtRemaining } from '~/utils/schedule'
import { decodeEntities } from '~/utils/text'
import { buildTimeline, effectiveScheduleBounds } from '~/utils/timeline'
import { SPRING_PILL } from '~/utils/motion'

useSeoMeta({
  title: '活动日历 · AniSignal',
  description: '跨游戏横向甘特时间轴与月历视图：活动、卡池、版本维护、直播与兑换码一站追踪，支持时区切换与个人打卡。',
})

const route = useRoute()
const router = useRouter()
const { api } = usePublicApi()
const toast = useAppToast()
const { communities } = useGameSection()
const {
  timezone,
  syncStatus,
  retrySync,
  isCodeClaimed,
  toggleCodeClaimed,
  isScheduleCompleted,
  toggleScheduleCompleted,
  setTimezone,
  completedSchedules,
} = useCalendarState()

// SSR 与水合首帧使用统一时间戳；客户端挂载后定时刷新以维持「现在」竖线准确。
const nowMs = useState('calendar-now-ms', () => Date.now())
let nowTimer: ReturnType<typeof setInterval> | undefined

const today = computed(() => dayInZone(nowMs.value, timezone.value))
const tzInfo = computed(() => timezoneMeta(timezone.value))

// 视图模式：默认时间轴；若历史链接仅带 ?month= 则保留月历视图。
const viewMode = computed<'timeline' | 'month'>({
  get: () => {
    const raw = String(route.query.view || '')
    if (raw === 'month' || raw === 'timeline') return raw
    if (route.query.month) return 'month'
    return 'timeline'
  },
  set: (value) => {
    router.replace({ query: { ...route.query, view: value } })
  },
})

const community = computed({
  get: () => communityMeta(String(route.query.community || ''))?.domain === 'game' ? String(route.query.community) : 'all',
  set: (value: string) => router.replace({ query: { ...route.query, community: value } }),
})

// ── 时间轴参数 ──
const TIMELINE_DAYS_BACK = 3
const spanDays = ref<number>(30)
const timelineOffsetDays = ref<number>(0)
const timelineStartDay = computed(() => shiftIsoDay(today.value, timelineOffsetDays.value - TIMELINE_DAYS_BACK))

// ── 月历参数 ──
const month = computed(() => /^(?:19|20|21)\d{2}-(?:0[1-9]|1[0-2])$/.test(String(route.query.month ?? ''))
  ? String(route.query.month)
  : today.value.slice(0, 7))
const monthLabel = computed(() => `${Number(month.value.slice(0, 4))} 年 ${Number(month.value.slice(5))} 月`)
const selectedDay = ref(month.value === today.value.slice(0, 7) ? today.value : `${month.value}-01`)
watch(month, value => { selectedDay.value = value === today.value.slice(0, 7) ? today.value : `${value}-01` })

// ── 分类与已完成过滤 ──
type KindFilterKey = 'all' | 'activity' | 'pool' | 'maintenance' | 'broadcast' | 'deadline' | 'delay'
const selectedKind = ref<KindFilterKey>('all')
const hideCompleted = ref(false)
const BASE_KIND_FILTERS: Array<{ key: KindFilterKey; label: string }> = [
  { key: 'all', label: '全部分类' },
  { key: 'activity', label: '活动' },
  { key: 'pool', label: '卡池' },
  { key: 'maintenance', label: '更新 / 维护' },
  { key: 'broadcast', label: '直播' },
  { key: 'deadline', label: '截止' },
]

// ── 拉取日程数据（按当前视图仅请求对应端点） ──
interface CalendarPayload {
  items: CalendarEntry[]
  start?: string
  end?: string
  month?: string
}

const querySignature = computed(() => (
  viewMode.value === 'month'
    ? `month-${community.value}-${month.value}`
    : `range-${community.value}-${timelineOffsetDays.value === 0 ? 'default' : timelineStartDay.value}-${spanDays.value}`
))

const { data: rawData, status, error, refresh } = await useLazyAsyncData(
  () => `calendar-${querySignature.value}`,
  (_app, { signal }) => {
    if (viewMode.value === 'month') {
      return api<CalendarPayload>('/api/calendar/month', {
        query: { community: community.value, month: month.value },
        signal,
      })
    }
    const query: Record<string, string | number> = {
      community: community.value,
      days: spanDays.value,
      days_back: TIMELINE_DAYS_BACK,
    }
    if (timelineOffsetDays.value !== 0) {
      query.start = timelineStartDay.value
    }
    return api<CalendarPayload>('/api/calendar/range', { query, signal })
  },
  { watch: [querySignature] },
)
const data = useKeepPrevious(rawData)

// ── 拉取当前范围有效兑换码 ──
const { data: rawCodesData, refresh: refreshCodes } = await useLazyAsyncData(
  () => `calendar-codes-${community.value}`,
  (_app, { signal }) => api<CodesDto>('/api/codes', { query: { community: community.value }, signal }),
  { watch: [community] },
)
const codesData = useKeepPrevious(rawCodesData)

const rawItems = computed<CalendarEntry[]>(() => data.value?.items ?? [])
const completedIdSet = computed(() => new Set(completedSchedules.value))

const kindCounts = computed<Record<string, number>>(() => {
  const counts: Record<string, number> = { all: rawItems.value.length }
  for (const item of rawItems.value) {
    counts[item.kind] = (counts[item.kind] ?? 0) + 1
  }
  return counts
})

const kindFilters = computed(() => (
  kindCounts.value.delay
    ? [...BASE_KIND_FILTERS, { key: 'delay' as KindFilterKey, label: '变更' }]
    : BASE_KIND_FILTERS
))

const completedInViewCount = computed(() => rawItems.value.filter(item => completedIdSet.value.has(item.id)).length)

const filteredItems = computed<CalendarEntry[]>(() => rawItems.value.filter((item) => {
  if (selectedKind.value !== 'all' && item.kind !== selectedKind.value) return false
  if (hideCompleted.value && completedIdSet.value.has(item.id)) return false
  return true
}))

// ── 甘特时间轴模型与选中项 ──
const communityOrder = computed(() => communities.value.map(c => c.key))
const timelineModel = computed(() => buildTimeline({
  startDay: timelineStartDay.value,
  daysCount: spanDays.value,
  entries: filteredItems.value,
  now: nowMs.value,
  timeZone: timezone.value,
  communityOrder: communityOrder.value,
  clusterPointThreshold: 2,
}))

const selectedTimelineId = ref<number | null>(null)
const selectedCluster = ref<{ day: string; community: string; entries: CalendarEntry[] } | null>(null)
const mobileFilterOpen = ref(false)
const mobileDetailOpen = ref(false)
const mobileCodesOpen = ref(false)
const spanTouched = ref(false)
function updateSpanDays(days: number) {
  spanTouched.value = true
  spanDays.value = days
}
// URL 显式带 ?view=timeline 时直接进入时间轴；默认入口手机端先看「重点清单」。
const mobileTimelineMode = ref<'agenda' | 'gantt'>(
  route.query.view === 'timeline' ? 'gantt' : 'agenda',
)
watch(() => route.query.view, (v) => {
  if (v === 'timeline') mobileTimelineMode.value = 'gantt'
})

const mobileActiveMode = computed<'agenda' | 'gantt' | 'month'>(() => (
  viewMode.value === 'month' ? 'month' : mobileTimelineMode.value
))
function setMobileMode(mode: 'agenda' | 'gantt' | 'month') {
  if (mode === 'month') {
    viewMode.value = 'month'
    return
  }
  mobileTimelineMode.value = mode
  if (viewMode.value !== 'timeline') viewMode.value = 'timeline'
}

const mobileFilterCount = computed(() => {
  let n = 0
  if (community.value !== 'all') n++
  if (selectedKind.value !== 'all') n++
  if (hideCompleted.value) n++
  return n
})
const activeKindLabel = computed(() => kindFilters.value.find(i => i.key === selectedKind.value)?.label ?? '全部分类')
function resetCalendarFilters() {
  community.value = 'all'
  selectedKind.value = 'all'
  hideCompleted.value = false
}

const selectedTimelineEntry = computed<CalendarEntry | null>(() => {
  if (selectedTimelineId.value === null) return null
  return filteredItems.value.find(item => item.id === selectedTimelineId.value)
    ?? rawItems.value.find(item => item.id === selectedTimelineId.value)
    ?? null
})

watch([community, viewMode], () => {
  selectedTimelineId.value = null
  selectedCluster.value = null
  mobileDetailOpen.value = false
})
watch(mobileDetailOpen, (open) => {
  if (!open && import.meta.client && window.matchMedia('(max-width: 1279px)').matches) {
    selectedTimelineId.value = null
    selectedCluster.value = null
  }
})

function selectTimelineEntry(entry: CalendarEntry) {
  selectedCluster.value = null
  selectedTimelineId.value = entry.id
  if (import.meta.client && window.matchMedia('(max-width: 1279px)').matches) {
    mobileDetailOpen.value = true
  }
}

function selectTimelineCluster(payload: { day: string; community: string; entries: CalendarEntry[] }) {
  selectedTimelineId.value = null
  selectedCluster.value = payload
  if (import.meta.client && window.matchMedia('(max-width: 1279px)').matches) {
    mobileDetailOpen.value = true
  }
}

function formatIsoMonthDay(iso: string) {
  return `${Number(iso.slice(5, 7))} 月 ${Number(iso.slice(8, 10))} 日`
}

function shiftTimeline(delta: number) {
  timelineOffsetDays.value += delta
}
function resetTimelineToday() {
  timelineOffsetDays.value = 0
}

// 时间轴未选中具体条时，右侧/手机清单展示「近期重点」（临期结束 / 近期截止 / 最近开启），支持展开全部
const highlightsExpanded = ref(false)
watch(community, () => { highlightsExpanded.value = false })
const allTimelineHighlights = computed(() => {
  const now = nowMs.value
  return filteredItems.value
    .map((entry) => {
      const bounds = effectiveScheduleBounds(entry, timezone.value)
      if (!bounds) return null
      const { startMs: start, endMs: end, isPoint } = bounds
      const completed = completedIdSet.value.has(entry.id)
      const isOngoing = !isPoint && end !== null && now >= start && now < end
      const isUpcoming = now < start
      if (!isOngoing && !isUpcoming) return null
      const urgentMs = isOngoing && end !== null ? end - now : start - now
      const endingSoon = (isOngoing || entry.kind === 'deadline') && urgentMs < ENDING_SOON_MS
      const rank = (completed ? 10 : 0) + (endingSoon ? 0 : isOngoing ? 1 : 2)
      const badge = isOngoing && end !== null
        ? `剩 ${fmtRemaining(end - now)}`
        : entry.kind === 'deadline'
          ? `${fmtRemaining(start - now)}后截止`
          : `${fmtRemaining(start - now)}后开始`
      const progress = isOngoing && end !== null && end > start
        ? Math.min(100, Math.max(0, Math.round(((now - start) / (end - start)) * 100)))
        : null
      return { entry, rank, urgentMs, endingSoon, badge, progress, completed }
    })
    .filter((item): item is NonNullable<typeof item> => item !== null)
    .sort((a, b) => a.rank - b.rank || a.urgentMs - b.urgentMs || a.entry.id - b.entry.id)
})
const timelineHighlights = computed(() => (
  highlightsExpanded.value ? allTimelineHighlights.value : allTimelineHighlights.value.slice(0, 10)
))

const selectedEntryStatus = computed(() => {
  const entry = selectedTimelineEntry.value
  if (!entry) return null
  const bounds = effectiveScheduleBounds(entry, timezone.value)
  if (!bounds) return null
  const now = nowMs.value
  const { startMs: start, endMs: end, isPoint } = bounds
  if (now < start) {
    const rem = start - now
    return {
      label: entry.kind === 'deadline' ? `${fmtRemaining(rem)}后截止` : `${fmtRemaining(rem)}后开始`,
      urgent: entry.kind === 'deadline' && rem < ENDING_SOON_MS,
      progress: null as number | null,
    }
  }
  if (!isPoint && end !== null && end > start) {
    if (now >= end) return { label: '已结束', urgent: false, progress: 100 }
    const rem = end - now
    return {
      label: `进行中 · 剩 ${fmtRemaining(rem)}`,
      urgent: rem < ENDING_SOON_MS,
      progress: Math.min(100, Math.max(0, Math.round(((now - start) / (end - start)) * 100))),
    }
  }
  return { label: entry.kind === 'deadline' ? '已截止' : '已开启', urgent: false, progress: null as number | null }
})

// ── 月历派生数据 ──
const days = computed(() => calendarDays(month.value, filteredItems.value, timezone.value))
const weeks = computed(() => Array.from(
  { length: Math.ceil((days.value.findLastIndex(day => day.inMonth) + 1) / 7) },
  (_, index) => days.value.slice(index * 7, index * 7 + 7),
))
const selected = computed(() => days.value.find(day => day.date === selectedDay.value))
const selectedMilestones = computed(() => selected.value?.milestones ?? [])
const ongoingItems = computed(() => {
  const changed = new Set(selectedMilestones.value.map(point => point.entry.id))
  return (selected.value?.items ?? []).filter(item => !changed.has(item.id))
    .sort((a, b) => (a.end_at ?? '9999').localeCompare(b.end_at ?? '9999'))
})
const ongoingOpen = ref(false)
const detailsPanel = ref<HTMLElement | null>(null)
watch([selectedDay, community], () => { ongoingOpen.value = false })

type DetailItem = Omit<CalendarMilestone, 'phase'> & { phase: CalendarMilestone['phase'] | 'ongoing' }
const detailGroups = computed(() => [
  { key: 'milestones', items: selectedMilestones.value, collapsible: false },
  { key: 'ongoing', items: ongoingItems.value.map(entry => ({ entry, date: selectedDay.value, at: entry.end_at ?? entry.start_at!, phase: 'ongoing' as const })), collapsible: true },
])

// ── 兑换码快捷打卡栏 ──
const hideClaimedCodes = ref(false)
const codesExpanded = ref(false)
const copiedCode = ref('')
let codeCopyTimer: ReturnType<typeof setTimeout> | undefined

const codeRows = computed(() => (codesData.value?.items ?? [])
  .map((item) => {
    const meta = communityMeta(item.community)
    const claimed = isCodeClaimed(item.code, item.community)
    const source = codeSourceBadge(item)
    const server = codeServerLabel(item.server)
    const expiry = formatCodeExpiry(item, timezone.value, nowMs.value)
    return {
      ...item,
      game: meta?.label,
      dot: communityClasses(meta?.color ?? 'blue').dot,
      chip: communityClasses(meta?.color ?? 'blue').chip,
      claimed,
      source,
      server,
      expiry,
    }
  })
  .sort((a, b) => Number(a.claimed) - Number(b.claimed)))

function codeSourceClass(tone: 'official' | 'verified' | 'community') {
  if (tone === 'official') return 'bg-brand-soft text-brand-ink'
  if (tone === 'verified') return 'bg-ok/12 text-ok'
  return 'bg-chip text-muted'
}

const claimedCodesCount = computed(() => codeRows.value.filter(c => c.claimed).length)
const unclaimedCodesCount = computed(() => codeRows.value.length - claimedCodesCount.value)
const filteredCodeRows = computed(() => hideClaimedCodes.value ? codeRows.value.filter(c => !c.claimed) : codeRows.value)
const displayedCodeRows = computed(() => codesExpanded.value ? filteredCodeRows.value : filteredCodeRows.value.slice(0, 6))

// 切换到无兑换码的版块时，在收起过渡期间保留上一帧卡片内容，避免高度瞬间归零跳变。
const retainedCodeRows = shallowRef(displayedCodeRows.value)
const retainedCodeMeta = ref({
  unclaimed: unclaimedCodesCount.value,
  claimed: claimedCodesCount.value,
  total: codeRows.value.length,
  filtered: filteredCodeRows.value.length,
})
watch([displayedCodeRows, codeRows, unclaimedCodesCount, claimedCodesCount, filteredCodeRows], () => {
  if (codeRows.value.length > 0) {
    retainedCodeRows.value = displayedCodeRows.value
    retainedCodeMeta.value = {
      unclaimed: unclaimedCodesCount.value,
      claimed: claimedCodesCount.value,
      total: codeRows.value.length,
      filtered: filteredCodeRows.value.length,
    }
  }
}, { immediate: true })

async function copyRedeemCode(code: string) {
  if (await copyText(code)) {
    copiedCode.value = code
    toast.ok(`已复制兑换码 ${code}`)
    clearTimeout(codeCopyTimer)
    codeCopyTimer = setTimeout(() => { if (copiedCode.value === code) copiedCode.value = '' }, 1600)
  } else {
    toast.err('复制失败，请手动复制')
  }
}

// ── 分区筛选 ──
const { hidden } = useHiddenCommunities()
const filters = computed(() => [
  { key: 'all', label: '全部游戏', color: 'blue' },
  ...communities.value.filter(c => c.domain === 'game' && (!hidden.value.has(c.key) || c.key === community.value))
    .map(c => ({ ...c, label: c.key === 'ai' ? 'AI 快讯' : c.label })),
])

const weekdays = ['一', '二', '三', '四', '五', '六', '日']
const selectedLabel = computed(() => new Intl.DateTimeFormat('zh-CN', { month: 'long', day: 'numeric', weekday: 'long', timeZone: 'UTC' }).format(new Date(`${selectedDay.value}T00:00:00Z`)))
const kindLabels: Record<string, string> = { activity: '活动', maintenance: '更新 / 维护', pool: '卡池', broadcast: '直播', delay: '变更', deadline: '截止' }
const itemColor = (item: CalendarEntry) => communityClasses(communityMeta(item.community)?.color ?? 'blue').chip
const itemDot = (item: CalendarEntry) => communityClasses(communityMeta(item.community)?.color ?? 'blue').dot

function pointLabel(point: DetailItem) {
  if (point.phase === 'ongoing') return kindLabels[point.entry.kind] ?? '活动'
  if (point.phase === 'end') return '结束'
  if (point.phase === 'deadline') return '截止'
  if (point.entry.kind === 'maintenance') return '维护'
  if (['broadcast', 'delay'].includes(point.entry.kind)) return kindLabels[point.entry.kind]
  return point.phase === 'single' ? '当天' : '开始'
}
function pointTime(point: DetailItem) {
  return point.entry.all_day ? '全天' : formatTimeInZone(point.at, timezone.value, { timeOnly: true })
}
function displayTitle(item: CalendarEntry) {
  return decodeEntities(item.title).replace(/^\d{1,2}月\d{1,2}日\s*\d{1,2}[:：]\d{2}\s*/, '')
}

function changeMonth(offset: number) {
  router.replace({ query: { ...route.query, month: shiftCalendarMonth(month.value, offset) } })
}
function selectDate(date: string) {
  selectedDay.value = date
  if (import.meta.client && window.matchMedia('(max-width: 1279px)').matches) {
    const behavior = window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'
    nextTick(() => detailsPanel.value?.scrollIntoView({ behavior, block: 'start' }))
  }
}
function goToToday() {
  selectedDay.value = today.value
  router.replace({ query: { ...route.query, month: today.value.slice(0, 7) } })
}
function timeRange(item: CalendarEntry) {
  const format = (value: string | null) => formatTimeInZone(value, timezone.value, { dateOnly: item.all_day })
  if (item.kind === 'deadline') return `${format(item.start_at)} 截止`
  if (item.end_at && dayInZone(item.start_at!, timezone.value) === dayInZone(item.end_at, timezone.value)) {
    return item.all_day
      ? `${format(item.start_at)} 全天`
      : `${format(item.start_at)} — ${formatTimeInZone(item.end_at, timezone.value, { timeOnly: true })}`
  }
  if (item.end_at) return `${format(item.start_at)} — ${format(item.end_at)}`
  return `${format(item.start_at)} 起`
}

function onTimezoneChange(event: Event) {
  const value = (event.target as HTMLSelectElement).value as CalendarTimezoneId
  setTimezone(value)
}

function refreshAll() {
  void refresh()
  void refreshCodes()
}

// ── 日历订阅条 ──
const subscribeOpen = ref(false)
const icsCopied = ref(false)
const siteOrigin = ref('')
let copyTimer: ReturnType<typeof setTimeout> | undefined
onMounted(() => {
  siteOrigin.value = window.location.origin
  nowMs.value = Date.now()
  if (!spanTouched.value && window.matchMedia('(max-width: 767px)').matches) {
    spanDays.value = 14
  }
  nowTimer = setInterval(() => { nowMs.value = Date.now() }, 60_000)
})
onBeforeUnmount(() => {
  clearTimeout(copyTimer)
  clearTimeout(codeCopyTimer)
  clearInterval(nowTimer)
})

const icsPath = computed(() => `/calendar.ics?community=${encodeURIComponent(community.value)}`)
const icsHttpUrl = computed(() => `${siteOrigin.value}${icsPath.value}`)
const webcalUrl = computed(() => {
  if (!siteOrigin.value) return icsPath.value
  return `${siteOrigin.value.replace(/^https?:/, 'webcal:')}${icsPath.value}`
})
const activeFilterLabel = computed(() => filters.value.find(f => f.key === community.value)?.label ?? '全部分区')
async function copyIcsUrl() {
  if (await copyText(icsHttpUrl.value || icsPath.value)) {
    icsCopied.value = true
    toast.ok('已复制日历订阅链接')
    clearTimeout(copyTimer)
    copyTimer = setTimeout(() => { icsCopied.value = false }, 2000)
  } else {
    toast.err('复制失败，请手动复制')
  }
}
</script>

<template>
  <div>
    <SectionNav class="hidden md:flex" />

    <!-- 手机端紧凑单行工具栏：清单/时间轴/月历 + 右侧筛选抽屉 + 刷新（省去桌面多层控件） -->
    <div class="mb-2.5 md:hidden">
      <div class="flex items-center gap-1.5">
        <LayoutGroup id="calendar-mobile-view">
          <div class="inline-flex min-w-0 flex-1 rounded-full bg-chip/80 p-1" role="group" aria-label="手机端日历视图切换">
            <button
              v-for="tab in ([
                { key: 'agenda', label: '清单', icon: ListChecks },
                { key: 'month', label: '月历', icon: CalendarDays },
                { key: 'gantt', label: '时间轴', icon: GanttChart },
              ] as const)"
              :key="tab.key"
              type="button"
              class="relative isolate inline-flex h-8 flex-1 items-center justify-center gap-1 whitespace-nowrap rounded-full px-2 text-xs font-semibold transition-colors"
              :class="mobileActiveMode === tab.key ? 'text-card' : 'text-ink-2 hover:text-ink'"
              :aria-pressed="mobileActiveMode === tab.key"
              @click="setMobileMode(tab.key)"
            >
              <motion.span
                v-if="mobileActiveMode === tab.key"
                layout-id="calendar-mobile-view-pill"
                :transition="SPRING_PILL"
                class="pointer-events-none absolute inset-0 rounded-full bg-ink shadow-2xs"
                aria-hidden="true"
              />
              <span class="relative z-10 inline-flex items-center gap-1">
                <component :is="tab.icon" :size="13" aria-hidden="true" />
                {{ tab.label }}
              </span>
            </button>
          </div>
        </LayoutGroup>
        <button
          type="button"
          class="inline-flex h-10 shrink-0 items-center gap-1.5 rounded-full border px-3 text-xs font-semibold transition-colors"
          :class="mobileFilterCount > 0 ? 'border-brand/50 bg-brand-soft text-brand-ink' : 'border-line bg-card text-ink-2 hover:bg-chip'"
          aria-label="打开日历筛选与设置"
          :aria-expanded="mobileFilterOpen"
          @click="mobileFilterOpen = true"
        >
          <SlidersHorizontal :size="14" aria-hidden="true" />
          <span>筛选</span>
          <span v-if="mobileFilterCount > 0" class="num grid size-4 place-items-center rounded-full bg-brand text-[10px] font-bold text-white">
            {{ mobileFilterCount }}
          </span>
        </button>
        <button
          type="button"
          class="grid size-10 shrink-0 place-items-center rounded-full border border-line bg-card text-muted transition-colors hover:bg-chip hover:text-ink"
          aria-label="刷新日历"
          :disabled="status === 'pending'"
          @click="refreshAll()"
        >
          <RefreshCw :size="15" :class="{ 'animate-spin': status === 'pending' }" aria-hidden="true" />
        </button>
      </div>

      <!-- 手机端已选筛选速览条（游戏名已在顶栏展示，仅出现类型或隐藏已完成时渲染，避免多占一行） -->
      <div v-if="selectedKind !== 'all' || hideCompleted" class="mt-2 flex flex-wrap items-center gap-1.5 text-[11px]">
        <button
          v-if="selectedKind !== 'all'"
          type="button"
          class="inline-flex h-7 items-center gap-1 rounded-full bg-brand-soft px-2.5 font-medium text-brand-ink"
          @click="selectedKind = 'all'"
        >
          {{ activeKindLabel }} <X :size="11" aria-hidden="true" />
        </button>
        <button
          v-if="hideCompleted"
          type="button"
          class="inline-flex h-7 items-center gap-1 rounded-full bg-ok/12 px-2.5 font-medium text-ok"
          @click="hideCompleted = false"
        >
          已隐藏完成 <X :size="11" aria-hidden="true" />
        </button>
      </div>
    </div>

    <!-- 桌面端（md+）顶栏：保持原有完整布局不变 -->
    <header class="mb-3 hidden flex-wrap items-center justify-between gap-3 md:flex">
      <div class="flex flex-wrap items-center gap-3">
        <div class="wall-heading">
          <h1 class="text-2xl font-bold text-ink">活动日历</h1>
        </div>
        <LayoutGroup id="calendar-view-mode">
          <div class="inline-flex rounded-full bg-chip/75 p-1" role="group" aria-label="日历视图切换">
            <button
              type="button"
              class="relative isolate inline-flex h-9 items-center gap-1.5 rounded-full px-3 text-xs font-semibold transition-colors"
              :class="viewMode === 'timeline' ? 'text-card' : 'text-ink-2 hover:text-ink'"
              :aria-pressed="viewMode === 'timeline'"
              @click="viewMode = 'timeline'"
            >
              <motion.span
                v-if="viewMode === 'timeline'"
                layout-id="calendar-view-pill"
                :transition="SPRING_PILL"
                class="pointer-events-none absolute inset-0 rounded-full bg-ink shadow-2xs"
                aria-hidden="true"
              />
              <span class="relative z-10 inline-flex items-center gap-1.5">
                <GanttChart :size="14" aria-hidden="true" />
                时间轴
              </span>
            </button>
            <button
              type="button"
              class="relative isolate inline-flex h-9 items-center gap-1.5 rounded-full px-3 text-xs font-semibold transition-colors"
              :class="viewMode === 'month' ? 'text-card' : 'text-ink-2 hover:text-ink'"
              :aria-pressed="viewMode === 'month'"
              @click="viewMode = 'month'"
            >
              <motion.span
                v-if="viewMode === 'month'"
                layout-id="calendar-view-pill"
                :transition="SPRING_PILL"
                class="pointer-events-none absolute inset-0 rounded-full bg-ink shadow-2xs"
                aria-hidden="true"
              />
              <span class="relative z-10 inline-flex items-center gap-1.5">
                <CalendarDays :size="14" aria-hidden="true" />
                月历
              </span>
            </button>
          </div>
        </LayoutGroup>
      </div>

      <!-- 右侧操作组：时区切换 + 订阅 + 刷新 -->
      <div class="flex shrink-0 flex-wrap items-center gap-1.5">
        <label class="relative inline-flex h-10 shrink-0 items-center whitespace-nowrap rounded-full border border-line bg-card pl-3 pr-2.5 text-xs text-ink-2 transition-colors hover:bg-chip">
          <Globe :size="14" class="mr-1.5 shrink-0 text-muted" aria-hidden="true" />
          <span class="sr-only">选择显示时区</span>
          <select
            :value="timezone"
            aria-label="显示时区"
            class="cursor-pointer whitespace-nowrap bg-transparent py-0 pr-1 text-xs font-medium leading-normal text-ink focus:outline-none"
            @change="onTimezoneChange"
          >
            <option v-for="opt in CALENDAR_TIMEZONES" :key="opt.id" :value="opt.id" class="bg-card text-ink">
              {{ opt.label }}
            </option>
          </select>
        </label>
        <button
          type="button"
          class="inline-flex h-10 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border border-line bg-card px-3 text-[13px] font-medium text-ink-2 transition-colors hover:bg-chip hover:text-ink"
          :aria-expanded="subscribeOpen"
          aria-controls="calendar-subscribe-bar"
          @click="subscribeOpen = !subscribeOpen"
        >
          <CalendarPlus :size="15" aria-hidden="true" />
          <span class="hidden sm:inline">订阅日历</span>
        </button>
        <button
          type="button"
          class="grid size-10 shrink-0 place-items-center rounded-full text-muted transition-colors hover:bg-chip hover:text-ink"
          aria-label="刷新日历"
          :disabled="status === 'pending'"
          @click="refreshAll()"
        >
          <RefreshCw :size="17" :class="{ 'animate-spin': status === 'pending' }" aria-hidden="true" />
        </button>
      </div>
    </header>

    <!-- 桌面端（md+）游戏分区筛选：手机端已收进右侧筛选抽屉 -->
    <LayoutGroup id="calendar-community-filter">
      <div class="mb-3 hidden min-w-0 flex-wrap items-center gap-1 rounded-2xl bg-chip/65 p-1 md:flex" role="group" aria-label="游戏范围">
        <button
          v-for="filter in filters"
          :key="filter.key"
          type="button"
          class="relative isolate inline-flex h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full px-3 text-[13px] transition-colors"
          :class="community === filter.key ? 'font-semibold text-card' : 'text-ink-2 hover:bg-card/60 hover:text-ink'"
          :aria-pressed="community === filter.key"
          @click="community = filter.key"
        >
          <motion.span
            v-if="community === filter.key"
            layout-id="calendar-community-pill"
            :transition="SPRING_PILL"
            class="pointer-events-none absolute inset-0 rounded-full bg-ink shadow-2xs"
            aria-hidden="true"
          />
          <span class="relative z-10 inline-flex items-center gap-1.5">
            <span v-if="filter.key !== 'all'" class="size-1.5 rounded-full" :class="communityClasses(filter.color).dot" aria-hidden="true" />
            {{ filter.label }}
          </span>
        </button>
      </div>
    </LayoutGroup>

    <!-- 桌面端（md+）分类筛选与个人打卡状态栏 -->
    <div class="mb-4 hidden flex-wrap items-center justify-between gap-2.5 md:flex">
      <LayoutGroup id="calendar-kind-filter">
        <div class="flex min-w-0 flex-wrap items-center gap-1.5" role="group" aria-label="日程类型筛选">
          <button
            v-for="item in kindFilters"
            :key="item.key"
            type="button"
            class="relative isolate inline-flex h-8 items-center gap-1.5 rounded-full border px-3 text-xs font-medium transition-colors"
            :class="selectedKind === item.key
              ? 'border-transparent text-brand-ink'
              : 'border-line bg-card text-ink-2 hover:bg-chip hover:text-ink'"
            :aria-pressed="selectedKind === item.key"
            @click="selectedKind = item.key"
          >
            <motion.span
              v-if="selectedKind === item.key"
              layout-id="calendar-kind-pill"
              :transition="SPRING_PILL"
              class="pointer-events-none absolute -inset-px rounded-full border border-brand/50 bg-brand-soft"
              aria-hidden="true"
            />
            <span class="relative z-10 inline-flex items-center gap-1.5">
              <span>{{ item.label }}</span>
              <span v-if="kindCounts[item.key]" class="num text-[11px] opacity-70">{{ kindCounts[item.key] }}</span>
            </span>
          </button>
        </div>
      </LayoutGroup>
      <div class="flex flex-wrap items-center gap-2.5 text-xs">
        <button
          type="button"
          class="inline-flex h-8 items-center gap-1.5 rounded-full border px-3 text-xs font-medium transition-colors"
          :class="hideCompleted
            ? 'border-ok/50 bg-ok/10 text-ok'
            : 'border-line bg-card text-muted hover:bg-chip hover:text-ink'"
          :aria-pressed="hideCompleted"
          @click="hideCompleted = !hideCompleted"
        >
          <EyeOff :size="13" aria-hidden="true" />
          隐藏已完成
          <span v-if="completedInViewCount > 0" class="num font-semibold">({{ completedInViewCount }})</span>
        </button>
        <button v-if="syncStatus === 'failed'" class="min-h-11 text-xs text-warn" @click="retrySync">
          同步失败，点击重试
        </button>
        <span v-else class="hidden text-[11px] text-faint sm:inline">
          {{ syncStatus === 'synced' ? '打卡与时区已同步账号' : syncStatus === 'pending' ? '正在同步' : '本地保存 · 登录后跨端同步' }}
        </span>
      </div>
    </div>

    <!-- 桌面端订阅日历折叠栏（手机端已整合进筛选与设置抽屉） -->
    <div class="hidden md:block">
      <SmoothCollapse :open="subscribeOpen">
        <section id="calendar-subscribe-bar" class="panel mb-4 flex flex-wrap items-center gap-2.5 px-4 py-3" aria-label="日历订阅地址">
          <span class="shrink-0 text-xs font-semibold text-ink">{{ activeFilterLabel }} · .ics</span>
          <input
            :value="icsHttpUrl || icsPath"
            readonly
            aria-label="日历订阅地址"
            class="input mono h-9 min-w-[200px] flex-1 text-xs"
            @focus="($event.target as HTMLInputElement).select()"
          >
          <div class="flex shrink-0 items-center gap-2">
            <button type="button" class="inline-flex h-9 items-center gap-1.5 rounded-[10px] border border-line px-3 text-xs font-semibold text-ink-2 transition-colors hover:bg-chip hover:text-ink" @click="copyIcsUrl">
              <Check v-if="icsCopied" :size="14" /><Copy v-else :size="14" />{{ icsCopied ? '已复制' : '复制地址' }}
            </button>
            <a :href="webcalUrl" class="btn-primary inline-flex h-9 items-center gap-1.5 px-3 text-xs">
              <CalendarPlus :size="14" aria-hidden="true" />系统日历打开
            </a>
          </div>
        </section>
      </SmoothCollapse>
    </div>

    <!-- 可用兑换码快捷打卡栏（手机端默认收成一行待领条不占首屏；桌面端常驻展开） -->
    <SmoothCollapse :open="codeRows.length > 0">
      <section class="panel mb-2.5 px-3.5 py-2 md:mb-5 md:px-5 md:py-3" aria-label="可用兑换码">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <button
            type="button"
            class="flex min-w-0 flex-1 items-center gap-2 rounded-lg text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/50 md:pointer-events-none md:flex-initial"
            :aria-expanded="mobileCodesOpen"
            @click="mobileCodesOpen = !mobileCodesOpen"
          >
            <Ticket :size="15" class="shrink-0 text-brand-ink" aria-hidden="true" />
            <h2 class="text-sm font-bold text-ink">可用兑换码</h2>
            <span class="rounded-full bg-brand-soft px-2 py-0.5 text-[11px] font-semibold tabular-nums text-brand-ink">
              {{ retainedCodeMeta.unclaimed > 0 ? `${retainedCodeMeta.unclaimed} 个待领` : '已全部标记' }}
            </span>
            <span v-if="retainedCodeMeta.claimed > 0" class="hidden text-[11px] tabular-nums text-muted sm:inline">
              已领 {{ retainedCodeMeta.claimed }} / {{ retainedCodeMeta.total }}
            </span>
            <span class="ml-auto inline-flex items-center gap-0.5 text-xs font-medium text-muted md:hidden">
              {{ mobileCodesOpen ? '收起' : '展开' }}
              <ChevronDown :size="14" class="transition-transform duration-200" :class="{ 'rotate-180': mobileCodesOpen }" aria-hidden="true" />
            </span>
          </button>
          <div class="hidden items-center gap-2 md:flex">
            <button
              v-if="retainedCodeMeta.claimed > 0"
              type="button"
              class="rounded-md px-2 py-1 text-xs font-medium text-muted transition-colors hover:bg-chip hover:text-ink"
              :aria-pressed="hideClaimedCodes"
              @click="hideClaimedCodes = !hideClaimedCodes"
            >
              {{ hideClaimedCodes ? `显示已领 (${retainedCodeMeta.claimed})` : '隐藏已领' }}
            </button>
            <button
              v-if="retainedCodeMeta.filtered > 6"
              type="button"
              class="rounded-md px-2 py-1 text-xs font-medium text-brand-ink transition-colors hover:bg-brand-soft"
              @click="codesExpanded = !codesExpanded"
            >
              {{ codesExpanded ? '收起' : `展开全部 (${retainedCodeMeta.filtered})` }}
            </button>
          </div>
        </div>

        <div class="sd-collapse md:grid-rows-[1fr]! md:opacity-100!" :data-open="mobileCodesOpen ? 'true' : 'false'">
          <div class="sd-collapse-inner md:translate-y-0!">
            <div v-if="retainedCodeMeta.claimed > 0 || retainedCodeMeta.filtered > 6" class="mt-2 flex items-center justify-end gap-2 md:hidden">
              <button
                v-if="retainedCodeMeta.claimed > 0"
                type="button"
                class="rounded-md px-2 py-1 text-xs font-medium text-muted hover:bg-chip hover:text-ink"
                :aria-pressed="hideClaimedCodes"
                @click="hideClaimedCodes = !hideClaimedCodes"
              >
                {{ hideClaimedCodes ? `显示已领 (${retainedCodeMeta.claimed})` : '隐藏已领' }}
              </button>
              <button
                v-if="retainedCodeMeta.filtered > 6"
                type="button"
                class="rounded-md px-2 py-1 text-xs font-medium text-brand-ink hover:bg-brand-soft"
                @click="codesExpanded = !codesExpanded"
              >
                {{ codesExpanded ? '收起' : `展开全部 (${retainedCodeMeta.filtered})` }}
              </button>
            </div>
            <p v-if="!retainedCodeRows.length" class="mt-2.5 text-xs text-muted">
              当前范围的有效兑换码已全部标记已领。
            </p>
            <div v-else class="mt-2.5 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
          <div
            v-for="item in retainedCodeRows"
            :key="`${item.community}-${item.code}`"
          class="flex flex-col gap-1.5 rounded-xl border px-3 py-2.5 transition-all"
          :class="item.claimed
            ? 'border-line-soft bg-chip/35 opacity-60'
            : 'border-line bg-card'"
        >
          <div class="flex items-center gap-2">
            <button
              type="button"
              class="mono inline-flex h-8 min-w-0 items-center gap-1.5 rounded-lg px-2.5 text-xs font-bold transition-colors"
              :class="item.claimed
                ? 'bg-chip text-muted line-through'
                : 'bg-brand-soft text-brand-ink hover:bg-brand/20'"
              :aria-label="copiedCode === item.code ? '已复制' : `复制兑换码 ${item.code}`"
              @click="copyRedeemCode(item.code)"
            >
              <span class="truncate">{{ item.code }}</span>
              <Check v-if="copiedCode === item.code" :size="13" class="shrink-0" aria-hidden="true" />
              <Copy v-else :size="12" class="shrink-0 opacity-65" aria-hidden="true" />
            </button>

            <button
              type="button"
              class="ml-auto inline-flex h-8 shrink-0 items-center gap-1 rounded-full border px-2.5 text-[11px] font-medium transition-colors"
              :class="item.claimed
                ? 'border-ok/40 bg-ok/10 text-ok'
                : 'border-line text-muted hover:border-brand/40 hover:bg-chip hover:text-ink'"
              :aria-pressed="item.claimed"
              :aria-label="item.claimed ? `取消 ${item.code} 已领标记` : `标记 ${item.code} 为已领`"
              @click="toggleCodeClaimed(item.code, item.community)"
            >
              <CheckCircle2 v-if="item.claimed" :size="13" aria-hidden="true" />
              <Circle v-else :size="13" aria-hidden="true" />
              <span>{{ item.claimed ? '已领' : '标记已领' }}</span>
            </button>

            <a
              v-if="item.url"
              :href="item.url"
              target="_blank"
              rel="noopener noreferrer"
              class="grid size-7 shrink-0 place-items-center rounded-md text-muted transition-colors hover:bg-chip hover:text-ink"
              :aria-label="`查看兑换码 ${item.code} 原文`"
            >
              <ArrowUpRight :size="13" aria-hidden="true" />
            </a>
          </div>

          <div class="flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
            <span v-if="community === 'all' && item.game" class="rounded px-1.5 py-0.5 text-[10px] font-semibold" :class="item.chip">
              {{ item.game }}
            </span>
            <span class="rounded px-1.5 py-0.5 text-[10px] font-semibold" :class="codeSourceClass(item.source.tone)">
              {{ item.source.label }}
            </span>
            <span v-if="item.server" class="rounded border border-line px-1.5 py-0.5 text-[10px] font-medium text-ink-2">
              {{ item.server }}
            </span>
            <span v-if="item.reward" class="truncate text-ink-2">{{ item.reward }}</span>
            <span class="tabular-nums" :class="{ 'font-semibold text-hot': item.expiry.urgent && !item.claimed }">
              {{ item.expiry.text }}
            </span>
          </div>
        </div>
            </div>
          </div>
        </div>
      </section>
    </SmoothCollapse>

    <!-- 主内容区：横向甘特时间轴 / 手机重点清单 / 经典月历视图平滑切换 -->
    <Transition name="sd-view-fade" mode="out-in">
      <div
        v-if="viewMode === 'timeline'"
        key="timeline"
        class="grid items-start gap-4 transition-opacity duration-200 md:gap-5 xl:grid-cols-[minmax(0,1fr)_340px]"
        :class="{ 'opacity-65': status === 'pending' && rawItems.length > 0 }"
      >
        <div class="min-w-0" :class="mobileTimelineMode === 'gantt' ? 'block' : 'hidden md:block'">
          <CalendarTimeline
            :model="timelineModel"
            :selected-id="selectedTimelineId"
            :completed-ids="completedIdSet"
            :time-zone="timezone"
            :span-days="spanDays"
            :loading="status === 'pending'"
            :error="error"
            @select="selectTimelineEntry"
            @select-cluster="selectTimelineCluster"
            @shift="shiftTimeline"
            @today="resetTimelineToday"
            @update:span-days="updateSpanDays"
            @refresh="refresh()"
          />
        </div>

        <!-- 手机端默认显示重点清单；桌面端（xl+）常驻右侧详情 / 近期重点面板 -->
        <section
          ref="detailsPanel"
          class="panel flex min-w-0 scroll-mt-28 flex-col overflow-hidden xl:sticky xl:top-[88px] xl:max-h-[calc(100dvh-112px)]"
          :class="mobileTimelineMode === 'agenda' ? 'flex' : 'hidden xl:flex'"
          aria-live="polite"
        >
        <template v-if="selectedTimelineEntry">
          <header class="flex shrink-0 items-center justify-between gap-2 border-b border-line px-5 py-3.5">
            <h2 class="text-base font-bold text-ink">日程详情</h2>
            <button
              type="button"
              class="inline-flex h-8 items-center gap-1 rounded-full px-2.5 text-xs text-muted transition-colors hover:bg-chip hover:text-ink"
              @click="selectedTimelineId = null"
            >
              <X :size="14" aria-hidden="true" />
              返回重点
            </button>
          </header>
          <div class="min-h-0 overflow-y-auto px-5 py-4">
            <div class="mb-2.5 flex flex-wrap items-center gap-2 text-[11px] text-muted">
              <span v-if="communityMeta(selectedTimelineEntry.community)" class="rounded-md px-1.5 py-0.5 font-semibold" :class="itemColor(selectedTimelineEntry)">
                {{ communityMeta(selectedTimelineEntry.community)!.label }}
              </span>
              <span class="rounded-md bg-chip px-1.5 py-0.5 font-medium text-ink-2">
                {{ kindLabels[selectedTimelineEntry.kind] ?? '活动' }}
              </span>
              <span v-if="selectedTimelineEntry.delayed" class="font-medium text-warn">时间已调整</span>
            </div>

            <NuxtLink
              :to="`/contents/${selectedTimelineEntry.content_id}`"
              class="block break-words text-base font-bold leading-snug text-ink hover:text-brand-ink"
              :class="{ 'line-through opacity-65': isScheduleCompleted(selectedTimelineEntry.id) }"
            >
              {{ displayTitle(selectedTimelineEntry) }}
            </NuxtLink>

            <div class="mt-3 rounded-xl border border-line-soft bg-chip/35 p-3">
              <p class="text-xs font-medium tabular-nums text-ink-2">{{ timeRange(selectedTimelineEntry) }}</p>
              <p class="mt-1 text-[11px] text-muted">时区：{{ tzInfo.label }}</p>
              <div v-if="selectedEntryStatus" class="mt-2.5">
                <div class="flex items-center justify-between text-xs">
                  <span class="font-semibold" :class="selectedEntryStatus.urgent ? 'text-hot' : 'text-ink-2'">
                    {{ selectedEntryStatus.label }}
                  </span>
                  <span v-if="selectedEntryStatus.progress !== null" class="num text-[11px] text-muted">
                    {{ selectedEntryStatus.progress }}%
                  </span>
                </div>
                <div v-if="selectedEntryStatus.progress !== null" class="mt-1.5 h-1.5 overflow-hidden rounded-full bg-line">
                  <div
                    class="h-full rounded-full transition-all"
                    :class="selectedEntryStatus.urgent ? 'bg-hot' : itemDot(selectedTimelineEntry)"
                    :style="{ width: `${selectedEntryStatus.progress}%` }"
                  />
                </div>
              </div>
            </div>

            <div class="mt-4 flex flex-col gap-2">
              <button
                type="button"
                class="inline-flex h-11 w-full items-center justify-center gap-2 rounded-xl border text-sm font-semibold transition-colors"
                :class="isScheduleCompleted(selectedTimelineEntry.id)
                  ? 'border-ok/40 bg-ok/10 text-ok hover:bg-ok/15'
                  : 'border-line bg-card text-ink hover:border-brand/50 hover:bg-chip'"
                :aria-pressed="isScheduleCompleted(selectedTimelineEntry.id)"
                @click="toggleScheduleCompleted(selectedTimelineEntry.id)"
              >
                <CheckCircle2 v-if="isScheduleCompleted(selectedTimelineEntry.id)" :size="16" aria-hidden="true" />
                <Circle v-else :size="16" aria-hidden="true" />
                {{ isScheduleCompleted(selectedTimelineEntry.id) ? '已完成（点击取消）' : '标记为已完成' }}
              </button>

              <div class="mt-1 flex flex-wrap items-center gap-x-5 gap-y-1 text-xs">
                <NuxtLink :to="`/contents/${selectedTimelineEntry.content_id}`" class="link inline-flex min-h-10 items-center">
                  站内详情
                </NuxtLink>
                <a v-if="selectedTimelineEntry.url" :href="selectedTimelineEntry.url" target="_blank" rel="noopener noreferrer" class="link inline-flex min-h-10 items-center gap-1">
                  原文<ArrowUpRight :size="12" aria-hidden="true" />
                </a>
                <a :href="`/api/calendar/${selectedTimelineEntry.id}.ics`" class="link inline-flex min-h-10 items-center">
                  加入日历 (.ics)
                </a>
              </div>
            </div>
          </div>
        </template>

        <template v-else-if="selectedCluster">
          <header class="flex shrink-0 items-center justify-between gap-2 border-b border-line px-5 py-3.5">
            <div class="min-w-0">
              <h2 class="truncate text-base font-bold text-ink">{{ formatIsoMonthDay(selectedCluster.day) }} 同日日程</h2>
              <p class="mt-0.5 text-xs text-muted">
                {{ communityMeta(selectedCluster.community)?.label ?? '' }} · 折叠的 {{ selectedCluster.entries.length }} 项单点安排
              </p>
            </div>
            <button
              type="button"
              class="inline-flex h-8 shrink-0 items-center gap-1 rounded-full px-2.5 text-xs text-muted transition-colors hover:bg-chip hover:text-ink"
              @click="selectedCluster = null"
            >
              <X :size="14" aria-hidden="true" />
              返回重点
            </button>
          </header>
          <div class="min-h-0 overflow-y-auto divide-y divide-line-soft min-[560px]:grid min-[560px]:grid-cols-2 min-[560px]:divide-y-0 xl:block xl:divide-y">
            <article
              v-for="item in selectedCluster.entries"
              :key="item.id"
              class="flex items-start justify-between gap-2.5 px-3.5 py-2.5 transition-colors hover:bg-chip/30 min-[560px]:border-b min-[560px]:border-line-soft min-[560px]:odd:border-r md:px-4 xl:border-0 xl:px-5 xl:py-3"
              :class="{ 'opacity-55': isScheduleCompleted(item.id) }"
            >
              <div class="min-w-0 flex-1">
                <div class="mb-1 flex items-center gap-1.5 text-[11px] text-muted">
                  <span class="rounded bg-chip px-1.5 py-0.5 font-medium text-ink-2">{{ kindLabels[item.kind] ?? '节点' }}</span>
                  <span class="mono truncate">{{ timeRange(item) }}</span>
                </div>
                <button
                  type="button"
                  class="block w-full break-words text-left text-[13px] font-semibold leading-snug text-ink hover:text-brand-ink"
                  :class="{ 'line-through': isScheduleCompleted(item.id) }"
                  @click="selectTimelineEntry(item)"
                >
                  {{ displayTitle(item) }}
                </button>
              </div>
              <button
                type="button"
                class="mt-0.5 grid size-7 shrink-0 place-items-center rounded-full border transition-colors"
                :class="isScheduleCompleted(item.id)
                  ? 'border-ok/40 bg-ok/10 text-ok'
                  : 'border-line text-muted hover:border-brand/40 hover:bg-chip hover:text-ink'"
                :aria-pressed="isScheduleCompleted(item.id)"
                :aria-label="isScheduleCompleted(item.id) ? `取消 ${displayTitle(item)} 已完成标记` : `标记 ${displayTitle(item)} 为已完成`"
                @click="toggleScheduleCompleted(item.id)"
              >
                <CheckCircle2 v-if="isScheduleCompleted(item.id)" :size="14" aria-hidden="true" />
                <Circle v-else :size="14" aria-hidden="true" />
              </button>
            </article>
          </div>
        </template>

        <template v-else>
          <header class="flex shrink-0 items-baseline justify-between gap-2 border-b border-line px-3.5 py-3 md:px-5 md:py-3.5">
            <div class="min-w-0">
              <h2 class="text-base font-bold text-ink">近期重点与临期提醒</h2>
              <p class="mt-0.5 text-xs text-muted">
                <template v-if="status === 'pending' && !rawItems.length">
                  <span class="sd-skeleton inline-block h-3 w-36 rounded align-middle" aria-hidden="true" />
                  <span class="sr-only">正在同步日程…</span>
                </template>
                <template v-else>{{ `窗口内 ${allTimelineHighlights.length} 项进行中 / 即将开启 · ${tzInfo.shortLabel}` }}</template>
              </p>
            </div>
          </header>
          <div class="min-h-0 overflow-y-auto">
            <UiSkeleton v-if="status === 'pending' && !rawItems.length" variant="agenda" :rows="4" label="正在加载日程…" />
            <p v-else-if="!timelineHighlights.length" class="px-4 py-10 text-sm text-muted md:px-5">当前筛选窗口内暂无进行中或即将开始的日程。</p>
            <!-- 手机单列左右均衡排布；宽屏手机/平板/分屏(560px-1279px)双列网格消除右侧大块留白；xl+ 回归右侧窄栏单列 -->
            <div v-else class="divide-y divide-line-soft min-[560px]:grid min-[560px]:grid-cols-2 min-[560px]:divide-y-0 xl:block xl:divide-y">
              <article
                v-for="item in timelineHighlights"
                :key="item.entry.id"
                class="flex flex-col justify-between gap-1.5 px-3.5 py-2.5 transition-colors hover:bg-chip/30 min-[560px]:border-b min-[560px]:border-line-soft min-[560px]:odd:border-r md:px-4 xl:border-0 xl:px-4 xl:py-3"
                :class="{ 'opacity-55': item.completed }"
              >
                <div class="flex items-center gap-1.5 text-[11px] text-muted">
                  <span v-if="community === 'all' && communityMeta(item.entry.community)" class="shrink-0 rounded px-1.5 py-px font-semibold" :class="itemColor(item.entry)">
                    {{ communityMeta(item.entry.community)!.label }}
                  </span>
                  <span class="shrink-0 rounded bg-chip px-1.5 py-px text-[10px] font-medium text-ink-2">{{ KIND_LABELS[item.entry.kind] ?? '活动' }}</span>
                  <span class="mono min-w-0 truncate text-faint">{{ timeRange(item.entry) }}</span>
                  <span
                    class="ml-auto inline-flex h-5 shrink-0 items-center whitespace-nowrap rounded-full px-2 text-[11px] font-semibold tabular-nums"
                    :class="item.endingSoon && !item.completed ? 'bg-hot/12 text-hot' : 'bg-chip text-ink-2'"
                  >
                    {{ item.badge }}
                  </span>
                  <button
                    type="button"
                    class="grid size-6 shrink-0 place-items-center rounded-full border transition-colors"
                    :class="item.completed
                      ? 'border-ok/40 bg-ok/10 text-ok'
                      : 'border-line text-muted hover:border-brand/40 hover:bg-chip hover:text-ink'"
                    :aria-pressed="item.completed"
                    :aria-label="item.completed ? `取消 ${displayTitle(item.entry)} 已完成标记` : `标记 ${displayTitle(item.entry)} 为已完成`"
                    @click="toggleScheduleCompleted(item.entry.id)"
                  >
                    <CheckCircle2 v-if="item.completed" :size="13" aria-hidden="true" />
                    <Circle v-else :size="13" aria-hidden="true" />
                  </button>
                </div>
                <button
                  type="button"
                  class="line-clamp-2 w-full text-left text-[13.5px] font-semibold leading-snug text-ink hover:text-brand-ink"
                  :class="{ 'line-through': item.completed }"
                  :title="displayTitle(item.entry)"
                  @click="selectTimelineEntry(item.entry)"
                >
                  {{ displayTitle(item.entry) }}
                </button>
                <div v-if="item.progress !== null" class="h-1 w-full overflow-hidden rounded-full bg-line-soft" aria-hidden="true">
                  <div
                    class="h-full rounded-full"
                    :class="item.endingSoon && !item.completed ? 'bg-hot' : itemDot(item.entry)"
                    :style="{ width: `${item.progress}%` }"
                  />
                </div>
              </article>
            </div>
            <button
              v-if="allTimelineHighlights.length > 10"
              type="button"
              class="w-full border-t border-line-soft py-2.5 text-center text-xs font-medium text-brand-ink transition-colors hover:bg-chip/40"
              @click="highlightsExpanded = !highlightsExpanded"
            >
              {{ highlightsExpanded ? '收起部分日程' : `展开全部 ${allTimelineHighlights.length} 项进行中 / 即将开启` }}
            </button>
          </div>
        </template>
      </section>
    </div>

    <!-- 主内容区：经典月历视图（同样支持时区切换、分类过滤与已完成打卡） -->
      <div
        v-else
        key="month"
        class="grid items-start gap-5 transition-opacity duration-200 xl:grid-cols-[minmax(0,1fr)_340px]"
        :class="{ 'opacity-65': status === 'pending' && rawItems.length > 0 }"
      >
      <section class="panel min-w-0 overflow-hidden" :aria-label="`${monthLabel}月历`" :aria-busy="status === 'pending'">
        <div class="flex items-center justify-between gap-2 px-3 py-2.5 sm:px-5 sm:py-3">
          <div class="flex min-w-0 items-baseline gap-2">
            <h2 class="num whitespace-nowrap text-lg font-bold text-ink sm:text-xl">{{ monthLabel }}</h2>
            <span class="shrink-0 whitespace-nowrap rounded-md bg-chip px-1.5 py-0.5 text-[10px] font-medium text-muted sm:text-[11px]">{{ tzInfo.shortLabel }}</span>
          </div>
          <nav aria-label="月份切换" class="flex shrink-0 items-center gap-0.5">
            <button type="button" class="grid size-9 place-items-center rounded-[10px] text-ink-2 transition-colors hover:bg-chip sm:size-11" aria-label="上个月" :disabled="month === '1900-01'" @click="changeMonth(-1)"><ChevronLeft :size="18" aria-hidden="true" /></button>
            <button type="button" class="h-9 rounded-[10px] px-2 text-xs text-ink-2 transition-colors hover:bg-chip sm:h-11 sm:px-2.5 sm:text-[13px]" @click="goToToday">今天</button>
            <button type="button" class="grid size-9 place-items-center rounded-[10px] text-ink-2 transition-colors hover:bg-chip sm:size-11" aria-label="下个月" :disabled="month === '2199-12'" @click="changeMonth(1)"><ChevronRight :size="18" aria-hidden="true" /></button>
          </nav>
        </div>
        <p v-if="error" role="alert" class="border-t border-line px-4 py-3 text-sm text-muted">
          日程加载失败，<button type="button" class="link" @click="refresh()">重新加载</button>
        </p>
        <table class="w-full table-fixed border-collapse" :aria-label="`${monthLabel}日期`">
          <thead>
            <tr class="border-y border-line">
              <th v-for="(day, index) in weekdays" :key="day" scope="col" class="py-2.5 text-center text-xs font-medium" :class="index > 4 ? 'text-faint' : 'text-muted'">{{ day }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(week, index) in weeks" :key="index">
              <td v-for="day in week" :key="day.date" class="border-b border-r border-line-soft p-0 align-top last:border-r-0">
                <button
                  type="button"
                  class="relative flex h-[68px] w-full min-w-0 flex-col text-left transition-colors hover:bg-brand/5 focus-visible:z-10 focus-visible:outline-offset-[-2px] sm:h-24"
                  :class="selectedDay === day.date ? 'bg-brand/8 ring-1 ring-inset ring-brand/70' : !day.inMonth ? 'bg-chip/25 opacity-50' : ''"
                  :aria-label="`${day.date}，${day.milestones.length} 项开始或结束的安排${day.date === today ? '，今天' : ''}`"
                  :aria-pressed="selectedDay === day.date"
                  :aria-current="day.date === today ? 'date' : undefined"
                  @click="selectDate(day.date)"
                >
                  <span class="mx-1 mt-1 grid size-7 shrink-0 place-items-center rounded-full text-sm tabular-nums sm:mx-1.5 sm:mt-1.5" :class="day.date === today ? 'bg-brand font-semibold text-white dark:bg-blue-600' : 'text-ink-2'">{{ day.number }}</span>
                  <span class="mt-1 hidden w-full min-w-0 space-y-1 px-2 sm:block">
                    <span
                      v-for="point in day.milestones.slice(0, 2)"
                      :key="`${point.entry.id}-${point.phase}`"
                      class="flex min-w-0 items-center gap-1.5 text-[11px] leading-4"
                      :class="{ 'opacity-45 line-through': isScheduleCompleted(point.entry.id) }"
                      :title="`${communityMeta(point.entry.community)?.label ?? ''} · ${pointLabel(point)} · ${displayTitle(point.entry)}`"
                    >
                      <Check v-if="isScheduleCompleted(point.entry.id)" :size="10" class="shrink-0 text-ok" aria-hidden="true" />
                      <span v-else class="size-1.5 shrink-0 rounded-full" :class="itemDot(point.entry)" aria-hidden="true" />
                      <span class="shrink-0 text-[10px]" :class="['end', 'deadline'].includes(point.phase) ? 'text-hot' : 'text-muted'">{{ pointLabel(point) }}</span>
                      <span class="min-w-0 truncate text-ink-2">{{ displayTitle(point.entry) }}</span>
                    </span>
                    <span v-if="day.milestones.length > 2" class="block text-[10px] text-muted">+{{ day.milestones.length - 2 }} 项</span>
                  </span>
                  <span v-if="day.milestones.length" class="mt-1 flex w-full flex-col items-center gap-1 sm:hidden">
                    <span class="flex gap-1" aria-hidden="true"><span v-for="point in day.milestones.slice(0, 3)" :key="`${point.entry.id}-${point.phase}`" class="size-1 rounded-full" :class="itemDot(point.entry)" /></span>
                    <span class="text-[10px] text-muted">{{ day.milestones.length }} 项</span>
                  </span>
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </section>

      <section ref="detailsPanel" class="panel flex min-w-0 scroll-mt-28 flex-col overflow-hidden xl:sticky xl:top-[88px] xl:max-h-[calc(100dvh-112px)]" aria-labelledby="selected-date-title">
        <header class="shrink-0 border-b border-line px-3.5 py-3 md:px-5 md:py-4" aria-live="polite">
          <h2 id="selected-date-title" class="text-lg font-bold text-ink">{{ selectedLabel }}</h2>
          <p class="mt-1 text-xs text-muted">
            <template v-if="status === 'pending' && !rawItems.length">
              <span class="sd-skeleton inline-block h-3 w-36 rounded align-middle" aria-hidden="true" />
              <span class="sr-only">正在同步日程…</span>
            </template>
            <template v-else>{{ `${selectedMilestones.length} 项开始 / 结束 · ${ongoingItems.length} 项持续进行` }}</template>
          </p>
        </header>
        <div class="min-h-0 overflow-y-auto">
          <UiSkeleton v-if="status === 'pending' && !rawItems.length" variant="agenda" :rows="4" label="正在加载日程…" />
          <p v-else-if="error" class="px-5 py-8 text-sm text-muted">日程暂时无法显示。</p>
          <template v-else>
            <section v-for="group in detailGroups" :key="group.key">
              <button
                v-if="group.collapsible && group.items.length"
                type="button"
                class="flex min-h-12 w-full items-center justify-between gap-3 border-t border-line bg-chip/30 px-5 py-3 text-left text-[13px] text-ink-2 transition-colors hover:bg-chip/60"
                :aria-expanded="ongoingOpen"
                aria-controls="ongoing-schedules"
                @click="ongoingOpen = !ongoingOpen"
              >
                <span>持续进行 <span class="num ml-1 font-semibold">{{ group.items.length }}</span></span>
                <ChevronDown :size="16" class="transition-transform" :class="{ 'rotate-180': ongoingOpen }" aria-hidden="true" />
              </button>
              <div
                v-if="!group.collapsible || ongoingOpen"
                :id="group.collapsible ? 'ongoing-schedules' : undefined"
                class="divide-y divide-line-soft min-[560px]:grid min-[560px]:grid-cols-2 min-[560px]:divide-y-0 xl:block xl:divide-y"
              >
                <article
                  v-for="point in group.items"
                  :key="`${point.entry.id}-${point.phase}`"
                  class="px-3.5 pb-2 pt-3 transition-opacity min-[560px]:border-b min-[560px]:border-line-soft min-[560px]:odd:border-r md:px-4 xl:border-0 xl:px-5 xl:pt-3.5"
                  :class="{ 'opacity-60': isScheduleCompleted(point.entry.id) }"
                >
                  <div class="mb-1.5 flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
                    <span v-if="community === 'all' && communityMeta(point.entry.community)" class="rounded-md px-1.5 py-0.5 font-medium" :class="itemColor(point.entry)">{{ communityMeta(point.entry.community)!.label }}</span>
                    <span :class="{ 'font-semibold text-hot': ['end', 'deadline'].includes(point.phase) }">{{ pointLabel(point) }}</span>
                    <span v-if="point.entry.delayed" class="text-warn">时间已调整</span>
                    <span v-if="point.phase !== 'ongoing'" class="mono ml-auto text-xs text-ink-2">{{ pointTime(point) }}</span>
                  </div>
                  <NuxtLink
                    :to="`/contents/${point.entry.content_id}`"
                    class="block break-words text-sm font-semibold leading-snug text-ink hover:text-brand-ink"
                    :class="{ 'line-through': isScheduleCompleted(point.entry.id) }"
                  >
                    {{ displayTitle(point.entry) }}
                  </NuxtLink>
                  <p class="mt-1 text-xs leading-relaxed tabular-nums text-muted">{{ timeRange(point.entry) }}</p>
                  <div class="mt-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs">
                    <button
                      type="button"
                      class="inline-flex h-8 items-center gap-1 rounded-full border px-2.5 text-[11px] font-medium transition-colors"
                      :class="isScheduleCompleted(point.entry.id)
                        ? 'border-ok/40 bg-ok/10 text-ok'
                        : 'border-line text-muted hover:border-brand/40 hover:bg-chip hover:text-ink'"
                      :aria-pressed="isScheduleCompleted(point.entry.id)"
                      @click="toggleScheduleCompleted(point.entry.id)"
                    >
                      <CheckCircle2 v-if="isScheduleCompleted(point.entry.id)" :size="13" aria-hidden="true" />
                      <Circle v-else :size="13" aria-hidden="true" />
                      {{ isScheduleCompleted(point.entry.id) ? '已完成' : '标记完成' }}
                    </button>
                    <a v-if="point.entry.url" :href="point.entry.url" target="_blank" rel="noopener noreferrer" class="link inline-flex min-h-9 items-center gap-1">原文<ArrowUpRight :size="12" aria-hidden="true" /></a>
                    <a :href="`/api/calendar/${point.entry.id}.ics`" class="link inline-flex min-h-9 items-center" :aria-label="`将${displayTitle(point.entry)}加入日历`">加入日历</a>
                  </div>
                </article>
                <p v-if="!group.collapsible && !group.items.length" class="col-span-full px-5 py-10 text-sm leading-relaxed text-muted">这一天没有开始或结束的安排。</p>
              </div>
            </section>
          </template>
        </div>
      </section>
      </div>
    </Transition>

    <!-- 手机端右侧筛选与设置抽屉 -->
    <UiDrawer v-model:open="mobileFilterOpen" side="right" title="筛选与日历设置" :description="`${tzInfo.shortLabel} · 共 ${filteredItems.length} 项日程`">
      <div class="space-y-5">
        <section>
          <p class="mb-2 text-xs font-semibold text-muted">游戏范围</p>
          <div class="grid grid-cols-2 gap-1.5">
            <button
              v-for="filter in filters"
              :key="filter.key"
              type="button"
              class="flex h-9 items-center gap-1.5 rounded-xl border px-2.5 text-xs transition-colors"
              :class="community === filter.key ? 'border-brand/50 bg-brand-soft font-semibold text-brand-ink' : 'border-line bg-card text-ink-2 hover:bg-chip'"
              :aria-pressed="community === filter.key"
              @click="community = filter.key"
            >
              <span v-if="filter.key !== 'all'" class="size-1.5 shrink-0 rounded-full" :class="communityClasses(filter.color).dot" aria-hidden="true" />
              <span class="truncate">{{ filter.label }}</span>
            </button>
          </div>
        </section>

        <section>
          <p class="mb-2 text-xs font-semibold text-muted">日程类型</p>
          <div class="flex flex-wrap gap-1.5">
            <button
              v-for="item in kindFilters"
              :key="item.key"
              type="button"
              class="inline-flex h-8 items-center gap-1 rounded-full border px-3 text-xs font-medium transition-colors"
              :class="selectedKind === item.key ? 'border-brand/50 bg-brand-soft text-brand-ink' : 'border-line bg-card text-ink-2 hover:bg-chip'"
              :aria-pressed="selectedKind === item.key"
              @click="selectedKind = item.key"
            >
              <span>{{ item.label }}</span>
              <span v-if="kindCounts[item.key]" class="num text-[11px] opacity-70">{{ kindCounts[item.key] }}</span>
            </button>
          </div>
        </section>

        <section class="flex items-center justify-between gap-3 rounded-xl border border-line-soft bg-canvas/50 px-3.5 py-2.5">
          <div>
            <p class="text-xs font-semibold text-ink">隐藏已完成</p>
            <p class="text-[11px] text-muted">
              {{ completedInViewCount > 0 ? `当前视图已打卡 ${completedInViewCount} 项` : '打卡后可一键隐藏' }}
            </p>
          </div>
          <button
            type="button"
            class="inline-flex h-8 shrink-0 items-center gap-1 rounded-full border px-3 text-xs font-medium transition-colors"
            :class="hideCompleted ? 'border-ok/50 bg-ok/10 text-ok' : 'border-line bg-card text-muted'"
            :aria-pressed="hideCompleted"
            @click="hideCompleted = !hideCompleted"
          >
            <EyeOff :size="13" aria-hidden="true" />
            {{ hideCompleted ? '已隐藏' : '未隐藏' }}
          </button>
        </section>

        <section>
          <label class="block text-xs font-semibold text-muted">
            显示时区
            <select
              :value="timezone"
              class="select mt-1.5 h-10 w-full text-xs font-medium text-ink"
              @change="onTimezoneChange"
            >
              <option v-for="opt in CALENDAR_TIMEZONES" :key="opt.id" :value="opt.id" class="bg-card text-ink">
                {{ opt.label }}
              </option>
            </select>
          </label>
        </section>

        <section class="space-y-2 rounded-xl border border-line-soft bg-canvas/50 p-3">
          <p class="text-xs font-semibold text-ink">订阅到系统日历（{{ activeFilterLabel }} · .ics）</p>
          <input
            :value="icsHttpUrl || icsPath"
            readonly
            aria-label="日历订阅地址"
            class="input mono h-9 w-full text-[11px]"
            @focus="($event.target as HTMLInputElement).select()"
          >
          <div class="grid grid-cols-2 gap-2">
            <button type="button" class="inline-flex h-9 items-center justify-center gap-1.5 rounded-[10px] border border-line bg-card text-xs font-semibold text-ink-2 hover:bg-chip" @click="copyIcsUrl">
              <Check v-if="icsCopied" :size="13" /><Copy v-else :size="13" />{{ icsCopied ? '已复制' : '复制地址' }}
            </button>
            <a :href="webcalUrl" class="btn-primary inline-flex h-9 items-center justify-center gap-1.5 text-xs">
              <CalendarPlus :size="13" aria-hidden="true" />系统日历打开
            </a>
          </div>
        </section>
      </div>

      <template #footer>
        <button
          type="button"
          class="h-10 flex-1 rounded-[10px] border border-line text-xs font-semibold text-ink-2 transition-colors hover:bg-chip disabled:opacity-40"
          :disabled="mobileFilterCount === 0"
          @click="resetCalendarFilters"
        >
          重置筛选
        </button>
        <button
          type="button"
          class="btn-primary h-10 flex-[1.6] text-xs"
          @click="mobileFilterOpen = false"
        >
          查看 {{ filteredItems.length }} 项日程
        </button>
      </template>
    </UiDrawer>

    <!-- 移动端 / 平板点击日程或同日聚合时的底部详情抽屉（不再强制滚到页面最底） -->
    <UiDrawer
      v-model:open="mobileDetailOpen"
      side="bottom"
      :title="selectedCluster ? `${formatIsoMonthDay(selectedCluster.day)} 同日日程` : '日程详情'"
      :description="selectedCluster
        ? `${communityMeta(selectedCluster.community)?.label ?? ''} · 共 ${selectedCluster.entries.length} 项折叠单点`
        : (selectedTimelineEntry ? `${communityMeta(selectedTimelineEntry.community)?.label ?? ''} · ${kindLabels[selectedTimelineEntry.kind] ?? '活动'}` : '')"
    >
      <div v-if="selectedCluster" class="-mx-4 divide-y divide-line-soft">
        <article
          v-for="item in selectedCluster.entries"
          :key="item.id"
          class="flex items-start gap-2.5 px-4 py-3"
          :class="{ 'opacity-55': isScheduleCompleted(item.id) }"
        >
          <button
            type="button"
            class="mt-0.5 shrink-0 text-muted hover:text-brand-ink"
            :aria-label="isScheduleCompleted(item.id) ? '取消完成标记' : '标记为已完成'"
            @click="toggleScheduleCompleted(item.id)"
          >
            <CheckCircle2 v-if="isScheduleCompleted(item.id)" :size="16" class="text-ok" aria-hidden="true" />
            <Circle v-else :size="16" aria-hidden="true" />
          </button>
          <div class="min-w-0 flex-1">
            <div class="mb-1 flex items-center gap-1.5 text-[11px] text-muted">
              <span class="rounded bg-chip px-1.5 py-0.5 font-medium text-ink-2">{{ kindLabels[item.kind] ?? '节点' }}</span>
              <span class="mono">{{ timeRange(item) }}</span>
            </div>
            <button
              type="button"
              class="block w-full break-words text-left text-sm font-semibold leading-snug text-ink hover:text-brand-ink"
              :class="{ 'line-through': isScheduleCompleted(item.id) }"
              @click="selectTimelineEntry(item)"
            >
              {{ displayTitle(item) }}
            </button>
          </div>
        </article>
      </div>
      <div v-else-if="selectedTimelineEntry" class="space-y-4">
        <div class="flex flex-wrap items-center gap-2 text-[11px] text-muted">
          <span v-if="communityMeta(selectedTimelineEntry.community)" class="rounded-md px-1.5 py-0.5 font-semibold" :class="itemColor(selectedTimelineEntry)">
            {{ communityMeta(selectedTimelineEntry.community)!.label }}
          </span>
          <span class="rounded-md bg-chip px-1.5 py-0.5 font-medium text-ink-2">
            {{ kindLabels[selectedTimelineEntry.kind] ?? '活动' }}
          </span>
          <span v-if="selectedTimelineEntry.delayed" class="font-medium text-warn">时间已调整</span>
        </div>

        <NuxtLink
          :to="`/contents/${selectedTimelineEntry.content_id}`"
          class="block break-words text-base font-bold leading-snug text-ink hover:text-brand-ink"
          :class="{ 'line-through opacity-65': isScheduleCompleted(selectedTimelineEntry.id) }"
        >
          {{ displayTitle(selectedTimelineEntry) }}
        </NuxtLink>

        <div class="rounded-xl border border-line-soft bg-chip/35 p-3">
          <p class="text-xs font-medium tabular-nums text-ink-2">{{ timeRange(selectedTimelineEntry) }}</p>
          <p class="mt-1 text-[11px] text-muted">时区：{{ tzInfo.label }}</p>
          <div v-if="selectedEntryStatus" class="mt-2.5">
            <div class="flex items-center justify-between text-xs">
              <span class="font-semibold" :class="selectedEntryStatus.urgent ? 'text-hot' : 'text-ink-2'">
                {{ selectedEntryStatus.label }}
              </span>
              <span v-if="selectedEntryStatus.progress !== null" class="num text-[11px] text-muted">
                {{ selectedEntryStatus.progress }}%
              </span>
            </div>
            <div v-if="selectedEntryStatus.progress !== null" class="mt-1.5 h-1.5 overflow-hidden rounded-full bg-line">
              <div
                class="h-full rounded-full transition-all"
                :class="selectedEntryStatus.urgent ? 'bg-hot' : itemDot(selectedTimelineEntry)"
                :style="{ width: `${selectedEntryStatus.progress}%` }"
              />
            </div>
          </div>
        </div>

        <div class="flex flex-wrap items-center gap-x-5 gap-y-1 text-xs">
          <NuxtLink :to="`/contents/${selectedTimelineEntry.content_id}`" class="link inline-flex min-h-10 items-center">
            站内详情
          </NuxtLink>
          <a v-if="selectedTimelineEntry.url" :href="selectedTimelineEntry.url" target="_blank" rel="noopener noreferrer" class="link inline-flex min-h-10 items-center gap-1">
            原文<ArrowUpRight :size="12" aria-hidden="true" />
          </a>
          <a :href="`/api/calendar/${selectedTimelineEntry.id}.ics`" class="link inline-flex min-h-10 items-center">
            加入日历 (.ics)
          </a>
        </div>
      </div>

      <template v-if="selectedTimelineEntry" #footer>
        <button
          type="button"
          class="inline-flex h-11 w-full items-center justify-center gap-2 rounded-xl border text-sm font-semibold transition-colors"
          :class="isScheduleCompleted(selectedTimelineEntry.id)
            ? 'border-ok/40 bg-ok/10 text-ok hover:bg-ok/15'
            : 'border-line bg-card text-ink hover:border-brand/50 hover:bg-chip'"
          :aria-pressed="isScheduleCompleted(selectedTimelineEntry.id)"
          @click="toggleScheduleCompleted(selectedTimelineEntry.id)"
        >
          <CheckCircle2 v-if="isScheduleCompleted(selectedTimelineEntry.id)" :size="16" aria-hidden="true" />
          <Circle v-else :size="16" aria-hidden="true" />
          {{ isScheduleCompleted(selectedTimelineEntry.id) ? '已完成（点击取消）' : '标记为已完成' }}
        </button>
      </template>
    </UiDrawer>
  </div>
</template>
