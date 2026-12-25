<script setup lang="ts">
import { LayoutGroup, motion } from 'motion-v'
import { RefreshCw } from 'lucide-vue-next'
import { communityHomeTo, communityMeta } from '~/composables/useGameSection'
import type { ApiEventBrief, ApiEventList, PublicContentList, PublicContentItem, CalendarDto, CodesDto, HomeChanges, PublicSource } from '~/composables/usePublicApi'
import { toRawItem, utcTimestamp } from '~/utils/public-utils'
import { ongoingActivities, upNextItems } from '~/utils/schedule'
import { SPRING_PILL } from '~/utils/motion'

useSeoMeta({ title: '首页 · AniSignal' })
definePageMeta({
  middleware: [(to) => {
    const key = String(to.query.community || '')
    if (key === 'ai' || key === 'galgame') return navigateTo(`/${key}`)
  }],
})

const route = useRoute()
const requestedCommunity = communityMeta(String(route.query.community || ''))
if (requestedCommunity?.domain === 'feed' || requestedCommunity?.domain === 'news') {
  await navigateTo(communityHomeTo(requestedCommunity.key))
}
const router = useRouter()
const page = computed(() => Math.max(1, Number(route.query.page) || 1))
const referenceTime = useState('home-reference-time', () => Date.now())
// "全部"标签下官方内容在混合流中占约 1/3（官方:社区 = 15:30 每页），官方比重由此保证
const OFFICIAL_PER_PAGE = 15
const COMMUNITY_PER_PAGE = 30
const TAB_PER_PAGE = 30
const OFFICIAL_BOOST_HOURS = 36
const HOT_BOOST_HOURS = 12

const FEED_TABS = [
  { key: 'all', label: '全部' },
  { key: 'official', label: '官方' },
  { key: 'community', label: '社区' },
  { key: 'hot', label: '热门' },
] as const
type FeedTab = typeof FEED_TABS[number]['key']
const feedTab = computed<FeedTab>(() =>
  FEED_TABS.some(t => t.key === route.query.feed) ? route.query.feed as FeedTab : 'all',
)

const { community } = useGameSection()
const { api } = usePublicApi()

// 首页频道语义：/ 无 community 参数 = 跨分区聚合（community=all）；带参数 = 该分区首页
const aggregate = computed(() => !route.query.community || route.query.community === 'all')
const homeCommunity = computed(() => (aggregate.value ? 'all' : community.value))
const sectionQuery = computed(() => ({ community: homeCommunity.value }))

// 最新·最热混合流：官方内容视作更新 36h、高播放内容视作更新 12h，
// 页内按"有效时间"排序——同一屏里最新、最热、官方三者兼顾。
function effectiveTs(item: PublicContentItem): number {
  let ts = utcTimestamp(item.published_at || item.collected_at)
  if (item.identity === 'official') ts += OFFICIAL_BOOST_HOURS * 3_600_000
  if ((item.metrics?.view ?? 0) >= 10_000) ts += HOT_BOOST_HOURS * 3_600_000
  return ts
}

interface FeedResult {
  items: PublicContentItem[]
  total: number
  pages: number
  /** 官方 / 社区两侧列表头（仅"全部"标签），用于新内容探测 */
  heads: [string | null, string | null]
}
const headId = (list: PublicContentList) => (list.items[0]?.id != null ? String(list.items[0].id) : null)

