<script setup lang="ts">
import { ChevronDown, RefreshCw } from 'lucide-vue-next'
import { communityHomeTo, communityMeta } from '~/composables/useGameSection'
import type { ApiEventBrief, ApiEventList, PublicContentList, PublicContentItem, CalendarDto, CodesDto, HomeChanges, PublicSource } from '~/composables/usePublicApi'
import { toRawItem, utcTimestamp } from '~/utils/public-utils'
import { ongoingActivities, upNextItems } from '~/utils/schedule'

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
// 首屏「全部」列表略过上方精选已经展示的内容，避免同一条紧接着出现两次；
// 若去重后首屏内容流会彻底为空（如小分区/新站点仅数条内容），则保留原列表避免误显空态。
const feedItems = computed(() => {
  const all = (feedData.value?.items ?? []).map(toRawItem)
  if (feedTab.value !== 'all' || page.value !== 1 || !all.length) return all
  const shown = new Set(featuredHighlights.value.slice(0, aggregate.value ? 5 : 4).map(i => i.id))
  const filtered = all.filter(i => !shown.has(i.id))
  return filtered.length ? filtered : all
})
// 手机端先给一屏多的量，其余点开再看，让下方的兑换码、热度榜够得着
const PHONE_ROWS = 8
const phoneExpanded = ref(false)
watch([homeCommunity, feedTab], () => { phoneExpanded.value = false })
const phoneFolded = computed(() => !phoneExpanded.value && page.value === 1 && feedItems.value.length > PHONE_ROWS)
const totalPages = computed(() => feedData.value?.pages ?? 1)
const feedTotal = computed(() => feedData.value?.total ?? 0)

// 页头 / 频道头图数字
const newCount = computed(() => pulseData.value?.total ?? null)
const ongoingCount = computed(() => ongoingActivities(calendarData.value?.ongoing ?? [], referenceTime.value).length)
const upcomingCount = computed(() => upNextItems(calendarData.value, codesData.value?.items, referenceTime.value, 99).length)
const enabledSources = computed(() => (sourcesData.value?.items ?? []).filter(s => s.enabled))
const sourcesOk = computed(() => enabledSources.value.filter(s => s.consecutive_failures === 0).length)
// 频道头图优先取精选 4 卡之外的官方封面，避免与下方首排精选直接撞图
const heroCover = computed(() => {
  const items = featuredHighlights.value
  const beyondRow = items.slice(4)
  const rest = items.slice(1)
  return (
    beyondRow.find(i => i.identity === 'official' && i.cover)
    ?? rest.find(i => i.identity === 'official' && i.cover)
    ?? beyondRow.find(i => i.cover)
    ?? rest.find(i => i.cover)
    ?? items.find(i => i.cover)
  )?.cover
})
const latestEvent = computed(() => {
  // 精选里已有的不在头图重复预告
  const titles = featuredHighlights.value.map(i => i.title)
  const event = eventsData.value?.items.find(e => !titles.some(t => t.includes(e.title)))
  return event ? { title: event.title, to: `/events/${event.id}` } : null
})

const refreshing = ref(false)
const homeError = computed(() => requests.some(request => request.error.value))

const feedSection = ref<HTMLElement | null>(null)
async function goPage(p: number) {
  await router.replace({ query: { ...route.query, page: p > 1 ? String(p) : undefined } })
  // 翻页按钮在列表底部：换页后回到内容流顶部，而不是停在新一页的末尾
  feedSection.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}
