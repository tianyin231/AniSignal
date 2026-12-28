<script setup lang="ts">
import { MotionConfig } from 'motion-v'
import type { PublicSiteConfig } from '~/composables/useSiteConfig'
import { buildDynamicColorCss } from '~/utils/community-palette'

// 全站只注册一次日历账号切换监听，退出时即使不在日历页也清空账号状态。
useCalendarState(true)
// 全站紧凑相对时间基准（RawFeedRow / EventRow 等共用）：页面可见或定时自动校准，防止跨天滞后。
const feedNow = useState('feed-now', () => Date.now())
let feedNowTimer: ReturnType<typeof setInterval> | undefined
const syncFeedNow = () => {
  if (document.visibilityState === 'visible') feedNow.value = Date.now()
}
onMounted(() => {
  feedNow.value = Date.now()
  feedNowTimer = setInterval(syncFeedNow, 60_000)
  document.addEventListener('visibilitychange', syncFeedNow)
})
onBeforeUnmount(() => {
  if (feedNowTimer) clearInterval(feedNowTimer)
  document.removeEventListener('visibilitychange', syncFeedNow)
})
const { api } = usePublicApi()
const { data: siteConfig } = await useAsyncData('site-config', (_app, { signal }) => api<PublicSiteConfig>('/api/site-config', { signal }))
const dynamicPaletteCss = computed(() =>
  buildDynamicColorCss((siteConfig.value?.all_communities ?? []).map(c => c.color)),
)

const route = useRoute()
const requestUrl = useRequestURL()
const { siteUrl } = useRuntimeConfig().public
const baseUrl = computed(() => (siteUrl || requestUrl.origin).replace(/\/+$/, ''))
// 分区和独立专栏各有规范地址；去掉页码、筛选和搜索词。
const canonical = computed(() => {
  const { community, column } = route.query
  const query = new URLSearchParams()
  if (typeof community === 'string' && community) query.set('community', community)
  if (route.path === '/columns' && typeof column === 'string' && column) query.set('column', column)
  return baseUrl.value + route.path + (query.size ? '?' + query : '')
})
useHead({
  titleTemplate: title => !title ? 'AniSignal · 让重要的变化，找到你' : title.includes('AniSignal') ? title : `${title} · AniSignal`,
  link: [{ rel: 'canonical', href: canonical }],
  style: [{ key: 'community-palette', innerHTML: dynamicPaletteCss }],
})
useSeoMeta({
  ogSiteName: 'AniSignal',
  ogType: 'website',
  ogUrl: canonical,
  ogImage: () => `${baseUrl.value}/og.jpg`,
  ogImageWidth: 1200,
  ogImageHeight: 630,
  twitterCard: 'summary_large_image',
})
</script>

<template>
  <MotionConfig reduced-motion="user">
    <NuxtLoadingIndicator color="var(--sd-accent)" :height="3" :throttle="80" />
    <!-- 壁纸与材质状态属于应用，切换布局时不能卸载重建。 -->
    <WallpaperBackdrop />
    <NuxtLayout>
      <NuxtPage />
    </NuxtLayout>
    <AppToaster />
  </MotionConfig>
</template>