// 客户端先切换频道并显示加载状态；服务端首屏仍等待数据。
const feedRequest = useLazyAsyncData(
  () => `home-feed-${homeCommunity.value}-${feedTab.value}-${page.value}`,
  async (_app, { signal }): Promise<FeedResult> => {
    const base = { community: homeCommunity.value, published_within_hours: 168 }
    if (feedTab.value === 'all') {
      const [official, rest] = await Promise.all([
        api<PublicContentList>('/api/contents', { signal, query: { ...base, identity: 'official', limit: OFFICIAL_PER_PAGE, offset: (page.value - 1) * OFFICIAL_PER_PAGE } }),
        api<PublicContentList>('/api/contents', { signal, query: { ...base, exclude_identity: 'official', limit: COMMUNITY_PER_PAGE, offset: (page.value - 1) * COMMUNITY_PER_PAGE } }),
      ])
      return {
        items: [...official.items, ...rest.items].sort((a, b) => effectiveTs(b) - effectiveTs(a)),
        total: official.total + rest.total,
        pages: Math.max(Math.ceil(official.total / OFFICIAL_PER_PAGE), Math.ceil(rest.total / COMMUNITY_PER_PAGE), 1),
        heads: [headId(official), headId(rest)],
      }
    }
    const filter = feedTab.value === 'official'
      ? { identity: 'official' }
      : feedTab.value === 'community' ? { exclude_identity: 'official' } : { sort: 'hot' }
    const res = await api<PublicContentList>('/api/contents', {
      signal,
      query: { ...base, ...filter, limit: TAB_PER_PAGE, offset: (page.value - 1) * TAB_PER_PAGE },
    })
    return { items: res.items, total: res.total, pages: Math.max(1, Math.ceil(res.total / TAB_PER_PAGE)), heads: [null, null] }
  },
  { watch: [homeCommunity, page, feedTab] },
)
// 侧栏卡片只用到标题、时间与来源平台；完整事件（证据链、事实、冲突）留给详情页，
// 避免整份数据进入 SSR payload。
const eventsRequest = useLazyAsyncData(
  () => `home-events-${homeCommunity.value}`,
  async (_app, { signal }): Promise<{ items: ApiEventBrief[] }> => {
    const res = await api<ApiEventList>('/api/events', { signal, query: { community: homeCommunity.value, limit: 6 } })
    return {
      items: res.items.map(e => ({
        id: e.id,
        title: e.title,
        community: e.community,
        latest_evidence_at: e.latest_evidence_at,
        first_seen_at: e.first_seen_at,
        sources: e.sources.map(s => ({ platform: s.platform })),
      })),
    }
  },
  { watch: [homeCommunity] },
)
const highlightsRequest = useLazyAsyncData(
  () => `home-highlights-${homeCommunity.value}`,
  (_app, { signal }) => api<PublicContentList>('/api/highlights', { query: { community: homeCommunity.value, limit: 5 }, signal }),
  { watch: [homeCommunity] },
)
const trendingRequest = useLazyAsyncData(
  () => `home-trending-${homeCommunity.value}`,
  (_app, { signal }) => api<PublicContentList>('/api/trending', { query: { community: homeCommunity.value, hours: 24, limit: 5 }, signal }),
  { watch: [homeCommunity] },
)
const calendarRequest = useLazyAsyncData(
  () => `home-calendar-${homeCommunity.value}`,
  (_app, { signal }) => api<CalendarDto>('/api/calendar', { query: { community: homeCommunity.value }, signal }),
  { watch: [homeCommunity] },
)
const changesRequest = useLazyAsyncData(
  () => `home-changes-${homeCommunity.value}`,
  (_app, { signal }) => api<HomeChanges>('/api/home-changes', { query: { community: homeCommunity.value }, signal }),
  { watch: [homeCommunity] },
)
const codesRequest = useLazyAsyncData(
  () => `home-codes-${homeCommunity.value}`,
  (_app, { signal }) => api<CodesDto>('/api/codes', { query: { community: homeCommunity.value }, signal }),
  { watch: [homeCommunity] },
)
// 页头数字：近 24 小时新内容数只取 total
const pulseRequest = useLazyAsyncData(
  () => `home-pulse-${homeCommunity.value}`,
  (_app, { signal }) => api<PublicContentList>('/api/contents', { query: { community: homeCommunity.value, published_within_hours: 24, limit: 1, count_only: true }, signal }),
  { watch: [homeCommunity] },
)
const sourcesRequest = useLazyAsyncData(
  () => `home-sources-${homeCommunity.value}`,
  async (_app, { signal }) => {
    const res = await api<{ items: PublicSource[] }>('/api/sources', { query: { community: homeCommunity.value }, signal })
    // 首页只统计启用中的来源健康度
    return {
      items: res.items
        .filter(s => s.enabled && s.target_type !== 'keyword_search')
        .map(({ name, community, platform, target_type, enabled, consecutive_failures }) => ({ name, community, platform, target_type, enabled, consecutive_failures })),
    }
  },
  { watch: [homeCommunity] },
)

