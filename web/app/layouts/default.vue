<template>
  <AppShell>
    <div class="grid gap-4 py-3.5 md:gap-6 md:py-6 lg:py-7" :class="{ 'xl:grid-cols-[minmax(0,1fr)_300px] 2xl:grid-cols-[minmax(0,1fr)_340px]': showRail }">
      <main class="min-w-0">
        <slot />
      </main>
      <aside v-if="showRail" class="hidden xl:block">
        <div class="sticky top-[88px] space-y-4">
          <RightRail />
        </div>
      </aside>
    </div>
  </AppShell>
</template>

<script setup lang="ts">
import AppShell from '~/components/AppShell.vue'
import { communityMeta, newsRouteCommunity } from '~/composables/useGameSection'

const route = useRoute()
// 首页自带侧栏区块；统计 / 日历 / 内容与事件详情 / 资讯快讯 / 订阅中心 / 定制化需要整宽（后两者有自己的侧栏）
const showRail = computed(() =>
  !['/', '/stats', '/calendar', '/columns', '/watch', '/project', '/sources'].includes(route.path)
  && !newsRouteCommunity(route.path)
  && !['/products', '/custom', '/steam', '/reports'].some(prefix => route.path.startsWith(prefix))
  && !/^\/(contents|events)\/[^/]+$/.test(route.path)
  && communityMeta(String(route.query.community || ''))?.domain !== 'feed',
)
</script>
