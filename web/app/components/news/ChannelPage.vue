<script setup lang="ts">
import { ArrowUpRight, Flame, RefreshCw, Search } from 'lucide-vue-next'
import { channelThemeClass, communityMeta } from '~/composables/useGameSection'
import { fmtTime } from '~/utils/admin-types'
import { platformMeta, type Platform } from '~/utils/data'
import { imageSrcset, imageUrl } from '~/utils/image'
import { newsChannelCopy } from '~/utils/lexicon'
import { beijingParts, compactTime } from '~/utils/schedule'
import { hangClass } from '~/utils/text'

interface NewsItem {
  id: number | string
  path?: string
  image?: string | null
  engine?: string
  headline: string
  summary: string
  original_title: string
  kind: 'report' | 'rumor'
  verification?: 'verified' | 'pending' | 'unreviewed'
  topics: string[]
  platform: string
  source_name: string
  published_at: string | null
  url: string | null
  references: { url: string; label: string }[]
  story_id: number | null
  report_count: number
  participant_count: number
  heat: number
  selected: boolean
  score: number | null
  latest_at: string
  updated_at: string
  sources: NewsItem[]
  developments: (NewsItem & { event_id: number | null })[]
}
interface NewsStats {
  day: number
  week: number
}
interface NewsList {
  engine?: string
  items: NewsItem[]
  total: number
  topics: string[]
  stats?: NewsStats
  sources: { name: string; platform: string; status: string; last_success_at: string | null; interval_minutes: number }[]
}

const props = defineProps<{ community: string }>()
const meta = computed(() => communityMeta(props.community))
const copy = computed(() => newsChannelCopy(props.community, meta.value?.label || props.community))
const apiBase = computed(() => (props.community === 'ai' ? '/api/ai-news' : `/api/news/${props.community}`))
const routeBase = computed(() => `/${props.community}`)
const heroTheme = computed(() => channelThemeClass(props.community) || 'ch-ai')

usePageCommunity(() => props.community)
useSeoMeta({
  title: () => `${copy.value.title} · AniSignal`,
  description: () => copy.value.description,
})

const route = useRoute()
const router = useRouter()
const { api } = usePublicApi()
const { aiConfigured } = useSiteConfig()
const showRaw = computed(() => !aiConfigured.value || route.query.raw === '1')
const page = computed(() => Math.max(1, Number(route.query.page) || 1))
const search = ref(String(route.query.q || ''))
const filters = computed(() => ({
  q: String(route.query.q || '').slice(0, 100),
  topic: String(route.query.topic || ''),
  kind: ['report', 'rumor'].includes(String(route.query.kind)) ? String(route.query.kind) : 'all',
  hours: [24, 168, 720].includes(Number(route.query.hours)) ? Number(route.query.hours) : 168,
  sort: route.query.mode === 'hot' ? 'hot' : 'time',
  selected: route.query.mode === 'selected',
  include_raw: showRaw.value || undefined,
}))
const request = computed(() => ({ ...filters.value, limit: 20, offset: (page.value - 1) * 20, include_stats: true }))

// 互不依赖的首屏数据并行请求；逐个 await 会让服务端渲染串行等待。
const newsRequest = useLazyAsyncData(
  () => `${props.community}-news-${JSON.stringify(request.value)}`,
  (_app, { signal }) => api<NewsList>(`${apiBase.value}/events`, { query: request.value, signal }),
)
const editionRequest = useLazyAsyncData(
  () => `${props.community}-news-edition`,
  (_app, { signal }) => api<{ day: string | null; items: NewsItem[] }>(`${apiBase.value}/edition`, { signal }),
)
await Promise.all([newsRequest, editionRequest])
const { data: rawData, status, error, refresh } = newsRequest
const data = useKeepPrevious(rawData)
const { data: edition } = editionRequest
const newsRevealKey = ref(`${props.community}-${JSON.stringify(request.value)}`)
watch(rawData, (val) => {
  if (val != null) newsRevealKey.value = `${props.community}-${JSON.stringify(request.value)}`
})
const { data: fallbackStats, execute: loadStats } = useLazyAsyncData(
  () => `${props.community}-news-stats`,
  async (_app, { signal }) => {
    const raw = showRaw.value
    const stats = await api<NewsStats>(`${apiBase.value}/stats`, { query: { include_raw: raw }, signal })
    return { raw, stats }
  },
  { server: false, immediate: false },
)
const pulse = computed(() => {
  const fallback = fallbackStats.value
  return data.value?.stats ?? (fallback?.raw === showRaw.value ? fallback.stats : undefined)
})

