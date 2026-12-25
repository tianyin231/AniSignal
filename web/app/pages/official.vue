<script setup lang="ts">
import { GitCompareArrows } from 'lucide-vue-next'
import { platformLabel } from '~/utils/lexicon'
import { toRawItem } from '~/utils/public-utils'
import { platformsForCommunity, useCommunityScope } from '~/composables/useGameSection'
import type { PublicContentList } from '~/composables/usePublicApi'

const { mediaMode } = useSiteConfig()
const image = ref('')
const viewer = ref<HTMLDialogElement>()
function showImage(url: string) {
  image.value = url
  viewer.value?.showModal()
}

const tabs = [
  { key: 'all', label: '全部' },
  { key: 'bilibili', label: platformLabel('bilibili') },
  { key: 'miyoushe', label: platformLabel('miyoushe') },
  { key: 'kuro', label: platformLabel('kuro') },
  { key: 'steam', label: platformLabel('steam') },
  { key: 'youtube', label: platformLabel('youtube') },
]
const route = useRoute()
const router = useRouter()
const { scope, isAll } = useCommunityScope()
// 平台筛选随视角变化（映射统一在 useGameSection）：聚合=all 并集，分区各自收敛
const visibleTabs = computed(() => {
  const allowed = platformsForCommunity(scope.value)
  return tabs.filter(t => t.key === 'all' || allowed.includes(t.key))
})
const tab = computed({
  get: () => visibleTabs.value.some(item => item.key === route.query.tab) ? String(route.query.tab) : 'all',
  set: (v: string) => router.replace({ query: { ...route.query, tab: v === 'all' ? undefined : v, page: undefined } }),
})
const revisedOnly = computed({
  get: () => route.query.revised === '1' || route.query.revised === 'true',
  set: (v: boolean) => router.replace({ query: { ...route.query, revised: v ? '1' : undefined, page: undefined } }),
})
const page = computed(() => Math.max(1, Number(route.query.page) || 1))
const pageSize = 30

const { api } = usePublicApi()
const { data: rawData, status, error, refresh } = await useLazyAsyncData(
  () => `official-feed-${scope.value}-${tab.value}-${revisedOnly.value ? 'rev' : 'all'}-${page.value}`,
  (_app, { signal }) =>
    api<PublicContentList>('/api/contents', {
      signal,
      query: {
        community: scope.value, identity: 'official',
        ...(tab.value === 'all' ? {} : { platform: tab.value }),
        ...(revisedOnly.value ? { revised_only: true } : {}),
        limit: pageSize, offset: (page.value - 1) * pageSize,
      },
    }),
)
const data = useKeepPrevious(rawData)
const revealKey = ref(`${scope.value}-${tab.value}-${revisedOnly.value ? '1' : '0'}-${page.value}`)
watch(rawData, (val) => {
  if (val != null) revealKey.value = `${scope.value}-${tab.value}-${revisedOnly.value ? '1' : '0'}-${page.value}`
})
const list = computed(() => (data.value?.items ?? []).map(toRawItem))
const totalPages = computed(() => Math.max(1, Math.ceil((data.value?.total ?? 0) / pageSize)))
const goPage = (value: number) => router.replace({ query: { ...route.query, page: value > 1 ? value : undefined } })

useSeoMeta({ title: '官方动态', description: '各游戏官方账号与官网公告的最新动态，汇总在一处。' })
</script>

<template>
  <div>
    <h1 class="sr-only">官方动态</h1>
    <SectionNav />
    <TabNav v-model="tab" :tabs="visibleTabs">
      <template #actions>
        <button
          type="button"
          :aria-pressed="revisedOnly"
          class="inline-flex h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-[10px] px-3 text-xs font-semibold transition-colors"
          :class="revisedOnly ? 'bg-brand-soft text-brand-ink' : 'text-muted hover:bg-chip hover:text-ink'"
          @click="revisedOnly = !revisedOnly"
        >
          <GitCompareArrows :size="13" aria-hidden="true" />
          仅看有修订
        </button>
      </template>
    </TabNav>

    <UiSkeleton v-if="status === 'pending' && !data" variant="feed" :rows="8" label="正在加载官方动态…" />
    <section v-else-if="error && !data" role="alert" class="panel px-4 py-10 text-center text-sm text-amber-700 dark:text-amber-300">官方动态暂时加载失败。<button type="button" class="ml-1 underline" @click="refresh()">重新加载</button></section>
    <section
      v-else
      class="panel overflow-hidden transition-opacity duration-200"
      :class="{ 'sd-loading-strip opacity-65': status === 'pending' }"
    >
      <div :key="revealKey" class="sd-reveal">
        <template v-for="row in list" :key="row.id">
          <RawFeedRow :item="row" :show-community="isAll" />
          <ContentVersionDiff v-if="revisedOnly && row.hasSourceRevision" inline
            :content-id="Number(row.id)" :revision-count="row.revisionCount ?? 0" has-source-revision
            :image-mode="mediaMode(row.platform, 'image')" @open-image="showImage" />
        </template>
      </div>
      <dialog ref="viewer" class="popover m-auto max-w-[95vw] p-2 backdrop:bg-ink/40" @click="viewer?.close()" @close="image = ''">
        <button type="button" class="block p-2 text-sm text-ink">关闭图片</button>
        <img v-if="image" :src="image" alt="修订图片" referrerpolicy="no-referrer" class="max-h-[80dvh] object-contain">
      </dialog>
      <p v-if="!list.length" class="px-4 py-10 text-center text-sm text-slate-400">
        在已接入来源中暂无此筛选下的官方内容。
      </p>
    </section>
    <nav v-if="data?.total" aria-label="官方动态分页" class="mt-4 flex items-center justify-between px-1 text-xs text-slate-500 dark:text-zinc-400">
      <span>共 {{ data.total }} 条</span>
      <div v-if="totalPages > 1" class="flex items-center gap-3">
        <button :disabled="page <= 1" class="min-h-11 disabled:opacity-40" @click="goPage(page - 1)">上一页</button>
        <span>{{ page }} / {{ totalPages }}</span>
        <button :disabled="page >= totalPages" class="min-h-11 disabled:opacity-40" @click="goPage(page + 1)">下一页</button>
      </div>
    </nav>
  </div>
</template>
