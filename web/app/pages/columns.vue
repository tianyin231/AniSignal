<script setup lang="ts">
import { ArrowDownWideNarrow, ArrowUpWideNarrow, BookOpen, Check, Link2, Search, X } from 'lucide-vue-next'
import { channelThemeClass, communityHomeTo } from '~/composables/useGameSection'
import { fmtTime } from '~/utils/admin-types'
import { copyText } from '~/utils/clipboard'
import type { ColumnArchive } from '~/utils/columns'
import { COLUMN_TOPICS, platformLabel, TARGET_TYPE_LABELS } from '~/utils/lexicon'

const route = useRoute()
const router = useRouter()
const { api } = usePublicApi()
const { allCommunities } = useGameSection()
const { mediaMode } = useSiteConfig()
const scope = computed(() => String(route.query.community || 'all'))
const order = computed(() => route.query.order === 'asc' ? 'asc' : 'desc')
const pageSize = 30
const maxPage = Math.floor(10_000 / pageSize) + 1
const page = computed(() => Math.min(maxPage, Math.max(1, Math.floor(Number(route.query.page)) || 1)))
const keyword = computed(() => String(route.query.q || '').trim().slice(0, 100))
const search = ref(keyword.value)
const searchOpen = ref(!!keyword.value)
const searchInput = ref<HTMLInputElement>()
watch([keyword, () => route.query.column], () => {
  search.value = keyword.value
  searchOpen.value = !!keyword.value
})
async function toggleSearch() {
  searchOpen.value = !searchOpen.value
  if (searchOpen.value) {
    await nextTick()
    searchInput.value?.focus()
  } else {
    findTitles('')
  }
}
const topic = computed(() => Object.hasOwn(COLUMN_TOPICS, String(route.query.topic)) ? String(route.query.topic) : 'all')
const quiet = computed(() => route.query.noise !== 'show' && !keyword.value)
const query = computed(() => ({
  community: scope.value,
  column: String(route.query.column || '') || undefined,
  topic: topic.value, quiet: quiet.value,
  q: keyword.value || undefined,
  channel: ['official', 'community'].includes(String(route.query.tab)) ? String(route.query.tab) : 'all',
  order: order.value, limit: pageSize, offset: (page.value - 1) * pageSize,
}))
const { data: rawData, status, error, refresh } = await useLazyAsyncData(
  () => 'columns-' + JSON.stringify(query.value),
  (_app, { signal }) => api<ColumnArchive>('/api/columns', { signal, query: query.value }),
)
const data = useKeepPrevious(rawData)
const current = computed(() => data.value?.columns.find(c => c.key === data.value?.current))
const section = computed(() => allCommunities.value.find(c => c.key === (current.value?.community ?? scope.value)))
const version = computed(() => current.value?.kind === 'version')
const singlePage = computed(() => {
  const row = data.value?.items[0]
  return !version.value && current.value?.count === 1 && row?.watch_mode === 'page_watch' ? row : null
})
const pages = computed(() => Math.min(maxPage, Math.ceil((data.value?.total || 0) / pageSize)))
const tabs = computed(() => {
  const column = current.value
  if (!column || !version.value) return [{ key: 'all', label: '收录记录', count: column?.count ?? 0 }]
  return [
    { key: 'all', label: '全部', count: column.count },
    { key: 'official', label: '官方', count: column.official ?? 0 },
    { key: 'community', label: '社区', count: column.count - (column.official ?? 0) },
    { key: 'schedule', label: '日程', count: data.value?.schedules.length ?? 0 },
    { key: 'codes', label: '兑换码', count: data.value?.codes.length ?? 0 },
  ].filter(t => t.count && !(t.key === 'official' && t.count === column.count))
})
const tab = computed(() => tabs.value.find(t => t.key === route.query.tab)?.key ?? 'all')
const timeline = computed(() => !['schedule', 'codes'].includes(tab.value))
const sideVisible = computed(() => version.value && timeline.value && (data.value?.schedules.length || data.value?.codes.length))
const title = computed(() => {
  const column = current.value
  if (!column) return section.value?.domain === 'feed' ? '来源专栏' : '版本专栏'
  return version.value ? (section.value?.label || column.community) + ' ' + column.name + (column.subtitle ? '「' + column.subtitle + '」' : '') + ' 版本专栏' : column.name
})
useSeoMeta({
  title: () => title.value + ' · AniSignal',
  description: '按版本回看官方公告、前瞻、活动日程和社区动态，按来源查阅网页修订、文章和项目发版。',
})

