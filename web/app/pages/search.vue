<script setup lang="ts">
import { Search } from 'lucide-vue-next'
import type { ApiEventList, PublicContentList } from '~/composables/usePublicApi'
import { toAppEvent, toRawItem } from '~/utils/public-utils'
import { communityMeta } from '~/composables/useGameSection'

const route = useRoute()
const router = useRouter()
const { communities } = useGameSection()
const input = ref(String(route.query.q || ''))
watch(
  () => route.query.q,
  (v) => {
    input.value = String(v || '')
  },
)
const submit = () => {
  if (!input.value.trim()) return
  router.replace({ query: { ...route.query, q: input.value.trim(), page: undefined } })
}

const tab = computed({
  get: () => String(route.query.tab || 'events'),
  set: (v: string) => router.replace({ query: { ...route.query, tab: v, page: undefined } }),
})
const q = computed(() => String(route.query.q || ''))

const { api } = usePublicApi()
const community = computed({
  get: () => communityMeta(String(route.query.community || '')) ? String(route.query.community) : 'all',
  set: (value: string) => router.replace({ query: { ...route.query, community: value, page: undefined } }),
})
const page = computed(() => Math.max(1, Number(route.query.page) || 1))
const eventsRequest = useLazyAsyncData(
  () => `search-events-${community.value}-${q.value}-${page.value}`,
  (_app, { signal }) => (q.value ? api<ApiEventList>('/api/events', { query: { community: community.value, q: q.value, limit: 30, offset: (page.value - 1) * 30 }, signal }) : Promise.resolve({ items: [], total: 0 })),
  { watch: [community, q, page] },
)
const contentsRequest = useLazyAsyncData(
  () => `search-contents-${community.value}-${q.value}-${page.value}`,
  (_app, { signal }) => (q.value ? api<PublicContentList>('/api/contents', { query: { community: community.value, q: q.value, limit: 30, offset: (page.value - 1) * 30 }, signal }) : Promise.resolve({ items: [], total: 0 })),
  { watch: [community, q, page] },
)
const [
  { data: rawEventsData, status: eventsStatus, error: eventsError, refresh: refreshEvents },
  { data: rawContentsData, status: contentsStatus, error: contentsError, refresh: refreshContents },
] = await Promise.all([eventsRequest, contentsRequest])
const eventsData = useKeepPrevious(rawEventsData)
const contentsData = useKeepPrevious(rawContentsData)
const events = computed(() => (eventsData.value?.items ?? []).map(toAppEvent))
const contents = computed(() => (contentsData.value?.items ?? []).map(toRawItem))
const total = computed(() => (tab.value === 'events' ? eventsData.value?.total : contentsData.value?.total) ?? 0)
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / 30)))

const resultTabs = computed(() => [
  { key: 'events' as const, label: `事件 ${(eventsData.value?.total ?? 0).toLocaleString('zh-CN')}` },
  { key: 'contents' as const, label: `内容 ${(contentsData.value?.total ?? 0).toLocaleString('zh-CN')}` },
])

function goPage(value: number) {
  router.replace({ query: { ...route.query, page: value > 1 ? String(value) : undefined } })
  window.scrollTo({ top: 0, behavior: 'smooth' })
}

const hotWords = ['版本更新', '前瞻', '兑换码', '联动', '开源模型']

useSeoMeta({ title: '搜索' })
</script>

<template>
  <div>
    <PageHead title="搜索" />
    <form class="panel flex flex-wrap items-center gap-2 p-2 pl-3.5" @submit.prevent="submit">
      <Search :size="16" class="shrink-0 text-muted" />
      <input
        v-model="input"
        type="search"
        placeholder="搜索事件、正文与译文关键词"
        class="h-11 min-w-0 flex-1 bg-transparent text-[17px] text-ink outline-none placeholder:text-muted"
      >
      <button type="submit" class="btn-primary sd-press h-11 shrink-0 !rounded-xl px-5 md:h-10">搜索</button>
      <select v-model="community" aria-label="搜索范围" class="select h-11 w-full !rounded-xl pl-3 py-2 text-sm sm:w-auto md:h-10">
        <option value="all">全站</option>
        <option v-for="c in communities" :key="c.key" :value="c.key">{{ c.label }}</option>
      </select>
    </form>

    <div class="wall-surface mt-3 flex flex-wrap items-center gap-2 text-[13px] text-muted">
      <span>热门：</span>
      <button
        v-for="w in hotWords"
        :key="w"
        class="sd-press h-10 rounded-full bg-chip px-3.5 text-ink-2 hover:text-brand-ink md:h-8"
        @click="router.replace({ query: { ...route.query, q: w, page: undefined } })"
      >
        {{ w }}
      </button>
    </div>

    <SegTabs v-if="q" v-model="tab" :options="resultTabs" label="结果类型" class="mt-4" />

    <section v-if="!q" class="panel mt-4 px-4 py-12 text-center text-sm text-muted">
      输入关键词搜索事件结论与原始内容。
    </section>
    <template v-else-if="tab === 'events'">
      <UiSkeleton v-if="eventsStatus === 'pending' && !eventsData" variant="feed" :rows="5" label="正在搜索事件…" class="mt-4" />
      <section v-else class="panel mt-4 overflow-clip" :class="{ 'sd-loading-strip': eventsStatus === 'pending' }">
        <p v-if="eventsError && !eventsData" role="alert" class="px-4 py-10 text-center text-sm text-hot">搜索暂时失败。<button type="button" class="ml-1 underline" @click="refreshEvents()">重试</button></p>
        <template v-else>
          <div v-if="events.length" :key="`ev-${community}-${q}-${page}`" class="sd-rows-2 sd-slide transition-opacity duration-200" :class="{ 'opacity-65': eventsStatus === 'pending' }">
            <EventRow v-for="e in events" :key="e.id" :event="e" :show-community="community === 'all'" />
          </div>
          <p v-else class="px-4 py-16 text-center text-sm text-muted">
            没有匹配的事件；可试试「内容」页签查看原始内容。
          </p>
        </template>
        <PagerBar v-if="total" :page="page" :pages="totalPages" :total="total" @go="goPage" />
      </section>
    </template>
    <template v-else>
      <UiSkeleton v-if="contentsStatus === 'pending' && !contentsData" variant="feed" :rows="5" label="正在搜索内容…" class="mt-4" />
      <section v-else class="panel mt-4 overflow-clip" :class="{ 'sd-loading-strip': contentsStatus === 'pending' }">
        <p v-if="contentsError && !contentsData" role="alert" class="px-4 py-10 text-center text-sm text-hot">搜索暂时失败。<button type="button" class="ml-1 underline" @click="refreshContents()">重试</button></p>
        <template v-else>
          <div v-if="contents.length" :key="`ct-${community}-${q}-${page}`" class="sd-rows-2 sd-slide transition-opacity duration-200" :class="{ 'opacity-65': contentsStatus === 'pending' }">
            <RawFeedRow v-for="c in contents" :key="c.id" :item="c" :show-community="community === 'all'" />
          </div>
          <p v-else class="px-4 py-16 text-center text-sm text-muted">没有匹配的内容。</p>
        </template>
        <PagerBar v-if="total" :page="page" :pages="totalPages" :total="total" @go="goPage" />
      </section>
    </template>
  </div>
</template>
