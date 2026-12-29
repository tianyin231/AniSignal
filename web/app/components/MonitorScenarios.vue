<script setup lang="ts">
import { Plus } from 'lucide-vue-next'
import { customFeedBadge } from '~/utils/custom-feeds'
import { MONITOR_KINDS, MONITOR_SCENARIOS } from '~/utils/lexicon'
import { loginRoute } from '~/utils/safe-redirect'

// 常见监控场景：点一行就带着模板进入新建；wide 用于主栏双列铺开
defineProps<{ wide?: boolean }>()
const { user } = useAuth()
const scenarios = MONITOR_SCENARIOS.map((scenario) => {
  const kind = MONITOR_KINDS.find(k => k.key === scenario.key)!
  return { ...scenario, label: kind.label, badge: customFeedBadge(kind.platform), to: `/account?tab=custom&create=1&template=${scenario.key}` }
})
</script>

<template>
  <section class="panel px-4 pb-2 pt-4 md:px-5" aria-labelledby="scenarios-title">
    <h2 id="scenarios-title" class="text-[17px] font-bold text-ink">从模板新建</h2>
    <ul class="mt-2" :class="{ 'sm:grid sm:grid-cols-2 sm:gap-x-8': wide }">
      <li v-for="item in scenarios" :key="item.key" class="border-t border-line-soft">
        <NuxtLink :to="user ? item.to : loginRoute(item.to)" class="group flex items-center gap-3 py-3">
          <span class="grid size-9 shrink-0 place-items-center rounded-xl text-xs font-bold text-white" :class="item.badge.badge" aria-hidden="true">{{ item.badge.short }}</span>
          <span class="min-w-0 flex-1">
            <span class="block text-[15px] font-semibold leading-snug text-ink transition-colors group-hover:text-brand-ink">{{ item.title }}</span>
            <span class="mt-0.5 block text-[13px] text-muted">{{ item.label }}</span>
          </span>
          <Plus :size="18" class="shrink-0 text-faint transition-colors group-hover:text-brand-ink" aria-hidden="true" />
        </NuxtLink>
      </li>
    </ul>
  </section>
</template>
