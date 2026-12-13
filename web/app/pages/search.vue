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
  { data: eventsData, status: eventsStatus, error: eventsError, refresh: refreshEvents },
  { data: contentsData, status: contentsStatus, error: contentsError, refresh: refreshContents },
] = await Promise.all([eventsRequest, contentsRequest])
const events = computed(() => (eventsData.value?.items ?? []).map(toAppEvent))
const contents = computed(() => (contentsData.value?.items ?? []).map(toRawItem))
const total = computed(() => (tab.value === 'events' ? eventsData.value?.total : contentsData.value?.total) ?? 0)
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / 30)))

const hotWords = ['版本更新', '前瞻', '兑换码', '联动', '开源模型']

useSeoMeta({ title: '搜索' })
</script>

<template>
  <div>
    <h1 class="sr-only">搜索</h1>
    <form class="panel flex flex-wrap items-center gap-2 p-2 pl-3.5" @submit.prevent="submit">
      <Search :size="16" class="shrink-0 text-muted" />
      <input
        v-model="input"
        type="search"
        placeholder="搜索事件、正文与译文关键词"
        class="min-w-0 flex-1 bg-transparent text-sm text-ink outline-none placeholder:text-muted"
      >
      <button type="submit" class="btn-primary shrink-0 px-3.5 py-1.5">搜索</button>
      <select v-model="community" aria-label="搜索范围" class="select w-full pl-2 py-1.5 text-sm sm:w-auto">
        <option value="all">全站</option>
        <option v-for="c in communities" :key="c.key" :value="c.key">{{ c.label }}</option>
      </select>
    </form>

    <div class="wall-surface mt-3 flex flex-wrap items-center gap-2 text-xs text-muted">
      <span>热门：</span>
      <button
        v-for="w in hotWords"
        :key="w"
        class="rounded bg-chip px-2 py-1 transition-colors hover:text-brand-ink"
        @click="router.replace({ query: { ...route.query, q: w, page: undefined } })"
      >
        {{ w }}
      </button>
    </div>

    <div class="mt-4 flex rounded-lg bg-chip p-1 text-sm">
      <button
        v-for="t in [{ k: 'events', l: `事件 ${(eventsData?.total ?? 0).toLocaleString('zh-CN')}` }, { k: 'contents', l: `内容 ${(contentsData?.total ?? 0).toLocaleString('zh-CN')}` }]"
        :key="t.k"
        type="button"
        class="rounded-md px-2.5 py-1 transition-all"
        :class="tab === t.k ? 'bg-brand-soft font-semibold text-brand-ink' : 'text-muted hover:text-ink'"
        @click="tab = t.k"
      >
        {{ t.l }}
      </button>
    </div>

    <section v-if="!q" class="panel mt-4 px-4 py-12 text-center text-sm text-muted">
      输入关键词搜索事件结论与原始内容。
    </section>
    <section v-else-if="tab === 'events'" class="panel mt-4 overflow-hidden">
      <p v-if="eventsStatus === 'pending'" class="px-4 py-10 text-center text-sm text-muted">搜索中…</p>
      <p v-else-if="eventsError" role="alert" class="px-4 py-10 text-center text-sm text-hot">搜索暂时失败。<button type="button" class="ml-1 underline" @click="refreshEvents()">重试</button></p>
      <template v-else>
        <EventRow v-for="e in events" :key="e.id" :event="e" :show-community="community === 'all'" />
        <p v-if="!events.length" class="px-4 py-10 text-center text-sm text-muted">
          没有匹配的事件；可试试「内容」页签查看原始内容。
        </p>
      </template>
    </section>
    <section v-else class="panel mt-4 overflow-hidden">
      <p v-if="contentsStatus === 'pending'" class="px-4 py-10 text-center text-sm text-muted">搜索中…</p>
      <p v-else-if="contentsError" role="alert" class="px-4 py-10 text-center text-sm text-hot">搜索暂时失败。<button type="button" class="ml-1 underline" @click="refreshContents()">重试</button></p>
      <template v-else>
        <RawFeedRow v-for="c in contents" :key="c.id" :item="c" :show-community="community === 'all'" />
        <p v-if="!contents.length" class="px-4 py-10 text-center text-sm text-muted">没有匹配的内容。</p>
      </template>
    </section>
    <nav v-if="q && totalPages > 1" aria-label="搜索结果分页" class="wall-surface mt-4 flex items-center justify-between text-xs text-muted">
      <span>共 {{ total.toLocaleString('zh-CN') }} 条</span>
      <div class="flex items-center gap-3">
        <button :disabled="page <= 1" class="disabled:opacity-40" @click="router.replace({ query: { ...route.query, page: String(page - 1) } })">上一页</button>
        <span>{{ page }} / {{ totalPages.toLocaleString('zh-CN') }}</span>
        <button :disabled="page >= totalPages" class="disabled:opacity-40" @click="router.replace({ query: { ...route.query, page: String(page + 1) } })">下一页</button>
      </div>
    </nav>
  </div>
</template>
