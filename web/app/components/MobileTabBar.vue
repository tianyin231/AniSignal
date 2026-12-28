<script setup lang="ts">
import { CalendarDays, House, Layers, Package, UserRound } from 'lucide-vue-next'
import { communityHomeTo, communityMeta } from '~/composables/useGameSection'

// 手机端底部主导航（lg 以下）：首页 / 日历 / 事件 / 商品 / 我的；栏目链接沿用当前分区视角
const route = useRoute()
const { user } = useAuth()

const scope = computed(() => {
  const query = String(route.query.community || '')
  const meta = communityMeta(query)
  return meta && meta.domain !== 'feed' ? meta.key : 'all'
})
const home = computed(() => communityHomeTo(scope.value))

// 事件和商品只在游戏分区产生，资讯快讯频道下改看跨分区
const gameScope = computed(() => communityMeta(scope.value)?.domain === 'news' ? 'all' : scope.value)

const tabs = computed(() => [
  { key: 'home', label: '首页', icon: House, to: home.value, active: route.path === '/' },
  { key: 'calendar', label: '日历', icon: CalendarDays, to: { path: '/calendar', query: { community: scope.value } }, active: route.path === '/calendar' },
  { key: 'events', label: '事件', icon: Layers, to: { path: '/events', query: { community: gameScope.value } }, active: route.path.startsWith('/events') },
  { key: 'products', label: '商品', icon: Package, to: { path: '/products', query: { community: gameScope.value } }, active: route.path.startsWith('/products') },
  { key: 'me', label: '我的', icon: UserRound, to: { path: user.value ? '/account' : '/login' }, active: ['/account', '/watch', '/login', '/register', '/forgot'].includes(route.path) },
])
// 已在首页时再点一次「首页」回到顶部
function onTap(event: MouseEvent, active: boolean, to: { path?: string } | string) {
  const path = typeof to === 'string' ? to.split('?')[0] : to.path
  if (!active || route.path !== path) return
  event.preventDefault()
  window.scrollTo({ top: 0, behavior: 'smooth' })
}
</script>

<template>
  <nav
    class="glass fixed inset-x-0 bottom-0 z-40 grid h-16 grid-cols-5 border-t border-line pb-[env(safe-area-inset-bottom)] lg:hidden"
    aria-label="主导航"
  >
    <NuxtLink
      v-for="tab in tabs"
      :key="tab.key"
      :to="tab.to"
      class="flex flex-col items-center justify-center gap-1 text-xs transition-colors"
      :class="tab.active ? 'font-semibold text-accent-ink' : 'text-faint hover:text-ink'"
      :aria-current="tab.active ? 'page' : undefined"
      @click="onTap($event, tab.active, tab.to)"
    >
      <component :is="tab.icon" :size="22" :stroke-width="tab.active ? 2.3 : 1.9" :class="{ 'sd-tab-pop': tab.active }" aria-hidden="true" />
      {{ tab.label }}
    </NuxtLink>
  </nav>
</template>