const requests = [feedRequest, eventsRequest, highlightsRequest, trendingRequest, calendarRequest, changesRequest, codesRequest, pulseRequest, sourcesRequest]
// 频道入口与其他首屏数据并行预取，客户端挂载时直接复用缓存，避免头图二次展开。
const { fetchOnce: fetchOfficialLinks } = useOfficialLinks(homeCommunity)
const officialLinksRequest = import.meta.server && !aggregate.value ? fetchOfficialLinks() : Promise.resolve()
// 服务端首屏等全部数据；客户端切换频道时先渲染结构、各区块随数据到达再填充
await Promise.all([...requests, officialLinksRequest])
const { data: rawFeedData, status: feedStatus } = feedRequest
const { data: rawEventsData } = eventsRequest
const { data: rawHighlightsData, status: highlightsStatus } = highlightsRequest
const { data: rawTrendingData } = trendingRequest
const { data: rawCalendarData } = calendarRequest
const { data: rawChangesData } = changesRequest
const { data: rawCodesData } = codesRequest
const { data: rawPulseData } = pulseRequest
const { data: rawSourcesData } = sourcesRequest

const feedData = useKeepPrevious(rawFeedData)
const eventsData = useKeepPrevious(rawEventsData)
const highlightsData = useKeepPrevious(rawHighlightsData)
const trendingData = useKeepPrevious(rawTrendingData)
const calendarData = useKeepPrevious(rawCalendarData)
const changesData = useKeepPrevious(rawChangesData)
const codesData = useKeepPrevious(rawCodesData)
const pulseData = useKeepPrevious(rawPulseData)
const sourcesData = useKeepPrevious(rawSourcesData)

// 仅在新列表真正到位后更新 revealKey，确保快加载与缓存切签同样有顺滑入场且不塌陷高度
const feedRevealKey = ref(`${homeCommunity.value}-${feedTab.value}-${page.value}`)
watch(rawFeedData, (val) => {
  if (val != null) feedRevealKey.value = `${homeCommunity.value}-${feedTab.value}-${page.value}`
})

const featuredHighlights = computed(() => (highlightsData.value?.items ?? []).map(toRawItem))
const trendingList = computed(() => (trendingData.value?.items ?? []).map(toRawItem))
const trendingDelta = computed(() =>
  new Map((trendingData.value?.items ?? []).map(item => [String(item.id), item.delta_view ?? 0])),
)
const feedItems = computed(() => (feedData.value?.items ?? []).map(toRawItem))
const totalPages = computed(() => feedData.value?.pages ?? 1)
const feedTotal = computed(() => feedData.value?.total ?? 0)

// 页头 / 频道头图数字
const newCount = computed(() => pulseData.value?.total ?? null)
const ongoingCount = computed(() => ongoingActivities(calendarData.value?.ongoing ?? [], referenceTime.value).length)
const upcomingCount = computed(() => upNextItems(calendarData.value, codesData.value?.items, referenceTime.value, 99).length)
const enabledSources = computed(() => (sourcesData.value?.items ?? []).filter(s => s.enabled))
const sourcesOk = computed(() => enabledSources.value.filter(s => s.consecutive_failures === 0).length)
// 频道头图用精选里的另一张图，避免与下方精选大图首帧重复
const heroCover = computed(() => {
  const items = featuredHighlights.value
  const rest = items.slice(1)
  return (rest.find(i => i.identity === 'official' && i.cover) ?? rest.find(i => i.cover) ?? items.find(i => i.cover))?.cover
})
const latestEvent = computed(() => {
  const event = eventsData.value?.items[0]
  return event ? { title: event.title, to: `/events/${event.id}` } : null
})

