<script setup lang="ts">
import { Flame, Hash, Search, SearchX, SlidersHorizontal, X } from 'lucide-vue-next'
import type { FeedOverview, PublicContentList } from '~/composables/usePublicApi'
import { toRawItem } from '~/utils/public-utils'
import { communityMeta, platformsForCommunity, useCommunityScope } from '~/composables/useGameSection'
import { platformMeta, type Platform } from '~/utils/data'
import { cleanPlatformTitle } from '~/utils/text'
import { formatCompactStars, type TrendingEditionsResponse, type TrendingPeriod } from '~/utils/git-trending'

const route = useRoute()
const router = useRouter()
const pageSize = 30
// 后端公开列表的分页上界是 10000（MAX_PUBLIC_OFFSET），折算成页数后前后端一致
const MAX_PAGE = Math.floor(10_000 / pageSize) + 1
const platform = computed(() => String(route.query.platform || ''))
const q = computed(() => String(route.query.q || ''))
const activeTopic = computed(() => String(route.query.topic || ''))
const { scope, isAll } = useCommunityScope()
const isXiaoheihe = computed(() => scope.value === 'xiaoheihe')
const page = computed(() => Math.min(MAX_PAGE, Math.max(1, Number(route.query.page) || 1)))
const topic = computed(() => {
  const meta = communityMeta(scope.value)
  return meta?.domain === 'feed' ? meta : undefined
})
const sort = computed(() => String(route.query.sort || 'latest'))
const tab = computed(() => (topic.value ? 'latest' : String(route.query.tab || 'latest')))
const isHotMode = computed(() => (topic.value ? sort.value === 'hot' : tab.value === 'trending'))
const trendingPeriod = computed(() => {
  const raw = String(route.query.period || '')
  return (['daily', 'weekly', 'monthly'].includes(raw) ? raw : '') as TrendingPeriod | ''
})
const trendingIssue = computed(() => String(route.query.issue || ''))
const searchInput = ref(q.value)
watch(q, (v) => (searchInput.value = v))

useSeoMeta({
  title: () => `${topic.value?.label ?? '内容库'} · AniSignal`,
  description: () => topic.value ? `${topic.value.label}主题流动态、AI 解读与持续归档。` : '多平台采集的官方与社区内容，可按分区、平台和时间筛选。',
})

const { api } = usePublicApi()
const shouldCheckGitTrending = computed(() => Boolean(topic.value && scope.value !== 'xiaoheihe'))
const shouldLoadOverview = computed(() => Boolean(topic.value))

const overviewRequest = useLazyAsyncData(
  () => `feed-overview-${scope.value}`,
  (_app, { signal }) => api<FeedOverview>('/api/feeds/overview', { signal, query: { community: scope.value } }),
  { enabled: shouldLoadOverview, watch: [scope] },
)
const gitTrendingRequest = useLazyAsyncData(
  () => `git-trending-${scope.value}-${trendingPeriod.value || 'auto'}-${trendingIssue.value || 'latest'}`,
  (_app, { signal }) => api<TrendingEditionsResponse>('/api/git-trending/editions', {
    signal,
    query: {
      community: scope.value,
      ...(trendingPeriod.value ? { period: trendingPeriod.value } : {}),
      ...(trendingIssue.value ? { period_key: trendingIssue.value } : {}),
    },
  }),
  { enabled: shouldCheckGitTrending, watch: [scope, trendingPeriod, trendingIssue] },
)
const contentsRequest = useLazyAsyncData(
  () => `contents-${scope.value}-${platform.value}-${q.value}-${activeTopic.value}-${page.value}-${tab.value}-${sort.value}`,
  (_app, { signal }) => api<PublicContentList>('/api/contents', {
    signal,
    query: {
      community: scope.value,
      limit: pageSize,
      offset: (page.value - 1) * pageSize,
      ...(sort.value === 'hot' ? { sort: 'hot' } : {}),
      ...(platform.value ? { platform: platform.value } : {}),
      ...(q.value ? { q: q.value } : {}),
      ...(activeTopic.value ? { topic: activeTopic.value } : {}),
    },
  }),
  { enabled: computed(() => tab.value !== 'trending'), watch: [scope, platform, q, activeTopic, page, tab, sort] },
)
const trendingRequest = useLazyAsyncData(
  () => `trending-${scope.value}`,
  (_app, { signal }) => api<PublicContentList>('/api/trending', { query: { community: scope.value, hours: 24, limit: 20 }, signal }),
  { enabled: computed(() => tab.value === 'trending'), watch: [scope, tab] },
)