const location = (key: string, sort = order.value, number = 1, term = keyword.value, category = topic.value, showNoise = route.query.noise === 'show') => ({
  path: '/columns',
  query: { community: scope.value, column: current.value?.key, tab: key === 'all' ? undefined : key,
    topic: category === 'all' ? undefined : category, noise: showNoise ? 'show' : undefined,
    q: ['schedule', 'codes'].includes(key) ? undefined : term || undefined,
    order: sort === 'asc' ? sort : undefined, page: number > 1 ? String(number) : undefined },
})
function findTitles(term: string) {
  search.value = term.trim()
  searchOpen.value = !!search.value
  router.push(location(tab.value, order.value, 1, search.value))
}
const archive = ref<HTMLElement | null>(null)
async function goPage(number: number) {
  await router.push(location(tab.value, order.value, number))
  archive.value?.scrollIntoView({ block: 'start' })
}
const shareLabel = ref('复制链接')
let shareTimer: ReturnType<typeof setTimeout> | undefined
async function share() {
  const url = new URL(router.resolve(location('all', 'desc', 1, '', 'all', false)).href, window.location.href)
  shareLabel.value = await copyText(url.href) ? '已复制' : '复制失败'
  clearTimeout(shareTimer)
  shareTimer = setTimeout(() => { shareLabel.value = '复制链接' }, 2000)
}
onBeforeUnmount(() => clearTimeout(shareTimer))
</script>

