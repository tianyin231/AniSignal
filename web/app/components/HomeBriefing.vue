<script setup lang="ts">
import type { PublicSourceHealth } from '~/composables/usePublicApi'
import { beijingParts } from '~/utils/schedule'

// 聚合首页页头：标题 + 一行读数（24h 新内容 → 数据统计 / 进行中 → 活动日历 / 来源健康 → 来源页）
const props = defineProps<{
  now: number
  newCount: number | null
  ongoing: number
  sources?: PublicSourceHealth | null
}>()

const dateLine = computed(() => {
  const p = beijingParts(props.now)
  return `${p.year}.${String(p.month).padStart(2, '0')}.${String(p.day).padStart(2, '0')} ${p.weekday} · ${p.hm} 更新`
})
</script>

<template>
  <section class="mb-4 flex flex-wrap items-end justify-between gap-x-6 gap-y-1.5 md:mb-5">
    <div class="wall-heading min-w-0 max-md:flex max-md:items-baseline max-md:gap-2.5">
      <h1 class="sd-page-title">今日信号</h1>
      <p class="text-[13px] tabular-nums text-muted">{{ dateLine }}</p>
    </div>
    <ul class="wall-surface flex flex-wrap items-center text-[13px] leading-none text-muted max-sm:w-full [&>li]:flex [&>li]:h-9 [&>li]:items-center">
      <li>
        <NuxtLink to="/stats" prefetch-on="interaction" class="inline-flex h-full items-center gap-1.5 transition-colors hover:text-ink" title="近 24 小时新内容">
          <span class="num text-xl font-bold text-ink md:text-[28px]"><NumFlow :value="newCount" /></span>条新内容
        </NuxtLink>
      </li>
      <li class="ml-4 border-l border-line pl-4 md:ml-6 md:pl-6">
        <NuxtLink to="/calendar" class="inline-flex h-full items-center gap-1.5 transition-colors hover:text-ink">
          <span class="num text-xl font-bold text-ink md:text-[28px]"><NumFlow :value="ongoing" /></span>项进行中
        </NuxtLink>
      </li>
      <li v-if="sources?.total" class="ml-4 border-l border-line pl-4 md:ml-6 md:pl-6">
        <NuxtLink to="/sources" prefetch-on="interaction" class="inline-flex h-full items-center gap-2 whitespace-nowrap transition-colors hover:text-ink">
          <span class="size-2 rounded-full" :class="sources.failed ? 'bg-warn' : sources.pending ? 'bg-faint' : 'bg-ok'" aria-hidden="true" />
          {{ sources.failed ? `${sources.failed} 个来源异常` : sources.pending ? `${sources.pending} 个待采集` : '来源正常' }}
        </NuxtLink>
      </li>
    </ul>
  </section>
</template>