function numericId(id: number | string | undefined) {
  if (typeof id === 'number') return id
  return id && /^\d+$/.test(id) ? Number(id) : null
}
const needsCoverFallback = computed(() => (data.value?.items ?? []).some(i => i.image === undefined && numericId(i.id) !== null))
const coversRequest = useLazyAsyncData(
  () => `${props.community}-news-covers-${needsCoverFallback.value ? 'legacy' : 'none'}`,
  async (_app, { signal }) => {
    if (!needsCoverFallback.value) return { items: [] }
    const res = await api<{ items: { id: number; cover: string | null }[] }>('/api/contents', {
      query: { community: props.community, limit: 100 },
      signal,
    })
    return { items: res.items.filter(i => i.cover).map(({ id, cover }) => ({ id, cover })) }
  },
)
const legacyLeadId = computed(() => {
  const first = data.value?.items[0]
  return page.value === 1 && first && first.image === undefined ? numericId(first.id) : null
})
const leadShotRequest = useLazyAsyncData(
  () => `${props.community}-lead-media-${legacyLeadId.value ?? 0}`,
  async (_app, { signal }) => {
    const id = legacyLeadId.value
    if (!id) return { id: 0, url: '' }
    try {
      const detail = await api<{ media?: string[] }>(`/api/contents/${id}`, { signal })
      return { id, url: detail.media?.[0] || '' }
    } catch {
      return { id, url: '' }
    }
  },
)
await Promise.all([coversRequest, leadShotRequest])
const { data: coverList } = coversRequest
const { data: leadShot } = leadShotRequest
const totalPages = computed(() => Math.max(1, Math.ceil((data.value?.total || 0) / 20)))
const hasFilters = computed(() => !!(filters.value.q || filters.value.topic || filters.value.kind !== 'all' || filters.value.selected || filters.value.sort === 'hot'))
const pendingNew = ref(false)
const refreshBusy = ref(false)
const kinds = [{ key: 'all', label: '全部快讯' }, { key: 'report', label: '报道' }, { key: 'rumor', label: '传闻线索' }]
const modes = [{ key: 'time', label: '最新' }, { key: 'hot', label: '热点' }, { key: 'selected', label: '精选' }]
const sourceLabels: Record<string, string> = { delayed: '更新延迟', pending: '等待首轮' }

const feedSection = ref<HTMLElement | null>(null)
const openWithCover = useCoverMorph()
const slideDir = ref(0)
const modeModel = computed<string>({
  get: () => String(route.query.mode || 'time'),
  set: (key) => {
    const order = modes.map(m => m.key)
    slideDir.value = Math.sign(order.indexOf(key) - order.indexOf(modeModel.value))
    filterBy('mode', key === 'time' ? undefined : key)
  },
})
const kindModel = computed<string>({
  get: () => filters.value.kind,
  set: (key) => {
    slideDir.value = 0
    filterBy('kind', key === 'all' ? undefined : key)
  },
})
const topicOptions = computed(() => [
  { key: '', label: '全部话题' },
  ...(data.value?.topics?.length ? data.value.topics : copy.value.defaultTopics).map(t => ({ key: t, label: t })),
])
const topicModel = computed<string>({
  get: () => filters.value.topic,
  set: (key) => {
    slideDir.value = 0
    filterBy('topic', key)
  },
})