const [
  { data: rawData, status, error },
  { data: rawTrendingData, status: trendingStatus, error: trendingError },
  { data: rawGitTrendingData, status: gitTrendingStatus },
  { data: rawOverviewData },
] = await Promise.all([contentsRequest, trendingRequest, gitTrendingRequest, overviewRequest])
const data = useKeepPrevious(rawData)
const trendingData = useKeepPrevious(rawTrendingData)
const revealKey = ref(`${scope.value}-${platform.value}-${q.value}-${activeTopic.value}-${page.value}-${tab.value}-${sort.value}`)
watch([rawData, rawTrendingData], () => {
  if ((tab.value === 'trending' ? rawTrendingData.value : rawData.value) != null) {
    revealKey.value = `${scope.value}-${platform.value}-${q.value}-${activeTopic.value}-${page.value}-${tab.value}-${sort.value}`
  }
})

// 按当前 scope 严格隔离，避免客户端在主题流间切换时残留上一分区的头图/侧栏数据
const overviewData = computed(() => (rawOverviewData.value?.community === scope.value ? rawOverviewData.value : null))
const gitTrendingData = computed(() => (rawGitTrendingData.value?.community === scope.value ? rawGitTrendingData.value : null))

const hasGitEditions = computed(() => Boolean(shouldCheckGitTrending.value && gitTrendingData.value?.has_editions))
const showGitDesk = computed(() =>
  hasGitEditions.value && route.query.view !== 'feed' && !q.value && !platform.value && !activeTopic.value && sort.value !== 'hot',
)

const activeStatus = computed(() => (tab.value === 'trending' ? trendingStatus.value : status.value))
const activeError = computed(() => (tab.value === 'trending' ? trendingError.value : error.value))
const retry = () => (tab.value === 'trending' ? trendingRequest.refresh() : contentsRequest.refresh())

const list = computed(() =>
  (tab.value === 'trending' ? (trendingData.value?.items ?? []) : (data.value?.items ?? []))
    .filter(item => isAll.value || item.community === scope.value).map(toRawItem),
)
const trendingDelta = computed(() =>
  new Map((trendingData.value?.items ?? []).map(item => [String(item.id), item.delta_view ?? 0])),
)
const totalPages = computed(() => Math.min(MAX_PAGE, Math.max(1, Math.ceil((data.value?.total ?? 0) / pageSize))))
const visiblePlatformTabs = computed(() => platformsForCommunity(scope.value).filter(key => key in platformMeta))
const overviewTopics = computed(() => overviewData.value?.topics ?? [])
const hasActiveFilters = computed(() => Boolean(q.value || activeTopic.value || platform.value))
const mobileFilterOpen = ref(false)
const mobileDrawerFilterCount = computed(() => Number(Boolean(platform.value)) + Number(Boolean(activeTopic.value)))
const hasMobileDrawerFilters = computed(() => (visiblePlatformTabs.value.length > 1 && tab.value !== 'trending') || (Boolean(topic.value) && overviewTopics.value.length > 1))

watch(scope, () => {
  if (platform.value && !visiblePlatformTabs.value.includes(platform.value)) {
    applyQuery({ platform: undefined })
  }
})

function applyQuery(patch: Record<string, string | undefined>) {
  router.replace({ query: { ...route.query, page: undefined, ...patch } })
}

function selectMode(hot: boolean) {
  if (topic.value) applyQuery({ sort: hot ? 'hot' : undefined })
  else applyQuery({ tab: hot ? 'trending' : undefined })
}

function switchFeedView(view: 'editions' | 'feed') {
  if (view === 'editions') {
    applyQuery({ view: undefined, q: undefined, platform: undefined, topic: undefined, sort: undefined })
  } else {
    applyQuery({ view: 'feed' })
  }
}

function selectTrendingPeriod(period: TrendingPeriod) {
  applyQuery({ view: undefined, period, issue: undefined })
}

