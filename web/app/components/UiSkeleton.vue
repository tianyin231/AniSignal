<script setup lang="ts">
/**
 * 结构化流光骨架屏：替代纯文字「加载中…」，在冷加载时维持真实卡片/列表高度，
 * 避免页脚跳起与数据到达后的大幅跳变。
 */
withDefaults(defineProps<{
  variant?: 'feed' | 'cards' | 'stats' | 'steam' | 'table' | 'reports' | 'lines' | 'agenda'
  rows?: number
  label?: string
}>(), {
  variant: 'feed',
  rows: 6,
  label: '正在加载内容…',
})
</script>

<template>
  <div role="status" :aria-label="label">
    <span class="sr-only">{{ label }}</span>

    <!-- 列表流骨架（官方动态 / 内容库 / 事件库 / 首页 / AI 快讯） -->
    <section v-if="variant === 'feed'" class="panel divide-y divide-line-soft overflow-hidden" aria-hidden="true">
      <div v-for="i in rows" :key="i" class="flex items-start gap-4 px-4 py-4 sm:px-5">
        <div class="min-w-0 flex-1 space-y-2.5">
          <div class="flex items-center gap-2">
            <span class="sd-skeleton h-4 w-12 rounded" />
            <span class="sd-skeleton h-3.5 w-20 rounded" />
            <span class="sd-skeleton h-3.5 w-14 rounded" />
          </div>
          <div class="sd-skeleton h-5 rounded-md" :class="i % 2 === 0 ? 'w-4/5' : 'w-11/12'" />
          <div class="sd-skeleton h-3.5 rounded" :class="i % 3 === 0 ? 'w-2/3' : 'w-3/4'" />
        </div>
        <div v-if="i % 2 === 1" class="sd-skeleton hidden h-16 w-28 shrink-0 rounded-xl sm:block" />
      </div>
    </section>

    <!-- 多列卡片网格骨架（商品追踪 / 版本专栏） -->
    <div v-else-if="variant === 'cards'" class="grid grid-cols-1 gap-5 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4" aria-hidden="true">
      <div v-for="i in rows" :key="i" class="panel overflow-hidden">
        <div class="sd-skeleton aspect-[16/10] w-full" />
        <div class="space-y-2.5 p-4">
          <div class="flex items-center justify-between gap-2">
            <span class="sd-skeleton h-4 w-14 rounded" />
            <span class="sd-skeleton h-3.5 w-12 rounded" />
          </div>
          <div class="sd-skeleton h-5 w-5/6 rounded-md" />
          <div class="sd-skeleton h-4 w-1/2 rounded" />
          <div class="mt-3 border-t border-line-soft pt-2.5">
            <div class="sd-skeleton h-3.5 w-2/3 rounded" />
          </div>
        </div>
      </div>
    </div>

    <!-- 数据统计页骨架（4 指标卡 + 2 图表卡） -->
    <div v-else-if="variant === 'stats'" class="space-y-5" aria-hidden="true">
      <div class="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <div v-for="i in 4" :key="i" class="panel space-y-2.5 p-4">
          <div class="flex items-center justify-between">
            <span class="sd-skeleton h-3.5 w-16 rounded" />
            <span class="sd-skeleton size-4 rounded" />
          </div>
          <div class="sd-skeleton h-7 w-24 rounded-md" />
          <div class="sd-skeleton h-3.5 w-28 rounded" />
        </div>
      </div>
      <div class="grid gap-4 xl:grid-cols-2">
        <div v-for="i in 2" :key="i" class="panel space-y-3 p-4">
          <div class="sd-skeleton h-5 w-28 rounded-md" />
          <div class="sd-skeleton h-60 w-full rounded-xl" />
        </div>
      </div>
    </div>

    <!-- Steam 遥测卡骨架 -->
    <div v-else-if="variant === 'steam'" class="grid grid-cols-1 gap-5 lg:grid-cols-2" aria-hidden="true">
      <div v-for="i in 4" :key="i" class="panel space-y-4 p-5">
        <div class="flex items-center justify-between gap-3">
          <div class="space-y-1.5">
            <div class="sd-skeleton h-5 w-32 rounded-md" />
            <div class="sd-skeleton h-3.5 w-44 rounded" />
          </div>
          <div class="sd-skeleton h-4 w-12 rounded" />
        </div>
        <div class="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <div v-for="j in 4" :key="j" class="space-y-1.5">
            <div class="sd-skeleton h-3 w-14 rounded" />
            <div class="sd-skeleton h-6 w-20 rounded-md" />
          </div>
        </div>
        <div class="sd-skeleton h-36 w-full rounded-xl" />
      </div>
    </div>

    <!-- 表格骨架（来源健康） -->
    <section v-else-if="variant === 'table'" class="panel overflow-hidden" aria-hidden="true">
      <div class="flex gap-4 border-b border-line px-4 py-3">
        <span class="sd-skeleton h-3.5 w-28 rounded" />
        <span class="sd-skeleton h-3.5 w-16 rounded" />
        <span class="sd-skeleton h-3.5 w-20 rounded" />
        <span class="sd-skeleton ml-auto h-3.5 w-24 rounded" />
      </div>
      <div class="divide-y divide-line-soft">
        <div v-for="i in rows" :key="i" class="flex items-center gap-4 px-4 py-3.5">
          <span class="sd-skeleton h-4 w-40 rounded" />
          <span class="sd-skeleton h-5 w-14 rounded-full" />
          <span class="sd-skeleton h-4 w-24 rounded" />
          <span class="sd-skeleton ml-auto h-4 w-28 rounded" />
          <span class="sd-skeleton h-5 w-12 rounded-full" />
        </div>
      </div>
    </section>

    <!-- 嵌入式轻骨架条（侧栏卡片 / 账号中心子卡片 / 履约追踪） -->
    <div v-else-if="variant === 'lines'" class="space-y-2.5" aria-hidden="true">
      <div
        v-for="i in rows"
        :key="i"
        class="sd-skeleton rounded-md"
        :class="i === 1 ? 'h-4 w-4/5' : i === rows ? 'h-3 w-1/2' : 'h-3.5 w-11/12'"
      />
    </div>

    <!-- 嵌入式日程清单骨架（活动日历重点面板 / 月历当日详情） -->
    <div v-else-if="variant === 'agenda'" class="divide-y divide-line-soft" aria-hidden="true">
      <div v-for="i in rows" :key="i" class="space-y-2 px-5 py-3.5">
        <div class="flex items-center justify-between gap-2">
          <div class="flex items-center gap-1.5">
            <span class="sd-skeleton h-4 w-12 rounded" />
            <span class="sd-skeleton h-3.5 w-10 rounded" />
          </div>
          <span class="sd-skeleton h-3.5 w-16 rounded" />
        </div>
        <div class="sd-skeleton h-4 rounded-md" :class="i % 2 === 0 ? 'w-3/4' : 'w-11/12'" />
        <div class="sd-skeleton h-3 w-2/5 rounded" />
      </div>
    </div>

    <!-- 周期报告卡骨架 -->
    <div v-else class="grid gap-4 md:grid-cols-2" aria-hidden="true">
      <div v-for="i in rows" :key="i" class="panel space-y-3 p-5">
        <div class="flex items-center gap-2">
          <span class="sd-skeleton h-5 w-16 rounded-full" />
          <span class="sd-skeleton h-4 w-20 rounded" />
        </div>
        <div class="sd-skeleton h-5 w-5/6 rounded-md" />
        <div class="sd-skeleton h-3.5 w-full rounded" />
        <div class="sd-skeleton h-3.5 w-2/3 rounded" />
      </div>
    </div>
  </div>
</template>