const now = useState(`${props.community}-news-now`, () => Date.now())
const feedNow = useState('feed-now', () => Date.now())
const dateLine = computed(() => {
  const p = beijingParts(now.value)
  return `${p.year}.${String(p.month).padStart(2, '0')}.${String(p.day).padStart(2, '0')} ${p.weekday} · ${p.hm} 更新`
})
function itemTime(publishedAt: string | null) {
  return publishedAt ? compactTime(fmtTime(publishedAt), feedNow.value) : '时间未知'
}
function isContentRoute(item: NewsItem) {
  return !item.path || item.path.startsWith('/contents/')
}
async function goPage(value: number) {
  slideDir.value = 0
  await router.replace({ query: { ...route.query, page: value > 1 ? String(value) : undefined } })
  feedSection.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}
const covers = computed(() => {
  const map = new Map<number, string>()
  for (const item of coverList.value?.items ?? []) {
    if (item.cover) map.set(Number(item.id), item.cover)
  }
  return map
})
const lead = computed(() => (page.value === 1 ? data.value?.items[0] : undefined))
const feedItems = computed(() => {
  const items = data.value?.items ?? []
  return lead.value ? items.slice(1) : items
})
const sourceCells = computed(() => [...(data.value?.sources ?? [])].sort((a, b) => Number(a.status !== 'active') - Number(b.status !== 'active')))
const sourcesOk = computed(() => sourceCells.value.filter(s => s.status === 'active').length)
const delayedSources = computed(() => sourceCells.value.filter(s => s.status !== 'active'))
const leadCover = computed(() => {
  if (!lead.value) return ''
  if (leadShot.value?.id && leadShot.value.id === numericId(lead.value.id) && leadShot.value.url) return leadShot.value.url
  return lead.value.image || covers.value.get(numericId(lead.value.id) ?? -1) || ''
})
const failedCovers = ref<(number | string)[]>([])
const feedTitle = computed(() => (filters.value.selected ? '精选' : filters.value.sort === 'hot' ? '热点' : '最新'))

function newsLink(item: NewsItem) {
  return item.path || `/contents/${item.id}?community=${props.community}`
}
function platformMark(platform: string) {
  return platformMeta[platform as Platform] ?? { label: platform, short: platform.slice(0, 1).toUpperCase(), badge: 'bg-slate-500' }
}
function rowCover(id: number | string) {
  if (failedCovers.value.includes(id)) return ''
  return data.value?.items.find(i => i.id === id)?.image || covers.value.get(numericId(id) ?? -1) || ''
}
function markCoverFailed(id: number | string) {
  if (!failedCovers.value.includes(id)) failedCovers.value = [...failedCovers.value, id]
}
function showOriginal(item: NewsItem) {
  return (item.references?.length || 0) > 0
}
function sourceByline(platform: string, sourceName: string) {
  const label = platformMark(platform).label
  const name = (sourceName || '').trim()
  if (!name) return label
  if (name.toLowerCase().startsWith(label.toLowerCase())) return name
  return `${label} · ${name}`
}
function filterBy(key: string, value: string | number | undefined) {
  return router.replace({ query: { ...route.query, [key]: value || undefined, page: undefined } })
}
function clearFilters() {
  search.value = ''
  return router.replace({ query: { hours: route.query.hours } })
}
async function reload() {
  refreshBusy.value = true
  try {
    await refresh()
    if (!error.value) pendingNew.value = false
  } finally { refreshBusy.value = false }
}
let probeController: AbortController | undefined
async function checkUpdates() {
  if (document.visibilityState !== 'visible' || pendingNew.value || page.value !== 1 || refreshBusy.value || status.value !== 'success' || probeController) return
  const controller = new AbortController()
  probeController = controller
  try {
    const head = await api<NewsList>(`${apiBase.value}/events`, { query: { ...filters.value, limit: 1 }, signal: controller.signal })
    const stamp = (item?: NewsItem) => item ? `${item.id}:${item.report_count}:${item.latest_at}:${item.updated_at}` : ''
    if (!controller.signal.aborted && head.items[0] && stamp(head.items[0]) !== stamp(data.value?.items[0])) pendingNew.value = true
  } catch { /* 保留正在阅读的列表，用户手动刷新时显示错误。 */ }
  finally { if (probeController === controller) probeController = undefined }
}
let timer: ReturnType<typeof setInterval> | undefined
watch(() => route.query.q, value => { search.value = String(value || '') })
watch(request, () => { probeController?.abort(); pendingNew.value = false })
onMounted(() => {
  watch([data, status], ([list, state]) => {
    if (state === 'success' && list && !list.stats) void loadStats()
  }, { immediate: true })
  now.value = Date.now()
  timer = setInterval(() => {
    now.value = Date.now()
    void checkUpdates()
  }, 60_000)
  document.addEventListener('visibilitychange', checkUpdates)
})
onBeforeUnmount(() => {
  probeController?.abort()
  if (timer) clearInterval(timer)
  document.removeEventListener('visibilitychange', checkUpdates)
})
</script>