// 精选大图在桌面端按 16:9 定高，右栏不再把它撑高：
// 即将到来条目多时右栏只放它（最多 6 条，与大图等高），履约追踪移到下方侧栏顶部；
// 条目少时两张卡仍并排放在右栏，总高与大图相当。手机端顺序不变。
const UP_NEXT_INLINE_MAX = 3
const statusInline = computed(() => upcomingCount.value <= UP_NEXT_INLINE_MAX)
const upNextLimit = computed(() => (statusInline.value ? UP_NEXT_INLINE_MAX : 6))

const refreshing = ref(false)
const homeError = computed(() => requests.some(request => request.error.value))

const feedSection = ref<HTMLElement | null>(null)
async function goPage(p: number) {
  await router.replace({ query: { ...route.query, page: p > 1 ? String(p) : undefined } })
  // 翻页按钮在列表底部：换页后回到内容流顶部，而不是停在新一页的末尾
  feedSection.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}
function selectTab(key: FeedTab) {
  router.replace({ query: { ...route.query, feed: key === 'all' ? undefined : key, page: undefined } })
}

async function refreshHome() {
  if (refreshing.value) return
  refreshing.value = true
  referenceTime.value = Date.now()
  try {
    await Promise.all([
      ...requests.map(request => request.refresh()),
      refreshNuxtData(`status-product-${homeCommunity.value}`),
    ])
  }
  finally {
    refreshing.value = false
  }
}

// 温和的新内容探测：绝不自动改写正在看的列表，只在后台对比"全部"流两侧列表头，
// 有差异时亮出「有新内容」提示，由用户决定何时更新。
const pendingNewContent = ref(false)
let updateTimer: ReturnType<typeof setInterval> | undefined
let probeController: AbortController | undefined

async function probeHead(identity: 'official' | 'community', scope: string, signal: AbortSignal): Promise<string | null> {
  const res = await api<PublicContentList>('/api/contents', {
    signal,
    query: {
      community: scope,
      limit: 1,
      published_within_hours: 168,
      ...(identity === 'official' ? { identity } : { exclude_identity: 'official' }),
    },
  })
  return headId(res)
}

async function checkForUpdates() {
  if (document.visibilityState !== 'visible') return
  referenceTime.value = Date.now()
  if (feedTab.value !== 'all' || page.value !== 1 || pendingNewContent.value) return
  if (feedStatus.value === 'pending' || refreshing.value || homeError.value || probeController) return
  const scope = homeCommunity.value
  const controller = new AbortController()
  probeController = controller
  try {
    const [officialHead, communityHead] = await Promise.all([
      probeHead('official', scope, controller.signal),
      probeHead('community', scope, controller.signal),
    ])
    if (controller.signal.aborted || scope !== homeCommunity.value || page.value !== 1 || feedTab.value !== 'all') return
    const [currentOfficial, currentCommunity] = feedData.value?.heads ?? [null, null]
    const changed
      = (officialHead && officialHead !== currentOfficial)
        || (communityHead && communityHead !== currentCommunity)
    if (changed) pendingNewContent.value = true
  } catch { /* 探测失败静默跳过 */ }
  finally { if (probeController === controller) probeController = undefined }
}

function onVisibilityChange() {
  if (document.visibilityState === 'visible') {
    referenceTime.value = Date.now()
    void checkForUpdates()
  }
}

async function applyUpdates() {
  pendingNewContent.value = false
  await refreshHome()
}

watch([page, homeCommunity, feedTab], () => {
  probeController?.abort()
  pendingNewContent.value = false
})

onMounted(() => {
  updateTimer = setInterval(checkForUpdates, 60_000)
  document.addEventListener('visibilitychange', onVisibilityChange)
})
onBeforeUnmount(() => {
  probeController?.abort()
  if (updateTimer) clearInterval(updateTimer)
  document.removeEventListener('visibilitychange', onVisibilityChange)
})
</script>

