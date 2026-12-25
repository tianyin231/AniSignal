<script setup lang="ts">
import { communityMeta } from '~/composables/useGameSection'
import type { ApiEventList } from '~/composables/usePublicApi'
import { categoryMeta, toAppEvent } from '~/utils/public-utils'
import type { AppEvent } from '~/utils/data'

const tabs = [
  { key: 'all', label: '全部' },
  { key: 'official_announce', label: '公告' },
  { key: 'delay', label: '延期' },
  { key: 'arrived', label: '到货' },
  { key: 'unboxing', label: '开箱' },
  { key: 'quality', label: '质量' },
  { key: 'version_update', label: '版本' },
]
const route = useRoute()
const router = useRouter()
const tab = computed({
  get: () => String(route.query.tab || 'all'),
  set: (v: string) => router.replace({ query: { ...route.query, tab: v, page: undefined } }),
})
const pageSize = 30
// 后端公开列表的分页上界是 10000（MAX_PUBLIC_OFFSET），折算成页数后前后端一致；
// 不夹这一层的话，超过该页时请求会 422，页面却还显示「下一页」
const MAX_PAGE = Math.floor(10_000 / pageSize) + 1
const page = computed(() => Math.min(MAX_PAGE, Math.max(1, Number(route.query.page) || 1)))


const { api } = usePublicApi()
// community=all（首页聚合进入）时跨分区展示并逐行标注分区
const { scope, isAll } = useCommunityScope({ gameOnly: true })
const { data: rawData, status, error, refresh } = await useLazyAsyncData(
  () => `events-${scope.value}-${tab.value}-${page.value}`,
  (_app, { signal }) =>
    api<ApiEventList>('/api/events', {
      signal,
      query: {
        community: scope.value,
        limit: pageSize,
        offset: (page.value - 1) * pageSize,
        ...(tab.value !== 'all' ? { category: tab.value } : {}),
      },
    }),
  { watch: [scope, tab, page] },
)
const data = useKeepPrevious(rawData)
const revealKey = ref(`${scope.value}-${tab.value}-${page.value}`)
watch(rawData, (val) => {
  if (val != null) revealKey.value = `${scope.value}-${tab.value}-${page.value}`
})

const list = computed<AppEvent[]>(() => (data.value?.items ?? []).map(toAppEvent))
const totalPages = computed(() => Math.min(MAX_PAGE, Math.max(1, Math.ceil((data.value?.total ?? 0) / pageSize))))

function goPage(p: number) {
  router.replace({ query: { ...route.query, page: p > 1 ? String(p) : undefined } })
}

useSeoMeta({ title: '事件库', description: '把同一件事的官方与社区动态合并成事件，保留来源、时间线与修订记录。' })
</script>

<template>
  <div>
    <SectionNav />
    <h1 class="wall-surface mb-4 flex w-fit items-center gap-3 text-xl font-bold text-ink">
      事件库<span class="text-sm font-medium text-muted">{{ isAll ? '全部游戏' : communityMeta(scope)?.label }}</span>
    </h1>
    <TabNav v-model="tab" :tabs="tabs" />

    <UiSkeleton v-if="status === 'pending' && !data" variant="feed" :rows="8" label="正在加载事件…" />
    <section v-else-if="error && !data" role="alert" class="panel px-4 py-10 text-center text-sm text-hot">事件暂时加载失败。<button type="button" class="ml-1 underline" @click="refresh()">重新加载</button></section>
    <section
      v-else
      class="panel overflow-hidden transition-opacity duration-200"
      :class="{ 'sd-loading-strip opacity-65': status === 'pending' }"
    >
      <div :key="revealKey" class="sd-reveal">
        <EventRow v-for="e in list" :key="e.id" :event="e" :show-community="isAll" />
      </div>
      <p v-if="!list.length" class="px-4 py-10 text-center text-sm text-muted">
        在已接入来源中暂无此类事件。
      </p>
      <div v-if="totalPages > 1" class="flex items-center justify-between border-t border-slate-200/80 px-4 py-2.5 text-xs text-muted dark:border-zinc-800 dark:text-zinc-500">
        <span>共 {{ data?.total ?? 0 }} 条</span>
        <div class="flex items-center gap-3">
          <button :disabled="page <= 1" class="disabled:opacity-40 hover:text-slate-600 dark:hover:text-zinc-300" @click="goPage(page - 1)">« 上一页</button>
          <span class="mono">{{ page }} / {{ totalPages }}</span>
          <button :disabled="page >= totalPages" class="disabled:opacity-40 hover:text-slate-600 dark:hover:text-zinc-300" @click="goPage(page + 1)">下一页 »</button>
        </div>
      </div>
    </section>
  </div>
</template>