// 新列表从所选标签的方向滑入；换频道、翻页时为 0，仅轻微上浮
const slideDir = ref(0)
const feedTabModel = computed<FeedTab>({
  get: () => feedTab.value,
  set: (key) => {
    const order = FEED_TABS.map(t => t.key)
    slideDir.value = Math.sign(order.indexOf(key) - order.indexOf(feedTab.value))
    router.replace({ query: { ...route.query, feed: key === 'all' ? undefined : key, page: undefined } })
  },
})
watch([homeCommunity, page], () => { slideDir.value = 0 })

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
    <SectionNav>
      <button
        v-if="pendingNewContent"
        type="button"
        class="sd-press inline-flex h-10 items-center gap-1.5 whitespace-nowrap rounded-full bg-brand-soft px-3.5 text-[13px] font-semibold text-brand-ink transition-colors hover:bg-brand/20 md:h-9"
        @click="applyUpdates"
      >
        <span class="size-1.5 animate-pulse rounded-full bg-brand" aria-hidden="true" />
        有新内容
      </button>
      <button
        type="button"
        :disabled="refreshing"
        class="sd-press inline-flex h-10 items-center justify-center gap-1.5 whitespace-nowrap rounded-full text-[13px] text-muted hover:bg-chip hover:text-ink disabled:cursor-wait max-sm:w-10 sm:px-3 md:h-9"
        aria-label="刷新"
        @click="pendingNewContent ? applyUpdates() : refreshHome()"
      >
        <RefreshCw :size="16" :class="{ 'animate-spin': refreshing }" aria-hidden="true" />
        <span class="max-sm:hidden">{{ refreshing ? '刷新中…' : '刷新' }}</span>
      </button>
    </SectionNav>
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

    <section v-if="homeError" role="alert" class="panel mb-5 px-4 py-3 text-sm text-amber-700 dark:text-amber-300">
      部分内容暂时加载失败。<button type="button" class="ml-1 underline" :disabled="refreshing" @click="refreshHome">重新加载</button>
    </section>
    <VersionOverview v-if="!aggregate" :key="homeCommunity" :game="homeCommunity" :now="referenceTime" />

    <HighlightShelf v-if="featuredHighlights.length" :items="featuredHighlights" :show-community="aggregate" :layout="aggregate ? 'bento' : 'row'" />
    <!-- 精选加载中：低干扰骨架，避免先闪"暂无"再替换 -->
    <div v-else-if="highlightsStatus === 'pending' && !highlightsData" class="sd-skeleton h-[200px] rounded-[20px] sm:h-[340px] lg:h-[388px] 2xl:h-[420px] 3xl:h-[468px] 4xl:h-[540px]" aria-hidden="true" />

    <!--
      桌面端：内容流 + 侧栏，大屏侧栏拆成两列；侧栏滚到末尾后停在原处，不会随长列表留下整片空白。
      手机端按「未来一周 → 内容流 → 进行中 → 其余」重排。
    -->
    <div class="mt-4 grid grid-cols-1 items-start gap-4 md:mt-5 md:grid-cols-2 md:gap-5 lg:grid-cols-[minmax(0,1fr)_352px] lg:gap-6 2xl:grid-cols-[minmax(0,1fr)_384px] 3xl:grid-cols-[minmax(0,1fr)_372px_372px]">
      <section
        ref="feedSection"
        class="panel min-w-0 scroll-mt-16 max-lg:order-2 md:scroll-mt-20 md:max-lg:col-span-2"
        :class="{ 'sd-loading-strip': feedStatus === 'pending' && feedItems.length > 0 }"
        aria-labelledby="feed-title"
      >
        <!-- 筛选随列表吸顶，翻到深处也能直接切换 -->
        <header v-stuck class="sd-feed-head sticky top-14 z-20 flex items-center justify-between gap-3 rounded-t-[15px] border-b border-line px-4 py-2.5 sm:px-5 sm:py-3 md:top-16">
          <h2 id="feed-title" class="text-[17px] font-bold text-ink max-sm:sr-only">最新 · 最热</h2>
          <SegTabs v-model="feedTabModel" :options="FEED_TABS" label="内容筛选" block />
        </header>
        <UiSkeleton v-if="feedStatus === 'pending' && !feedItems.length" variant="feed" :rows="6" label="正在加载动态…" />
        <div
          v-else
          :key="feedRevealKey"
          class="sd-rows-2-wide sd-slide transition-opacity duration-200"
          :class="{ 'opacity-65': feedStatus === 'pending' }"
          :style="{ '--dir': slideDir }"
        >
          <RawFeedRow v-for="(row, index) in feedItems" :key="row.id" :item="row" :show-community="aggregate" :class="{ 'max-md:hidden': phoneFolded && index >= PHONE_ROWS }" />
          <button
            v-if="phoneFolded"
            type="button"
            class="sd-press flex h-12 w-full items-center justify-center gap-1 text-[15px] font-semibold text-brand-ink md:hidden"
            @click="phoneExpanded = true"
          >
            再看 {{ feedItems.length - PHONE_ROWS }} 条<ChevronDown :size="17" aria-hidden="true" />
          </button>
          <div v-if="!feedItems.length" class="col-span-full px-4 py-16 text-center text-sm text-muted">
            <template v-if="!enabledSources.length && sourcesRequest.status.value !== 'pending'">
              <p>当前尚未启用采集信源。</p>
              <NuxtLink to="/admin/targets" class="mt-2 inline-block font-medium text-brand-ink hover:underline">
                前往管理后台添加信源或一键导入预设 →
              </NuxtLink>
            </template>
            <p v-else>近 7 天暂无内容。</p>
          </div>
        </div>
        <PagerBar :class="{ 'max-md:hidden': phoneFolded }" :page="page" :pages="totalPages" :total="feedTotal" label="近 7 天共" @go="goPage" />
      </section>

      <aside class="contents min-w-0 lg:sticky lg:bottom-6 lg:flex lg:min-h-[calc(100dvh-112px)] lg:flex-col lg:gap-5 lg:self-end 3xl:contents" aria-label="首页侧栏">
        <div class="min-w-0 max-lg:contents lg:grid lg:gap-5 3xl:sticky 3xl:bottom-6 3xl:min-h-[calc(100dvh-112px)] 3xl:content-start 3xl:self-end">
          <WeekAgendaCard class="min-w-0 max-lg:order-1 md:max-lg:self-stretch" :class="{ 'md:max-lg:col-span-2': !ongoingCount }" :calendar="calendarData" :codes="codesData" :now="referenceTime" :calendar-scope="homeCommunity" :show-community="aggregate" />
          <OngoingCard class="min-w-0 max-md:order-3 md:max-lg:order-1 md:max-lg:self-stretch" :entries="calendarData?.ongoing ?? []" :now="referenceTime" :show-community="aggregate" />
          <CodesCard v-rise class="min-w-0 max-lg:order-3" :codes="codesData?.items ?? []" :show-community="aggregate" />
          <ChangesCard v-rise class="min-w-0 max-lg:order-3" :changes="changesData" :now="referenceTime" :show-community="aggregate" />
        </div>
        <div class="min-w-0 max-lg:contents lg:grid lg:gap-5 3xl:sticky 3xl:bottom-6 3xl:min-h-[calc(100dvh-112px)] 3xl:content-start 3xl:self-end">
          <TrendingCard v-rise class="min-w-0 max-lg:order-4" :items="trendingList" :show-community="aggregate" :deltas="trendingDelta" :more-to="{ path: '/contents', query: { ...sectionQuery, tab: 'trending' } }" />
          <EventsCard v-rise class="min-w-0 max-lg:order-4" :events="eventsData?.items ?? []" :show-community="aggregate" :more-to="{ path: '/events', query: sectionQuery }" />
          <StatusCard v-rise class="max-lg:order-4" embedded />
          <SubscribeCta v-rise class="min-w-0 max-lg:order-4 md:max-lg:col-span-2" />
        </div>
      </aside>
    </div>
  </div>
</template>
