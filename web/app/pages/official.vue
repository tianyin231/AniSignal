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
const slideDir = ref(0)
const tab = computed({
  get: () => visibleTabs.value.some(item => item.key === route.query.tab) ? String(route.query.tab) : 'all',
  set: (v: string) => {
    const order = visibleTabs.value.map(item => item.key)
    slideDir.value = Math.sign(order.indexOf(v) - order.indexOf(tab.value))
    router.replace({ query: { ...route.query, tab: v === 'all' ? undefined : v, page: undefined } })
  },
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
function goPage(value: number) {
  slideDir.value = 0
  router.replace({ query: { ...route.query, page: value > 1 ? value : undefined } })
  window.scrollTo({ top: 0, behavior: 'smooth' })
}

useSeoMeta({ title: '官方动态', description: '各游戏官方账号与官网公告的最新动态，汇总在一处。' })
</script>

<template>
  <div>
    <SectionNav />
    <PageHead title="官方动态" :count="data?.total" />
    <UiSkeleton v-if="status === 'pending' && !data" variant="feed" :rows="8" label="正在加载官方动态…" />
    <section v-else-if="error && !data" role="alert" class="panel px-4 py-10 text-center text-sm text-amber-700 dark:text-amber-300">官方动态暂时加载失败。<button type="button" class="ml-1 underline" @click="refresh()">重新加载</button></section>
    <section
      v-else
      class="panel"
      :class="{ 'sd-loading-strip': status === 'pending' }"
    >
      <header v-stuck class="sd-feed-head sticky top-14 z-20 flex items-center justify-between gap-3 rounded-t-[15px] border-b border-line px-4 py-2.5 sm:px-5 sm:py-3 md:top-16">
        <SegTabs v-model="tab" :options="visibleTabs" label="平台筛选" class="min-w-0" />
        <button
          type="button"
          :aria-pressed="revisedOnly"
          class="sd-press inline-flex h-11 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-xl px-3 text-[13px] font-semibold md:h-9"
          :class="revisedOnly ? 'bg-brand-soft text-brand-ink' : 'text-muted hover:bg-chip hover:text-ink'"
          aria-label="仅看有修订"
          title="仅看有修订"
          @click="revisedOnly = !revisedOnly"
        >
          <GitCompareArrows :size="16" aria-hidden="true" />
          <span class="max-sm:hidden">仅看有修订</span>
        </button>
      </header>
      <div :key="revealKey" class="sd-slide transition-opacity duration-200" :class="{ 'sd-rows-2': !revisedOnly, 'opacity-65': status === 'pending' }" :style="{ '--dir': slideDir }">
        <template v-for="row in list" :key="row.id">
          <RawFeedRow :item="row" :show-community="isAll" />
          <ContentVersionDiff v-if="revisedOnly && row.hasSourceRevision" inline
            :content-id="Number(row.id)" :revision-count="row.revisionCount ?? 0" has-source-revision
            :image-mode="mediaMode(row.platform, 'image')" @open-image="showImage" />
        </template>
      </div>
      <dialog ref="viewer" class="popover m-auto max-w-[95vw] p-2 backdrop:bg-ink/40" @click="viewer?.close()" @close="image = ''">
        <button type="button" class="block p-2 text-sm text-ink">关闭图片</button>
        <img v-if="image" referrerpolicy="no-referrer" :src="image" alt="修订图片" class="max-h-[80dvh] object-contain">
      </dialog>
      <p v-if="!list.length" class="px-4 py-16 text-center text-sm text-muted">
        在已接入来源中暂无此筛选下的官方内容。
      </p>
      <PagerBar v-if="data?.total" :page="page" :pages="totalPages" :total="data.total" @go="goPage" />
    </section>
  </div>
</template>