<template>
  <div>
    <Transition name="sd-view-fade" mode="out-in">
      <ChannelHero
        v-if="!aggregate"
        :key="`hero-${homeCommunity}`"
        :community-key="homeCommunity"
        :cover="heroCover"
        :new-count="newCount"
        :ongoing="ongoingCount"
        :upcoming="upcomingCount"
        :latest="latestEvent"
      />
      <HomeBriefing
        v-else
        key="hero-all"
        :now="referenceTime"
        :new-count="newCount"
        :ongoing="ongoingCount"
        :sources-ok="sourcesOk"
        :sources-total="enabledSources.length"
      />
    </Transition>

    <VersionOverview v-if="!aggregate" :key="homeCommunity" :game="homeCommunity" :now="referenceTime" />
    <SectionNav>
      <button
        v-if="pendingNewContent"
        type="button"
        class="inline-flex h-9 items-center gap-1.5 whitespace-nowrap rounded-full bg-brand-soft px-3 text-xs font-semibold text-brand-ink transition-colors hover:bg-brand/20"
        @click="applyUpdates"
      >
        <span class="size-1.5 animate-pulse rounded-full bg-brand" aria-hidden="true" />
        有新内容
      </button>
      <button
        type="button"
        :disabled="refreshing"
        class="inline-flex h-9 items-center gap-1.5 whitespace-nowrap rounded-full px-3 text-[13px] text-muted transition-colors hover:bg-chip hover:text-ink disabled:cursor-wait"
        @click="pendingNewContent ? applyUpdates() : refreshHome()"
      >
        <RefreshCw :size="14" :class="{ 'animate-spin': refreshing }" aria-hidden="true" />
        {{ refreshing ? '刷新中…' : '刷新' }}
      </button>
    </SectionNav>

    <section v-if="homeError" role="alert" class="panel mb-5 px-4 py-3 text-sm text-amber-700 dark:text-amber-300">
      部分内容暂时加载失败。<button type="button" class="ml-1 underline" :disabled="refreshing" @click="refreshHome">重新加载</button>
    </section>

    <!-- 精选大图 16:9 定高，右栏最后一张卡吸收余量保持底边对齐 -->
    <div v-if="featuredHighlights.length" class="grid gap-3 md:gap-5 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
      <FeaturedHero :items="featuredHighlights" :show-community="aggregate" />
      <div class="flex min-w-0 flex-col gap-3 md:gap-5">
        <UpNextCard
          class="lg:flex-1"
          :calendar="calendarData"
          :codes="codesData"
          :now="referenceTime"
          :calendar-scope="homeCommunity"
          :limit="upNextLimit"
          :footer="statusInline ? 'auto' : 'always'"
        />
        <StatusCard embedded :class="{ 'lg:hidden': !statusInline }" />
      </div>
    </div>
    <!-- 精选加载中：低干扰骨架，避免先闪"暂无"再替换 -->
    <div v-else-if="highlightsStatus === 'pending' && !highlightsData" class="grid items-start gap-5 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]" aria-hidden="true">
      <div class="panel min-h-[220px] w-full overflow-hidden p-5 sm:min-h-[380px] lg:aspect-video">
        <div class="sd-skeleton size-full rounded-xl" />
      </div>
      <div class="panel space-y-3 p-5">
        <div class="sd-skeleton h-4 w-24 rounded" />
        <div class="sd-skeleton h-3.5 w-full rounded" />
        <div class="sd-skeleton h-3.5 w-4/5 rounded" />
        <div class="sd-skeleton h-3.5 w-3/5 rounded" />
      </div>
    </div>
    <!-- 精选缺位（无数据/加载失败）：不放大空框，右栏卡片双列补位 -->
    <div v-else class="grid items-start gap-5 md:grid-cols-2">
      <UpNextCard :calendar="calendarData" :codes="codesData" :now="referenceTime" :calendar-scope="homeCommunity" />
      <StatusCard embedded />
    </div>

    <ActivityStrip
      :entries="calendarData?.ongoing ?? []"
      :now="referenceTime"
      :calendar-scope="homeCommunity"
      :show-community="aggregate"
    />

    <HomeChangesList
      :key="homeCommunity"
      class="mt-4 md:mt-6 lg:mt-10"
      :calendar="calendarData"
      :changes="changesData"
      :now="referenceTime"
      :show-community="aggregate"
    />

    <div class="mt-4 grid items-start gap-3 md:mt-6 md:gap-5 lg:mt-10 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)] lg:gap-6">
      <section
        ref="feedSection"
        class="panel-bleed min-w-0 scroll-mt-28 overflow-hidden md:scroll-mt-20"
        :class="{ 'sd-loading-strip': feedStatus === 'pending' && feedItems.length > 0 }"
        aria-labelledby="feed-title"
      >
        <header class="flex flex-wrap items-center justify-between gap-3 border-b border-line px-4 py-3.5 sm:px-5">
          <h2 id="feed-title" class="text-lg font-bold text-ink">最新 · 最热</h2>
          <LayoutGroup id="home-feed-tabs">
            <div role="tablist" aria-label="内容筛选" class="flex gap-0.5 rounded-[10px] bg-chip p-[3px]">
              <button
                v-for="tab in FEED_TABS"
                :key="tab.key"
                type="button"
                role="tab"
                :aria-selected="feedTab === tab.key"
                class="relative isolate h-8 rounded-lg px-3.5 text-[13px] transition-colors"
                :class="feedTab === tab.key ? 'font-semibold text-ink' : 'text-muted hover:text-ink'"
                @click="selectTab(tab.key)"
              >
                <motion.span
                  v-if="feedTab === tab.key"
                  layout-id="home-feed-pill"
                  :transition="SPRING_PILL"
                  class="pointer-events-none absolute inset-0 rounded-lg bg-card shadow-sm"
                  aria-hidden="true"
                />
                <span class="relative z-10">{{ tab.label }}</span>
              </button>
            </div>
          </LayoutGroup>
        </header>
        <UiSkeleton v-if="feedStatus === 'pending' && !feedItems.length" variant="feed" :rows="6" label="正在加载动态…" />
        <div
          v-else
          :key="feedRevealKey"
          class="sd-reveal transition-opacity duration-200"
          :class="{ 'opacity-65': feedStatus === 'pending' }"
        >
          <RawFeedRow v-for="row in feedItems" :key="row.id" :item="row" :show-community="aggregate" />
          <div v-if="!feedItems.length" class="px-4 py-16 text-center text-sm text-muted">
            <template v-if="!enabledSources.length && sourcesRequest.status.value !== 'pending'">
              <p>当前尚未启用采集信源。</p>
              <NuxtLink to="/admin/targets" class="mt-2 inline-block font-medium text-brand-ink hover:underline">
                前往管理后台添加信源或一键导入预设 →
              </NuxtLink>
            </template>
            <p v-else>近 7 天暂无内容。</p>
          </div>
        </div>
        <footer class="flex flex-wrap items-center justify-between gap-2 border-t border-line px-4 py-2.5 text-xs text-muted sm:px-5">
          <span>近 7 天共 <span class="num text-[13px] font-semibold text-ink-2">{{ feedTotal }}</span> 条</span>
          <div v-if="totalPages > 1" class="flex items-center gap-1">
            <button :disabled="page <= 1" class="h-9 rounded-[10px] px-3 transition-colors hover:bg-chip hover:text-ink disabled:opacity-40" @click="goPage(page - 1)">上一页</button>
            <span class="mono px-1.5">{{ page }} / {{ totalPages }}</span>
            <button :disabled="page >= totalPages" class="h-9 rounded-[10px] px-3 transition-colors hover:bg-chip hover:text-ink disabled:opacity-40" @click="goPage(page + 1)">下一页</button>
          </div>
        </footer>
      </section>

      <aside class="flex min-w-0 flex-col gap-3 md:gap-5" aria-label="首页侧栏">
        <!-- 桌面端右栏放不下时，履约追踪排在侧栏第一位 -->
        <StatusCard v-if="featuredHighlights.length && !statusInline" embedded class="hidden lg:block" />
        <TrendingCard :items="trendingList" :deltas="trendingDelta" :more-to="{ path: '/contents', query: { ...sectionQuery, tab: 'trending' } }" />
        <EventsCard :events="eventsData?.items ?? []" :show-community="aggregate" :more-to="{ path: '/events', query: sectionQuery }" />
        <CodesCard compact :codes="codesData?.items ?? []" :show-community="aggregate" />
        <SourceHealthCard :sources="sourcesData?.items ?? []" compact />
        <SubscribeCta />
      </aside>
    </div>
  </div>
</template>