function selectTrendingIssue(periodKey: string) {
  applyQuery({ view: undefined, period: gitTrendingData.value?.active_period || undefined, issue: periodKey })
}

function toggleTopic(tag: string) {
  applyQuery({ ...(hasGitEditions.value ? { view: 'feed' } : {}), topic: activeTopic.value === tag ? undefined : tag })
}

function clearFilters() {
  searchInput.value = ''
  applyQuery({ q: undefined, platform: undefined, topic: undefined, sort: undefined })
}

function formatHotMetric(item: FeedOverview['hot_items'][number]): string {
  const m = item.metrics
  if (!m) return ''
  if (item.content_type === 'repo') {
    if (m.view) return `+${Number(m.view).toLocaleString('zh-CN')} 新星`
    if (m.like) return `★ ${formatCompactStars(Number(m.like))}`
    return ''
  }
  if (m.like) return `${Number(m.like).toLocaleString('zh-CN')} 赞`
  if (m.reply) return `${Number(m.reply).toLocaleString('zh-CN')} 评`
  if (m.view) return `${Number(m.view).toLocaleString('zh-CN')} 阅`
  return ''
}

const customCreateTo = computed(() =>
  isXiaoheihe.value ? '/account?tab=custom&create=1&source=xiaoheihe' : '/account?tab=custom&create=1',
)
</script>