<template>
  <div class="min-w-0 max-w-full overflow-x-clip">
    <SignalHero
      class="mb-3 md:mb-5"
      :theme-class="heroTheme"
      :cover="leadCover"
      :aria-label="lead?.headline || copy.title"
    >
      <div class="flex min-w-0 flex-col gap-2.5 sm:min-h-[260px] sm:justify-center sm:gap-3">
        <p class="mono text-[11px] tracking-wide text-white/55 sm:text-xs">{{ dateLine }}</p>
        <p class="num text-[11px] font-medium uppercase tracking-[0.28em] text-accent-ink sm:text-xs">{{ copy.en }}</p>
        <h1 v-if="lead" class="min-w-0 max-w-full text-pretty text-[21px] font-extrabold leading-[1.22] text-white sm:text-[34px] sm:leading-[1.18]" :class="hangClass(lead.headline)">
          <NuxtLink :to="newsLink(lead)" class="line-clamp-2 block max-w-full hover:text-white/85 sm:line-clamp-3">{{ lead.headline }}</NuxtLink>
        </h1>
        <h1 v-else-if="status !== 'pending'" class="text-[32px] font-extrabold leading-none tracking-wide text-white sm:text-[56px]">{{ copy.title }}</h1>
        <p v-if="lead?.summary" class="line-clamp-2 min-w-0 max-w-full text-sm leading-relaxed text-white/75 sm:line-clamp-3 sm:text-[15px]">{{ lead.summary }}</p>
        <div class="mt-1 grid grid-cols-3 gap-3">
          <p class="min-w-0"><span class="num block text-2xl font-bold text-accent-ink sm:text-3xl"><NumFlow :value="pulse?.day ?? null" /></span><span class="mt-0.5 block text-[11px] leading-tight text-white/70 sm:text-[13px]">条 · 24h</span></p>
          <p class="min-w-0"><span class="num block text-2xl font-bold text-accent-ink sm:text-3xl"><NumFlow :value="pulse?.week ?? null" /></span><span class="mt-0.5 block text-[11px] leading-tight text-white/70 sm:text-[13px]">条 · 7 天</span></p>
          <p v-if="sourceCells.length" class="min-w-0"><span class="num block text-2xl font-bold text-accent-ink sm:text-3xl"><NumFlow :value="sourcesOk" /><span class="font-medium text-white/40">/{{ sourceCells.length }}</span></span><span class="mt-0.5 block text-[11px] leading-tight text-white/70 sm:text-[13px]">来源正常</span></p>
        </div>
        <div v-if="lead" class="mt-1 flex w-full min-w-0 max-w-full flex-wrap items-center gap-2">
          <span class="inline-flex h-7 items-center rounded-full px-2.5 text-xs font-semibold" :class="lead.verification === 'unreviewed' ? 'bg-white/15 text-white' : lead.kind === 'rumor' ? 'bg-warn/20 text-warn' : 'bg-white/10 text-white'">{{ lead.verification === 'unreviewed' ? '原文直出' : lead.kind === 'rumor' ? '传闻线索' : '报道' }}</span>
          <span v-if="lead.participant_count >= 2" class="inline-flex h-7 items-center gap-1 rounded-full bg-white/10 px-2.5 text-xs text-white"><Flame :size="13" aria-hidden="true" />{{ lead.participant_count }} 个来源</span>
          <span class="max-w-[14rem] truncate text-[13px] text-white/65">{{ sourceByline(lead.platform, lead.source_name) }}</span>
          <time :datetime="lead.published_at || undefined" class="mono text-[13px] text-white/55">{{ lead.published_at ? fmtTime(lead.published_at) : '时间未知' }}</time>
          <a
            v-if="lead.url"
            :href="lead.url"
            target="_blank"
            rel="noopener noreferrer"
            class="inline-flex h-9 items-center gap-1.5 rounded-full border border-white/20 bg-white/5 px-3.5 text-[13px] text-white/90 transition-colors hover:border-accent hover:text-accent-ink"
          >
            原文 <ArrowUpRight :size="13" aria-hidden="true" />
          </a>
        </div>
      </div>
    </SignalHero>

    <div v-if="!aiConfigured" class="panel mb-4 flex flex-wrap items-center justify-between gap-3 border-accent/30 bg-accent-soft/40 px-4 py-3 text-sm text-ink-2">
      <p>当前尚未配置 AI 模型，已自动切换为<strong class="font-semibold text-ink">原文直出模式</strong>，直接显示已采集的一手信源内容。</p>
      <NuxtLink to="/admin/ai" class="link shrink-0 text-xs font-semibold">前往后台完成 AI 配置 →</NuxtLink>
    </div>

    <nav class="wall-surface mb-3 flex flex-wrap items-center gap-4 text-sm text-ink-2" :aria-label="`${copy.title}栏目`">
      <NuxtLink :to="`${routeBase}/reports`" class="hover:text-ink">{{ copy.reportsLabel }}</NuxtLink>
      <a :href="`${apiBase}/rss.xml`" class="hover:text-ink">精选 RSS</a>
      <button
        v-if="aiConfigured"
        type="button"
        class="ml-auto rounded-full px-3 py-1 text-xs transition-colors"
        :class="showRaw ? 'bg-accent-soft font-semibold text-accent-ink' : 'bg-chip text-muted hover:text-ink'"
        @click="filterBy('raw', route.query.raw === '1' ? undefined : '1')"
      >
        {{ showRaw ? '已包含未审原文（点击仅看精选）' : '同时显示未审原文' }}
      </button>
    </nav>
    <div class="grid items-start gap-5 lg:grid-cols-[minmax(0,1fr)_340px] lg:gap-6 2xl:grid-cols-[minmax(0,1fr)_372px]">
      <section ref="feedSection" class="panel min-w-0 scroll-mt-16 md:scroll-mt-20" :class="{ 'sd-loading-strip': status === 'pending' && Boolean(data) }" aria-labelledby="news-feed-title" :aria-busy="status === 'pending'">
        <header v-stuck class="sd-feed-head sticky top-14 z-20 flex items-center justify-between gap-3 rounded-t-[15px] border-b border-line px-4 py-2.5 sm:px-5 sm:py-3 md:top-16">
          <h2 id="news-feed-title" class="text-[17px] font-bold text-ink max-sm:sr-only">{{ feedTitle }}</h2>
          <div class="flex min-w-0 flex-1 items-center justify-between gap-2 sm:flex-initial sm:justify-end">
            <SegTabs v-model="modeModel" :options="modes" label="快讯排序" block class="max-sm:flex-1" />
            <button
              type="button"
              :disabled="refreshBusy || status === 'pending'"
              class="sd-press inline-flex h-10 shrink-0 items-center justify-center gap-1.5 rounded-full text-[13px] text-muted hover:bg-chip hover:text-ink disabled:opacity-40 max-sm:w-10 sm:px-3 md:h-9"
              aria-label="刷新快讯"
              @click="reload"
            >
              <RefreshCw :size="15" :class="{ 'animate-spin motion-reduce:animate-none': refreshBusy }" aria-hidden="true" />
              <span class="max-sm:hidden">{{ refreshBusy ? '刷新中…' : '刷新' }}</span>
            </button>
          </div>
        </header>

        <div class="flex flex-col gap-2 border-b border-line-soft px-4 py-3 sm:flex-row sm:items-center sm:px-5">
          <form class="flex min-w-0 flex-1 items-center gap-2" role="search" @submit.prevent="filterBy('q', search.trim())">
            <div class="relative min-w-0 flex-1">
              <Search :size="15" class="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-faint" aria-hidden="true" />
              <input v-model="search" maxlength="100" type="search" :aria-label="copy.searchLabel" :placeholder="copy.searchPlaceholder" class="input h-11 w-full !rounded-xl pl-9 text-[15px] md:h-9 md:text-[13px]">
            </div>
            <button type="submit" class="btn-primary sd-press h-11 shrink-0 !rounded-xl px-4 !text-[13px] md:h-9">搜索</button>
          </form>
          <select :value="filters.hours" aria-label="快讯时间范围" class="select h-10 w-full !rounded-xl py-1.5 text-[13px] sm:w-auto md:h-9" @change="filterBy('hours', ($event.target as HTMLSelectElement).value)">
            <option :value="24">最近 24 小时</option>
            <option :value="168">最近 7 天</option>
            <option :value="720">最近 30 天</option>
          </select>
        </div>

        <div class="flex flex-col gap-1.5 border-b border-line-soft px-4 py-2.5 sm:px-5">
          <FilterChips v-if="data?.engine !== 'aihot'" v-model="kindModel" :options="kinds" label="报道类型" />
          <FilterChips v-model="topicModel" :options="topicOptions" label="话题筛选" />
        </div>

        <button
          v-if="pendingNew"
          type="button"
          class="flex w-full items-center justify-center gap-2 border-b border-line bg-brand-soft py-2.5 text-xs font-semibold text-brand-ink"
          @click="reload"
        >
          <span class="size-1.5 animate-pulse rounded-full bg-brand motion-reduce:animate-none" aria-hidden="true" />
          有新内容
        </button>
        <div v-if="error" role="alert" class="border-b border-line px-4 py-3 text-sm text-amber-700 dark:text-amber-300 sm:px-5">
          快讯暂时加载失败。<button type="button" class="ml-1 underline" @click="reload">重新加载</button>
        </div>
        <UiSkeleton v-if="status === 'pending' && !data" variant="feed" :rows="6" label="正在加载快讯…" />
        <div
          v-else
          class="transition-opacity duration-200"
          :class="{ 'opacity-65': status === 'pending' }"
        >
          <div :key="newsRevealKey" class="sd-slide" :style="{ '--dir': slideDir }">
            <article v-for="item in feedItems" :key="item.story_id ? `event:${item.story_id}` : `content:${item.id}`" class="sd-feed-row border-b border-line-soft last:border-0">
              <div class="group flex gap-3.5 px-4 py-4 transition-colors hover:bg-line-soft/70 sm:gap-6 sm:px-5 sm:py-[18px]">
                <div class="min-w-0 flex-1">
                  <!-- 来源行：类型、来源、紧凑时间 -->
                  <p class="flex min-w-0 items-center gap-1.5 text-[13px] leading-5 text-muted">
                    <span class="grid size-4 shrink-0 place-items-center rounded-full text-[8px] font-bold text-white" :class="platformMark(item.platform).badge" aria-hidden="true">{{ platformMark(item.platform).short }}</span>
                    <span class="truncate font-medium text-ink-2">{{ sourceByline(item.platform, item.source_name) }}</span>
                    <time :datetime="item.published_at || undefined" class="shrink-0 whitespace-nowrap tabular-nums text-faint before:mr-1.5 before:content-['·']" :title="item.published_at ? fmtTime(item.published_at) : undefined">{{ itemTime(item.published_at) }}</time>
                  </p>
                  <NuxtLink
                    :to="newsLink(item)"
                    class="mt-1 line-clamp-2 block text-pretty text-[17px] font-semibold leading-[1.4] text-ink transition-colors hover:text-brand-ink"
                    :class="hangClass(item.headline)"
                    @click.capture="isContentRoute(item) && openWithCover($event, String(item.id))"
                  >
                    {{ item.headline }}
                  </NuxtLink>
                  <p v-if="item.summary" class="mt-1 text-sm leading-relaxed text-muted" :class="rowCover(item.id) ? 'line-clamp-1 max-sm:hidden' : 'line-clamp-2'">{{ item.summary }}</p>
                  <div class="mt-2 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-[13px] text-muted">
                    <span class="inline-flex h-5 items-center rounded-lg px-1.5 text-xs font-semibold" :class="item.verification === 'unreviewed' ? 'bg-chip text-ink-2' : item.kind === 'rumor' ? 'bg-warn/10 text-warn' : 'bg-accent-soft text-accent-ink'">{{ item.verification === 'unreviewed' ? '原文直出' : item.kind === 'rumor' ? '传闻线索' : '报道' }}</span>
                    <span v-if="item.participant_count >= 2" class="inline-flex items-center gap-1 font-medium text-hot"><Flame :size="13" aria-hidden="true" />{{ item.participant_count }} 个来源</span>
                    <span v-for="topic in item.topics" :key="topic" class="rounded-lg bg-chip px-1.5 py-0.5 text-xs text-ink-2 max-sm:hidden">{{ topic }}</span>
                    <a v-if="item.url" :href="item.url" target="_blank" rel="noopener noreferrer" class="link ml-auto inline-flex min-h-8 items-center gap-1 text-xs">原文 <ArrowUpRight :size="13" aria-hidden="true" /></a>
                  </div>
                </div>
                <NuxtLink
                  v-if="rowCover(item.id)"
                  :to="newsLink(item)"
                  tabindex="-1"
                  aria-hidden="true"
                  class="aspect-[4/3] w-[108px] shrink-0 self-start overflow-hidden rounded-xl bg-chip sm:aspect-[16/10] sm:w-[160px]"
                  @click.capture="isContentRoute(item) && openWithCover($event, String(item.id))"
                >
                  <img
                    :src="imageUrl(rowCover(item.id), 320)"
                    :srcset="imageSrcset(rowCover(item.id), [160, 320])"
                    sizes="(min-width: 640px) 160px, 108px"
                    alt=""
                    referrerpolicy="no-referrer"
                    loading="lazy"
                    decoding="async"
                    data-cover
                    class="sd-tile-img size-full object-cover"
                    @error="markCoverFailed(item.id)"
                  >
                </NuxtLink>
              </div>
            <details v-if="item.report_count > 1 || item.developments.length > 1" class="px-4 pb-3 sm:px-5">
              <summary class="min-h-9 cursor-pointer content-center text-[13px] text-ink-2 hover:text-ink">
                {{ item.report_count }} 条报道<template v-if="item.developments.length > 1"> · {{ item.developments.length }} 项进展</template>
              </summary>
              <ol class="mt-2 border-l border-line pl-4">
                <li v-for="development in item.developments" :key="development.event_id || development.id" class="pb-4">
                  <div class="mb-1 flex flex-wrap items-center gap-2 text-xs text-muted">
                    <time :datetime="development.published_at || undefined" class="mono text-faint">{{ development.published_at ? fmtTime(development.published_at) : '时间未知' }}</time>
                    <span v-if="development.kind === 'rumor'" class="text-warn">传闻线索</span>
                  </div>
                  <NuxtLink :to="newsLink(development)" class="text-sm font-semibold leading-6 text-ink hover:text-brand-ink">{{ development.headline }}</NuxtLink>
                  <p class="mt-1 line-clamp-2 text-[13px] leading-relaxed text-muted">{{ development.summary }}</p>
                  <div class="mt-1.5 flex flex-wrap gap-x-3 gap-y-1">
                    <a
                      v-for="source in development.sources"
                      :key="source.id"
                      :href="source.url || `/contents/${source.id}`"
                      target="_blank"
                      rel="noopener noreferrer"
                      class="link inline-flex min-h-8 items-center gap-1 text-xs"
                    >{{ source.source_name }}<ArrowUpRight :size="12" aria-hidden="true" /></a>
                  </div>
                </li>
              </ol>
            </details>
            <details v-if="showOriginal(item)" class="px-4 pb-3 text-xs text-muted sm:px-5">
              <summary class="w-fit cursor-pointer py-1.5 hover:text-ink">参考链接</summary>
              <div class="mt-1 flex flex-wrap gap-x-3 gap-y-1">
                <a v-for="link in item.references" :key="link.url" :href="link.url" target="_blank" rel="noopener noreferrer" class="link break-all">{{ link.label }}</a>
              </div>
            </details>
          </article>
          </div>
          <div v-if="data && !feedItems.length && !lead && !error" class="px-5 py-16 text-center">
            <h2 class="text-base font-medium text-ink">{{ hasFilters ? '没有匹配的快讯' : '这段时间还没有快讯' }}</h2>
            <button v-if="hasFilters" type="button" class="link mt-3 min-h-10 text-sm" @click="clearFilters">清除筛选</button>
            <button v-else-if="filters.hours !== 720" type="button" class="link mt-3 min-h-10 text-sm" @click="filterBy('hours', 720)">查看最近 30 天</button>
          </div>
        </div>
        <PagerBar v-if="data?.total" :page="page" :pages="totalPages" :total="data.total" @go="goPage" />
      </section>

      <aside class="flex min-w-0 flex-col gap-5 lg:sticky lg:top-[88px]" aria-label="快讯侧栏">
        <section v-if="edition?.items.length" class="panel p-4 sm:p-5">
          <header class="flex items-baseline justify-between gap-2">
            <h2 class="text-[17px] font-bold text-ink">每日速报</h2>
            <time class="mono text-xs text-faint">{{ edition.day?.replaceAll('-', '/') }}</time>
          </header>
          <ol class="mt-3 space-y-2.5">
            <li v-for="(item, index) in edition.items" :key="item.id" class="flex gap-2.5 text-[15px] leading-snug">
              <span class="num w-4 shrink-0 text-sm font-semibold" :class="index < 3 ? 'text-ink' : 'text-faint'">{{ index + 1 }}</span>
              <NuxtLink :to="newsLink(item)" class="font-medium text-ink transition-colors hover:text-brand-ink" :class="hangClass(item.headline)">{{ item.headline }}</NuxtLink>
            </li>
          </ol>
        </section>
        <section v-rise class="panel p-4 sm:p-5">
          <header class="flex items-baseline justify-between">
            <h2 class="text-[17px] font-bold text-ink">来源健康</h2>
            <span v-if="sourceCells.length" class="num text-[15px] font-bold text-ink">{{ sourcesOk }}<span class="font-medium text-faint">/{{ sourceCells.length }}</span></span>
          </header>
          <div
            v-if="sourceCells.length"
            class="mt-3.5 grid grid-cols-[repeat(15,minmax(0,1fr))] gap-[5px]"
            role="img"
            :aria-label="`${sourceCells.length} 个来源中 ${sourcesOk} 个正常`"
          >
            <span
              v-for="source in sourceCells"
              :key="`${source.platform}-${source.name}`"
              class="aspect-square rounded-[3px]"
              :class="source.status === 'active' ? 'bg-ok/75' : 'bg-warn'"
              :title="source.status === 'active' ? source.name : `${source.name} · ${sourceLabels[source.status] || '等待更新'}`"
            />
          </div>
          <ul v-if="delayedSources.length" class="mt-3 space-y-1.5">
            <li v-for="source in delayedSources" :key="`late-${source.platform}-${source.name}`" class="flex items-center justify-between gap-2 text-[13px]">
              <span class="min-w-0 truncate text-ink-2">{{ source.name }}</span>
              <span class="shrink-0 text-warn">{{ sourceLabels[source.status] || '等待更新' }}</span>
            </li>
          </ul>
          <p v-else-if="data && !sourceCells.length" class="mt-3 text-[13px] text-muted">还没有启用的资讯来源。</p>
          <div class="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1">
            <NuxtLink :to="`${routeBase}/sources`" class="link text-[13px]">全部来源</NuxtLink>
            <a :href="`${apiBase}/rss.xml`" class="link inline-flex items-center gap-1 text-[13px]">订阅 RSS <ArrowUpRight :size="13" aria-hidden="true" /></a>
          </div>
        </section>
      </aside>
    </div>
  </div>
</template>