<template>
  <div>
    <SectionNav :source-column="current?.kind === 'source'" />
    <div v-if="error" class="panel p-8 text-center text-sm text-muted" role="alert">
      <template v-if="error.statusCode === 404 || error.statusCode === 422">
        专栏不存在或当前不可见
        <NuxtLink class="link ml-2" :to="{ path: '/columns', query: { community: 'all' } }">浏览专栏</NuxtLink>
      </template>
      <template v-else>
        专栏加载失败<button type="button" class="link ml-2" @click="refresh()">重新加载</button>
      </template>
    </div>
    <div
      v-else-if="data && current" class="grid min-w-0 grid-cols-1 items-start gap-4 lg:gap-5"
      :class="[channelThemeClass(current.community), { 'lg:grid-cols-[280px_minmax(0,1fr)]': !version }]"
      :aria-busy="status === 'pending'"
    >
      <ColumnDirectory v-if="!version" :columns="data.columns" :current="current" :scope="scope" />
      <div class="min-w-0 space-y-4 lg:space-y-5">
        <div class="panel overflow-hidden">
          <div class="flex gap-2" :class="version ? 'items-center px-2 sm:px-4' : 'items-start p-5 sm:p-6'">
            <ColumnVersions v-if="version" :columns="data.columns" :current="current" :scope="scope" />
            <header v-else class="min-w-0">
              <p class="mb-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px] font-semibold text-accent-ink">
                <span v-if="current.platform">{{ platformLabel(current.platform) }}</span>
                <span v-if="current.platform === 'github'">{{ TARGET_TYPE_LABELS.releases }}</span>
                <span v-else-if="singlePage">{{ TARGET_TYPE_LABELS.page_watch }}</span>
                <span v-else-if="current.platform === 'web_page'">{{ TARGET_TYPE_LABELS.list_watch }}</span>
              </p>
              <h1 id="column-title" class="text-xl leading-snug font-bold text-balance text-ink [overflow-wrap:anywhere] sm:text-[26px]">{{ current.name }}</h1>
              <p v-if="!singlePage" class="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-[13px] tabular-nums text-muted">
                <span>收录 {{ current.count }} 条</span>
                <span>
                  {{ fmtTime(current.first_at).slice(0, 10) }}
                  <template v-if="fmtTime(current.first_at).slice(0, 10) !== fmtTime(current.last_at).slice(0, 10)">
                    – {{ fmtTime(current.last_at).slice(0, 10) }}
                  </template>
                </span>
              </p>
            </header>
            <button
              type="button" class="ml-auto flex h-9 shrink-0 bg-chip text-ink-2 hover:text-brand-ink items-center gap-1.5 rounded-[10px] px-2.5 text-xs font-medium transition-colors"
              :aria-label="shareLabel" :title="shareLabel" @click="share"
            >
              <component :is="shareLabel === '已复制' ? Check : Link2" :size="16" aria-hidden="true" />
              <span aria-live="polite" class="sr-only sm:not-sr-only">{{ shareLabel }}</span>
            </button>
          </div>
          <div v-if="singlePage" class="flex flex-wrap items-center justify-between gap-3 border-t border-line-soft px-5 py-3.5 text-[13px] sm:px-6">
            <span class="text-muted">{{ singlePage.last_revision_at ? '最近修订 ' + fmtTime(singlePage.last_revision_at) : '已收录首版' }}</span>
            <NuxtLink class="link" :to="'/contents/' + singlePage.id">查看正文</NuxtLink>
          </div>
        </div>
        <ColumnCover v-if="version" :key="current.key" :entry="current" :game="section?.label || current.community" :highlights="data.highlights" />

        <ContentVersionDiff
          v-if="singlePage?.revisions" :key="singlePage.id" :content-id="singlePage.id" :initial-open="true"
          :revision-count="singlePage.revisions" :has-source-revision="singlePage.has_source_revision"
          :image-mode="mediaMode(singlePage.platform, 'image') === 'hide' ? 'hide' : 'link'"
        />
        <div v-if="!singlePage" ref="archive" class="grid grid-cols-1 items-start gap-5 scroll-mt-28" :class="{ 'lg:grid-cols-[minmax(0,1fr)_320px] xl:grid-cols-[minmax(0,1fr)_344px]': sideVisible }">
          <div class="min-w-0 space-y-4">
            <section v-if="timeline && data.events.length" class="panel divide-y divide-line-soft px-5">
              <h2 class="py-3 text-base font-bold text-ink">本版要点</h2>
              <NuxtLink v-for="event in data.events" :key="event.id" :to="'/events/' + event.id" class="group block py-3 text-sm [overflow-wrap:anywhere]">
                <div class="flex flex-wrap items-center gap-2 font-semibold text-ink group-hover:text-brand-ink">
                  <span v-if="event.status_label" class="rounded bg-accent-soft px-1.5 py-0.5 text-xs text-accent-ink">{{ event.status_label }}</span>
                  {{ event.title }}
                  <span v-if="event.has_source_revision" class="whitespace-nowrap rounded bg-brand-soft px-1.5 text-xs text-brand-ink">官方原文修订</span>
                </div>
                <p v-if="event.conclusion || event.summary" class="mt-1 line-clamp-2 leading-relaxed text-ink-2">{{ event.conclusion || event.summary }}</p>
                <dl v-if="event.facts.length" class="mt-2 flex flex-wrap gap-x-5 gap-y-1 text-[13px]">
                  <div v-for="fact in event.facts.slice(0, 3)" :key="fact.label" class="flex min-w-0 gap-2">
                    <dt class="text-muted">{{ fact.label }}</dt><dd class="font-medium text-ink">{{ fact.value }}</dd>
                  </div>
                </dl>
              </NuxtLink>
            </section>
            <section class="panel overflow-hidden" aria-labelledby="archive-title">
              <div class="flex min-h-14 items-center justify-between gap-1 px-2 py-2 sm:gap-3 sm:px-5" :class="{ 'border-b border-line-soft': timeline }">
                <h2 id="archive-title" class="shrink-0 pl-1 text-base font-bold text-ink" :class="{ 'max-sm:sr-only': tabs.length > 1 }">
                  {{ version ? '版本动态' : '收录记录' }}
                  <span v-if="tabs.length === 1" class="num ml-1.5 text-sm font-medium text-muted">{{ current.count }}</span>
                </h2>
                <nav v-if="tabs.length > 1" class="flex min-w-0 flex-1 items-center gap-0.5 overflow-x-auto [scrollbar-width:none] sm:gap-1" aria-label="专栏内容">
                  <NuxtLink
                    v-for="t in tabs" :key="t.key" :to="location(t.key)"
                    class="flex h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-[9px] px-1.5 text-[13px] min-[375px]:px-2 sm:px-3 sm:text-sm"
                    :class="[tab === t.key ? 'bg-accent-soft font-semibold text-accent-ink' : 'text-muted hover:bg-chip hover:text-ink',
                             { 'lg:hidden': timeline && ['schedule', 'codes'].includes(t.key) }]"
                    :aria-current="tab === t.key ? 'page' : undefined"
                  >
                    {{ t.label }}<span class="num hidden text-xs sm:inline">{{ t.count }}</span>
                  </NuxtLink>
                </nav>
                <div v-if="timeline && (current.count > 1 || keyword)" class="ml-auto flex shrink-0 items-center gap-0.5 sm:gap-2">
                  <button
                    type="button" class="grid size-8 place-items-center rounded-lg text-muted hover:bg-chip hover:text-ink max-[360px]:w-6 sm:size-9"
                    :class="{ 'bg-chip text-brand-ink': searchOpen }" :aria-expanded="searchOpen" :aria-label="searchOpen ? '关闭搜索' : '搜索本栏标题'" @click="toggleSearch"
                  >
                    <Search :size="16" aria-hidden="true" />
                  </button>
                  <NuxtLink
                    v-if="data.total > 1" :to="location(tab, order === 'asc' ? 'desc' : 'asc')"
                    class="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-lg px-1.5 text-xs text-muted hover:bg-chip hover:text-ink max-[360px]:px-1 sm:px-2"
                    :aria-label="order === 'asc' ? '切换为最新在前' : '切换为最早在前'"
                  >
                    <component :is="order === 'asc' ? ArrowUpWideNarrow : ArrowDownWideNarrow" :size="16" aria-hidden="true" />
                    <span class="hidden sm:inline">{{ order === 'asc' ? '最早在前' : '最新在前' }}</span>
                  </NuxtLink>
                </div>
              </div>
              <template v-if="timeline">
                <nav v-if="version" aria-label="内容类型" class="flex flex-wrap items-center gap-1 border-b border-line-soft px-3 py-2 text-[13px] sm:px-5">
                  <NuxtLink v-for="(label, key) in COLUMN_TOPICS" :key="key" :to="location(tab, order, 1, keyword, key)"
                    class="whitespace-nowrap rounded-lg px-2 py-1.5" :aria-current="topic === key ? 'page' : undefined"
                    :class="topic === key ? 'bg-chip font-semibold text-ink' : 'text-muted hover:text-brand-ink'">{{ label }}</NuxtLink>
                  <span v-if="!keyword && data.total < (tabs.find(t => t.key === tab)?.count ?? 0)"
                    class="ml-auto whitespace-nowrap px-2 text-xs tabular-nums text-muted" role="status">匹配 {{ data.total }} 条</span>
                  <NuxtLink v-if="!keyword" class="ml-auto whitespace-nowrap px-2 py-1.5 text-muted hover:text-ink" :to="location(tab, order, 1, keyword, topic, quiet)">
                    {{ quiet ? '显示抽奖等动态' : '隐藏抽奖等动态' }}
                  </NuxtLink>
                </nav>
                <form v-if="searchOpen" role="search" class="flex items-center gap-2 border-b border-line-soft px-4 py-3 sm:px-6" @submit.prevent="findTitles(search)" @keydown.esc="toggleSearch">
                  <div class="relative min-w-0 flex-1">
                    <input ref="searchInput" v-model="search" type="text" maxlength="100" placeholder="搜索本栏标题" aria-label="搜索本栏标题" class="input h-9 w-full pr-9 text-[13px]">
                    <button type="button" class="absolute inset-y-0 right-0 grid w-9 place-items-center text-muted" aria-label="清除搜索" @click="findTitles('')">
                      <X :size="15" aria-hidden="true" />
                    </button>
                  </div>
                  <span v-if="keyword" class="shrink-0 px-1 text-xs text-muted" role="status">{{ data.total }} 条</span>
                  <button class="h-9 shrink-0 rounded-[10px] bg-brand-soft px-3 text-[13px] font-semibold text-brand-ink">搜索</button>
                </form>
                <ColumnTimeline v-if="data.items.length" :items="data.items" :version="version" />
                <p v-else-if="keyword && !data.total" class="p-8 text-center text-sm text-muted">本栏没有匹配的标题</p>
                <p v-else-if="!data.total" class="p-8 text-center text-sm text-muted">暂无符合条件的动态</p>
                <p v-else class="p-8 text-center text-sm text-muted">
                  此页暂无记录<NuxtLink class="link ml-2" :to="location('all')">返回第一页</NuxtLink>
                </p>
                <footer v-if="pages > 1" class="flex items-center justify-center gap-5 border-t border-line-soft p-3 text-sm">
                  <button type="button" class="link h-9 disabled:opacity-40" :disabled="page <= 1" @click="goPage(page - 1)">上一页</button>
                  <span class="num text-muted">{{ page }} / {{ pages }}</span>
                  <button type="button" class="link h-9 disabled:opacity-40" :disabled="page >= pages" @click="goPage(page + 1)">下一页</button>
                </footer>
              </template>
            </section>
            <ColumnSchedule v-if="tab === 'schedule'" :key="current.key" :entries="data.schedules" />
            <ColumnCodes v-else-if="tab === 'codes'" :key="current.key" :codes="data.codes" />
          </div>
          <aside v-if="sideVisible" class="hidden min-w-0 space-y-5 lg:block" aria-label="日程与兑换码">
            <ColumnCodes v-if="data.codes.length" :key="current.key" :codes="data.codes" />
            <ColumnSchedule v-if="data.schedules.length" :key="current.key" :entries="data.schedules" />
          </aside>
        </div>
      </div>
    </div>
    <UiSkeleton v-else-if="status === 'pending' && !data" variant="feed" :rows="6" label="正在加载专栏…" />
    <section v-else class="panel px-4 py-12 text-center">
      <BookOpen :size="28" class="mx-auto mb-4 text-muted" aria-hidden="true" />
      <h1 class="text-lg font-bold text-ink">{{ title }}</h1>
      <p class="mt-2 text-sm text-muted">
        {{ section?.domain === 'feed' ? '暂无网页、订阅或项目发版记录' : '已收录的官方内容中暂无明确的版本号' }}
      </p>
      <NuxtLink class="link mt-4 inline-block text-sm" :to="communityHomeTo(scope)">返回总览</NuxtLink>
    </section>
  </div>
</template>
