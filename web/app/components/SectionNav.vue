<script setup lang="ts">
import { motion } from 'motion-v'
import { communityHomeTo, communityMeta, newsRouteCommunity } from '~/composables/useGameSection'
import { SPRING_PILL } from '~/utils/motion'

/**
 * 频道栏目导航。
 * 顶栏只有频道一层，栏目放在内容区首行、随页面滚动；默认插槽放在右侧（如首页的刷新按钮）。
 * 视角：URL 指定分区 → 该分区；聚合首页或 community=all → 全部分区；其余跟随分区状态源。
 */
const props = defineProps<{ sourceColumn?: boolean }>()
const route = useRoute()
const { communities } = useGameSection()
const { scope } = useCommunityScope()

const nav = ref<HTMLElement>()
function revealActive() {
  const el = nav.value
  const active = el?.querySelector<HTMLElement>('[aria-current="page"]')
  if (!el || !active) return
  const rail = el.getBoundingClientRect()
  const tab = active.getBoundingClientRect()
  if (tab.right > rail.right - 36) el.scrollLeft += tab.right - rail.right + 36
  else if (tab.left < rail.left + 20) el.scrollLeft += tab.left - rail.left - 20
}

// 壁纸切换会改变导航内边距，屏幕旋转也会改变可视范围。
let observer: ResizeObserver | undefined
onMounted(() => {
  observer = new ResizeObserver(revealActive)
  if (nav.value) observer.observe(nav.value)
  revealActive()
})
onBeforeUnmount(() => observer?.disconnect())
watch([scope, () => route.path], revealActive, { flush: 'post' })

const homeTo = computed(() => communityHomeTo(scope.value))
const isTopic = computed(() => communityMeta(scope.value)?.domain === 'feed')
const isNews = computed(() => communityMeta(scope.value)?.domain === 'news')
const sourceOnly = computed(() => isTopic.value || props.sourceColumn
  || (scope.value === 'all' && !communities.value.some(c => c.domain === 'game')))

const links = computed(() => [
  { key: 'home', label: '总览', to: homeTo.value, active: route.path === '/' || Boolean(newsRouteCommunity(route.path)) },
  ...[
    { path: '/official', label: '官方动态' },
    { path: '/columns', label: sourceOnly.value ? '来源专栏' : '版本专栏', gameOnly: true },
    { path: '/calendar', label: '活动日历' },
    { path: '/events', label: '事件', gameOnly: true },
    { path: '/products', label: '商品追踪', gameOnly: true },
    { path: '/steam', label: 'Steam', gameOnly: true },
    { path: '/contents', label: '内容库' },
  ].filter((item) => {
    if (item.path === '/columns') return !isNews.value && communities.value.some(c => c.domain !== 'news')
    return !isTopic.value && !(item.gameOnly && isNews.value)
  }).map(item => ({
    key: item.path,
    label: item.label,
    to: { path: item.path, query: item.path === '/columns' && props.sourceColumn
      ? { community: scope.value, column: route.query.column } : { community: scope.value } },
    active: route.path.startsWith(item.path),
  })),
])
</script>

<template>
  <div class="wall-surface mb-3 flex items-center justify-between gap-2 max-sm:-mx-1 md:mb-6 md:gap-3">
    <nav ref="nav" class="scroll-hint flex min-w-0 flex-1 items-center gap-1 overflow-x-auto [scrollbar-width:none]" aria-label="站点栏目">
      <NuxtLink
        v-for="link in links"
        :key="link.key"
        :to="link.to"
        class="sd-press relative isolate inline-flex h-10 shrink-0 items-center whitespace-nowrap rounded-full px-4 text-[15px] transition-colors md:h-9 md:px-3.5"
        :class="link.active ? 'font-semibold text-card' : 'text-ink-2 hover:bg-chip hover:text-ink'"
        :aria-current="link.active ? 'page' : undefined"
      >
        <motion.span
          v-if="link.active"
          layout-id="section-nav-active-pill"
          :transition="SPRING_PILL"
          class="pointer-events-none absolute inset-0 rounded-full bg-ink"
          aria-hidden="true"
        />
        <span class="relative z-10">{{ link.label }}</span>
      </NuxtLink>
    </nav>
    <div v-if="$slots.default" class="flex shrink-0 items-center gap-2">
      <slot />
    </div>
  </div>
</template>