<template>
  <div class="space-y-5">
    <TopicChannelHero
      v-if="topic"
      :topic="topic"
      :overview="overviewData"
      :git-trending="gitTrendingData"
      :has-git-editions="hasGitEditions"
      :show-git-desk="showGitDesk"
      :custom-create-to="customCreateTo"
      @switch-view="switchFeedView"
    />
    <template v-else>
      <h1 class="sr-only">内容库</h1>
      <SectionNav />
    </template>

    <!-- 趋势刊物视图（有 GitHub Trending 归档且未切入全部收录时） -->
    <GitTrendingDesk
      v-if="showGitDesk && gitTrendingData"
      :data="gitTrendingData"
      :loading="gitTrendingStatus === 'pending'"
      @select-period="selectTrendingPeriod"
      @select-issue="selectTrendingIssue"
      @select-topic="toggleTopic"
    />

    <!-- 统一内容流骨架（按分区配置按需挂出话题筛选与右侧信号栏） -->
    <div v-else :class="topic ? 'grid items-start gap-5 lg:grid-cols-[minmax(0,1fr)_300px]' : ''">
      <div class="min-w-0 space-y-4">
        <section class="panel p-3.5 sm:p-4">
          <div class="flex flex-col gap-2.5 sm:flex-row sm:flex-wrap sm:items-center sm:justify-between">
            <form
              v-if="tab !== 'trending'"
              class="flex min-w-0 w-full items-center gap-2 sm:w-auto sm:flex-initial"
              role="search"
              @submit.prevent="applyQuery({ q: searchInput.trim() || undefined })"
            >
              <div class="relative min-w-0 flex-1 sm:flex-initial">
                <Search :size="15" class="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-faint" aria-hidden="true" />
                <input
                  v-model="searchInput"
                  type="search"
                  :aria-label="topic ? '关键词搜索' : '标题关键词'"
                  :placeholder="topic ? '搜索标题、正文或项目名' : '搜索标题关键词'"
                  class="input h-9 w-full pl-9 text-[13px] sm:w-64"
                >
              </div>
              <button type="submit" class="btn-primary h-9 shrink-0 px-3.5 text-xs">搜索</button>
            </form>

            <div class="flex items-center justify-between gap-2 sm:justify-end">
              <div class="flex gap-0.5 rounded-[10px] bg-chip p-[3px]" role="tablist" aria-label="排序">
                <button
                  type="button"
                  role="tab"
                  :aria-selected="!isHotMode"
                  class="h-8 rounded-lg px-3.5 text-[13px] transition-colors"
                  :class="!isHotMode ? 'bg-card font-semibold text-ink shadow-sm' : 'text-muted hover:text-ink'"
                  @click="selectMode(false)"
                >
                  最新
                </button>
                <button
                  type="button"
                  role="tab"
                  :aria-selected="isHotMode"
                  class="inline-flex h-8 items-center gap-1 rounded-lg px-3.5 text-[13px] transition-colors"
                  :class="isHotMode ? 'bg-card font-semibold text-ink shadow-sm' : 'text-muted hover:text-ink'"
                  @click="selectMode(true)"
                >
                  <Flame :size="14" class="text-hot" aria-hidden="true" />{{ topic ? '热门' : '热度飙升' }}
                </button>
              </div>
              <button
                v-if="hasMobileDrawerFilters"
                type="button"
                class="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-[10px] border px-3 text-xs font-semibold transition-colors md:hidden"
                :class="mobileDrawerFilterCount > 0 ? 'border-brand/50 bg-brand-soft text-brand-ink' : 'border-line bg-card text-ink-2 hover:bg-chip'"
                aria-label="打开内容筛选抽屉"
                :aria-expanded="mobileFilterOpen"
                @click="mobileFilterOpen = true"
              >
                <SlidersHorizontal :size="14" aria-hidden="true" />
                <span>筛选</span>
                <span v-if="mobileDrawerFilterCount > 0" class="num grid size-4 place-items-center rounded-full bg-brand text-[10px] font-bold text-white">
                  {{ mobileDrawerFilterCount }}
                </span>
              </button>
            </div>
          </div>

          <!-- 手机端已选平台/话题速览条 -->
          <div v-if="mobileDrawerFilterCount > 0" class="mt-2.5 flex flex-wrap items-center gap-1.5 text-[11px] md:hidden">
            <button
              v-if="platform"
              type="button"
              class="inline-flex h-7 items-center gap-1 rounded-full bg-brand-soft px-2.5 font-medium text-brand-ink"
              @click="applyQuery({ platform: undefined })"
            >
              {{ platformMeta[platform as Platform]?.label ?? platform }} <X :size="11" aria-hidden="true" />
            </button>
            <button
              v-if="activeTopic"
              type="button"
              class="inline-flex h-7 items-center gap-1 rounded-full bg-brand-soft px-2.5 font-medium text-brand-ink"
              @click="applyQuery({ topic: undefined })"
            >
              #{{ activeTopic }} <X :size="11" aria-hidden="true" />
            </button>
          </div>

          <!-- 桌面端（md+）保持原有内联平台与话题筛选 -->
          <div v-if="visiblePlatformTabs.length > 1 && tab !== 'trending'" class="mt-3 hidden flex-wrap gap-1.5 border-t border-line-soft pt-3 md:flex" aria-label="平台筛选">
            <button
              type="button"
              class="h-7 rounded-full px-3 text-xs transition-colors"
              :class="!platform ? 'bg-ink font-semibold text-card' : 'bg-chip text-ink-2 hover:text-ink'"
              :aria-pressed="!platform"
              @click="applyQuery({ platform: undefined })"
            >
              全部平台
            </button>
            <button
              v-for="key in visiblePlatformTabs"
              :key="key"
              type="button"
              class="h-7 rounded-full px-3 text-xs transition-colors"
              :class="platform === key ? 'bg-ink font-semibold text-card' : 'bg-chip text-ink-2 hover:text-ink'"
              :aria-pressed="platform === key"
              @click="applyQuery({ platform: key })"
            >
              {{ platformMeta[key as Platform]?.label }}
            </button>
          </div>

          <div v-if="topic && overviewTopics.length > 1" class="mt-3 hidden flex-wrap items-center gap-1.5 border-t border-line-soft pt-3 md:flex" aria-label="话题筛选">
            <button
              type="button"
              class="h-7 rounded-full px-3 text-xs transition-colors"
              :class="!activeTopic ? 'bg-ink font-semibold text-card' : 'bg-chip text-ink-2 hover:text-ink'"
              :aria-pressed="!activeTopic"
              @click="applyQuery({ topic: undefined })"
            >
              全部话题
            </button>
            <button
              v-for="t in overviewTopics.slice(0, 10)"
              :key="t.name"
              type="button"
              class="inline-flex h-7 items-center gap-1 rounded-full px-3 text-xs transition-colors"
              :class="activeTopic === t.name ? 'bg-ink font-semibold text-card' : 'bg-chip text-ink-2 hover:text-ink'"
              :aria-pressed="activeTopic === t.name"
              @click="toggleTopic(t.name)"
            >
              <span>{{ t.name }}</span>
              <span class="num text-[11px] opacity-70">{{ t.count }}</span>
            </button>
          </div>
        </section>

        <UiSkeleton v-if="activeStatus === 'pending' && !list.length" variant="feed" :rows="8" label="正在加载内容…" />
        <section v-else-if="activeError && !list.length" role="alert" class="panel px-4 py-12 text-center text-sm text-warn">
          内容暂时加载失败。<button type="button" class="ml-1 font-medium underline" @click="retry">重新加载</button>
        </section>
        <template v-else-if="list.length">
          <div
            v-if="topic"
            :key="revealKey"
            class="sd-reveal space-y-3 transition-opacity duration-200"
            :class="{ 'opacity-65': activeStatus === 'pending' }"
          >
            <TopicFeedCard
              v-for="(item, index) in list"
              :key="item.id"
              :item="item"
              :priority="index < 2"
              :active-topic="activeTopic"
              @select-topic="toggleTopic"
            />
          </div>
          <section
            v-else
            class="panel overflow-hidden transition-opacity duration-200"
            :class="{ 'sd-loading-strip opacity-65': activeStatus === 'pending' }"
          >
            <div :key="revealKey" class="sd-reveal">
              <RawFeedRow
                v-for="item in list"
                :key="item.id"
                :item="item"
                :show-community="isAll"
                :delta-view="tab === 'trending' ? trendingDelta.get(item.id) ?? 0 : 0"
              />
            </div>
          </section>

          <div v-if="tab !== 'trending' && totalPages > 1" class="panel flex items-center justify-between px-4 py-2.5 text-xs text-muted">
            <span class="num">共 {{ data?.total ?? 0 }} 条</span>
            <div class="flex items-center gap-3">
              <button type="button" :disabled="page <= 1" class="transition-colors hover:text-ink disabled:opacity-40" @click="applyQuery({ page: String(page - 1) })">« 上一页</button>
              <span class="mono tabular-nums">{{ page }} / {{ totalPages }}</span>
              <button type="button" :disabled="page >= totalPages" class="transition-colors hover:text-ink disabled:opacity-40" @click="applyQuery({ page: String(page + 1) })">下一页 »</button>
            </div>
          </div>
        </template>
        <section v-else class="panel px-5 py-12 text-center text-sm text-muted">
          <SearchX :size="24" class="mx-auto mb-2 text-faint" aria-hidden="true" />
          <p>
            {{ hasActiveFilters ? '当前筛选条件下暂无匹配内容' : tab === 'trending' ? '24 小时内还没有明显的热度变化。' : isXiaoheihe ? '暂无小黑盒帖子。' : '暂无内容。' }}
          </p>
          <button v-if="hasActiveFilters" type="button" class="mt-2 text-xs font-medium text-brand-ink hover:underline" @click="clearFilters">
            清除筛选
          </button>
        </section>
      </div>

      <!-- 主题流右侧信号栏 -->
      <aside v-if="topic" class="space-y-4 lg:sticky lg:top-[88px]">
        <section v-if="overviewData?.hot_items?.length" class="panel p-4">
          <h2 class="inline-flex items-center gap-1.5 text-sm font-bold text-ink">
            <Flame :size="14" class="text-hot" aria-hidden="true" />近期热门
          </h2>
          <ol class="mt-3 divide-y divide-line-soft">
            <li v-for="(hot, idx) in overviewData.hot_items" :key="hot.id" class="py-2.5 first:pt-0 last:pb-0">
              <NuxtLink :to="`/contents/${hot.id}`" class="group flex items-start gap-2.5">
                <span class="num w-4 shrink-0 pt-0.5 text-xs font-bold tabular-nums" :class="idx < 3 ? 'text-accent-ink' : 'text-faint'">{{ idx + 1 }}</span>
                <div class="min-w-0 flex-1">
                  <p class="line-clamp-2 text-[13px] font-medium leading-snug text-ink transition-colors group-hover:text-brand-ink">
                    {{ hot.brief?.headline || cleanPlatformTitle(hot.title) }}
                  </p>
                  <div class="mt-1 flex flex-wrap items-center gap-x-2 text-[11px] text-faint">
                    <span v-if="hot.source_name" class="max-w-[9rem] truncate">{{ hot.source_name }}</span>
                    <span v-if="formatHotMetric(hot)" class="num font-semibold text-muted">{{ formatHotMetric(hot) }}</span>
                  </div>
                </div>
              </NuxtLink>
            </li>
          </ol>
        </section>

        <BarDistributionCard
          title="热门话题"
          :items="overviewTopics"
          :active="activeTopic"
          :limit="8"
          @select="toggleTopic"
          @reset="applyQuery({ topic: undefined })"
        >
          <template #icon><Hash :size="14" class="text-accent-ink" aria-hidden="true" /></template>
        </BarDistributionCard>

        <SourceHealthMini
          v-if="overviewData?.sources?.length"
          :sources="overviewData.sources"
          title="收录来源"
          :show-more-link="false"
          :limit="10"
        />
      </aside>
    </div>

    <!-- 手机端右侧内容筛选抽屉 -->
    <UiDrawer v-if="hasMobileDrawerFilters" v-model:open="mobileFilterOpen" side="right" title="筛选内容">
      <div class="space-y-5">
        <section v-if="visiblePlatformTabs.length > 1 && tab !== 'trending'">
          <p class="mb-2 text-xs font-semibold text-muted">来源平台</p>
          <div class="grid grid-cols-2 gap-1.5">
            <button
              type="button"
              class="flex h-9 items-center justify-center rounded-xl border px-2.5 text-xs transition-colors"
              :class="!platform ? 'border-brand/50 bg-brand-soft font-semibold text-brand-ink' : 'border-line bg-card text-ink-2 hover:bg-chip'"
              :aria-pressed="!platform"
              @click="applyQuery({ platform: undefined })"
            >
              全部平台
            </button>
            <button
              v-for="key in visiblePlatformTabs"
              :key="key"
              type="button"
              class="flex h-9 items-center justify-center rounded-xl border px-2.5 text-xs transition-colors"
              :class="platform === key ? 'border-brand/50 bg-brand-soft font-semibold text-brand-ink' : 'border-line bg-card text-ink-2 hover:bg-chip'"
              :aria-pressed="platform === key"
              @click="applyQuery({ platform: key })"
            >
              {{ platformMeta[key as Platform]?.label }}
            </button>
          </div>
        </section>

        <section v-if="topic && overviewTopics.length > 1">
          <p class="mb-2 text-xs font-semibold text-muted">热门话题</p>
          <div class="flex flex-wrap gap-1.5">
            <button
              type="button"
              class="h-8 rounded-full border px-3 text-xs font-medium transition-colors"
              :class="!activeTopic ? 'border-brand/50 bg-brand-soft text-brand-ink' : 'border-line bg-card text-ink-2 hover:bg-chip'"
              :aria-pressed="!activeTopic"
              @click="applyQuery({ topic: undefined })"
            >
              全部话题
            </button>
            <button
              v-for="t in overviewTopics.slice(0, 12)"
              :key="t.name"
              type="button"
              class="inline-flex h-8 items-center gap-1 rounded-full border px-3 text-xs font-medium transition-colors"
              :class="activeTopic === t.name ? 'border-brand/50 bg-brand-soft text-brand-ink' : 'border-line bg-card text-ink-2 hover:bg-chip'"
              :aria-pressed="activeTopic === t.name"
              @click="toggleTopic(t.name)"
            >
              <span>{{ t.name }}</span>
              <span class="num text-[11px] opacity-70">{{ t.count }}</span>
            </button>
          </div>
        </section>
      </div>

      <template #footer>
        <button
          type="button"
          class="h-10 flex-1 rounded-[10px] border border-line text-xs font-semibold text-ink-2 transition-colors hover:bg-chip disabled:opacity-40"
          :disabled="mobileDrawerFilterCount === 0"
          @click="applyQuery({ platform: undefined, topic: undefined })"
        >
          重置筛选
        </button>
        <button
          type="button"
          class="btn-primary h-10 flex-[1.5] text-xs"
          @click="mobileFilterOpen = false"
        >
          查看结果
        </button>
      </template>
    </UiDrawer>
  </div>
</template>
