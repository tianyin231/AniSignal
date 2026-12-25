<script setup lang="ts">
import { beijingParts } from '~/utils/schedule'

// 聚合首页页头：日期 + "今日信号" + 三个核心数字（24h 新内容 → 数据统计 / 进行中活动 / 来源健康 → 来源页）
const props = defineProps<{
  now: number
  newCount: number | null
  ongoing: number
  sourcesOk: number
  sourcesTotal: number
}>()

const dateLine = computed(() => {
  const p = beijingParts(props.now)
  return `${p.year}.${String(p.month).padStart(2, '0')}.${String(p.day).padStart(2, '0')} ${p.weekday} · ${p.hm} 更新`
})
// 桌面端横排指标胶囊；手机端收敛为一条轻盈内联状态行，避免三个窄框硬挤
const pill = 'panel flex flex-row items-baseline gap-1.5 rounded-xl px-4 py-2.5'
</script>

<template>
  <section class="mb-3 flex flex-wrap items-end justify-between gap-2.5 md:mb-5 md:gap-4">
    <div class="wall-heading min-w-0">
      <div class="flex items-baseline gap-2.5 sm:block">
        <h1 class="text-xl font-bold leading-tight text-ink sm:order-2 sm:text-[32px]">今日信号</h1>
        <p class="mono text-[11px] tracking-wide text-muted sm:mb-1.5 sm:text-xs">{{ dateLine }}</p>
      </div>
      <!-- 手机端轻量单行数据速览，去掉三张 111px 窄卡片边框 -->
      <div class="mt-1.5 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs text-muted sm:hidden">
        <NuxtLink to="/stats" class="inline-flex items-baseline gap-1 hover:text-ink">
          <span class="num text-sm font-bold text-ink">{{ newCount ?? '—' }}</span>
          <span>条新内容</span>
        </NuxtLink>
        <span class="text-line" aria-hidden="true">·</span>
        <span class="inline-flex items-baseline gap-1">
          <span class="num text-sm font-bold text-ink">{{ ongoing }}</span>
          <span>个进行中</span>
        </span>
        <template v-if="sourcesTotal">
          <span class="text-line" aria-hidden="true">·</span>
          <NuxtLink to="/sources" class="inline-flex items-center gap-1 hover:text-ink">
            <span class="size-1.5 rounded-full" :class="sourcesOk === sourcesTotal ? 'bg-ok' : 'bg-warn'" aria-hidden="true" />
            <span class="num text-sm font-bold text-ink">{{ sourcesOk }}<span class="font-medium text-faint">/{{ sourcesTotal }}</span></span>
            <span>来源正常</span>
          </NuxtLink>
        </template>
      </div>
    </div>
    <!-- 桌面端（sm+）保持原有三枚指标胶囊 -->
    <div class="hidden sm:flex sm:w-auto sm:gap-2.5">
      <NuxtLink to="/stats" :class="[pill, 'transition-colors hover:border-faint/60']" title="查看每日入库统计">
        <span class="num text-[22px] font-bold text-ink">{{ newCount ?? '—' }}</span>
        <span class="text-[13px] text-muted">条新内容 · 24h</span>
      </NuxtLink>
      <div :class="pill">
        <span class="num text-[22px] font-bold text-ink">{{ ongoing }}</span>
        <span class="text-[13px] text-muted">个活动进行中</span>
      </div>
      <NuxtLink v-if="sourcesTotal" to="/sources" :class="[pill, 'transition-colors hover:border-faint/60']">
        <span class="num flex items-center gap-1.5 text-[22px] font-bold text-ink">
          <span class="size-2 rounded-full" :class="sourcesOk === sourcesTotal ? 'bg-ok' : 'bg-warn'" aria-hidden="true" />
          <span>{{ sourcesOk }}<span class="font-medium text-faint">/{{ sourcesTotal }}</span></span>
        </span>
        <span class="text-[13px] text-muted">来源正常</span>
      </NuxtLink>
    </div>
  </section>
</template>
