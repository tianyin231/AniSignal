<script setup lang="ts">
import { CheckCircle2, ChevronDown, Clock3, TriangleAlert } from 'lucide-vue-next'
import { fmtTime } from '~/utils/admin-types'
import { platformInfo, TARGET_TYPE_LABELS } from '~/utils/lexicon'
import { relativeTime, toTimestamp } from '~/utils/schedule'
import { sourceHealth } from '~/utils/source-health'
import { communityClasses, communityMeta } from '~/composables/useGameSection'
import type { PublicSource } from '~/composables/usePublicApi'

useSeoMeta({ title: '来源健康', description: '各采集来源的最近运行状态与健康情况。' })

const { api } = usePublicApi()
// 系统级页面：展示全部分区的来源，不跟随顶栏分区
const { data, status, error, refresh } = await useLazyAsyncData(
  'public-sources-all',
  (_app, { signal }) => api<{ items: PublicSource[] }>('/api/sources', { query: { community: 'all' }, signal }),
)
const now = useState('sources-reference-time', () => Date.now())
const health = computed(() => sourceHealth(data.value?.items ?? []))
const headline = computed(() => {
  const { failing, total, disabled, pending } = health.value
  if (failing.length) return `${failing.length} 个来源采集异常`
  if (disabled === total) return '暂无启用的来源'
  if (pending) return `${pending} 个来源待首次采集`
  return '已启用的来源均正常'
})
const groups = computed(() => health.value.groups.map((group) => {
  const meta = communityMeta(group.key)
  return {
    ...group,
    label: meta?.label ?? '其他',
    dot: meta ? communityClasses(meta.color).dot : 'bg-faint',
    platforms: [...new Set(group.items.map(item => platformInfo(item.platform).label))].join(' / '),
  }
}))
// 左右两列各自展开互不牵动；手机上首尾相接，顺序不变
const columns = computed(() => {
  const half = Math.ceil(groups.value.length / 2)
  return [groups.value.slice(0, half), groups.value.slice(half)].filter(column => column.length)
})
const ago = (value: string | null) => (value ? relativeTime(toTimestamp(value), now.value) : '尚未成功')
const typeLabel = (item: PublicSource) => TARGET_TYPE_LABELS[item.target_type] ?? item.target_type
const sourceLabel = (item: PublicSource) => {
  const labels = [communityMeta(item.community)?.label, platformInfo(item.platform).label, typeLabel(item)]
  return [...new Set(labels.filter(Boolean))].join(' · ')
}

// 正常的来源默认收起，只看分区小结；点开再看每一条
const opened = ref<string[]>([])
const toggle = (key: string) => { opened.value = opened.value.includes(key) ? opened.value.filter(item => item !== key) : [...opened.value, key] }
</script>

<template>
  <div>
    <PageHead title="来源健康" />

    <UiSkeleton v-if="status === 'pending' && !data" variant="table" :rows="8" label="正在加载来源健康…" />
    <section v-else-if="error" role="alert" class="panel px-4 py-10 text-center text-sm text-warn">来源暂时加载失败。<button type="button" class="ml-1 underline" @click="refresh()">重新加载</button></section>
    <p v-else-if="!health.total" class="panel px-4 py-12 text-center text-sm text-muted">暂无已接入来源</p>
    <div v-else class="space-y-4 md:space-y-6">
      <!-- 先给结论：现在有没有问题 -->
      <section class="panel flex items-center gap-4 p-4 sm:p-6" role="status">
        <span class="grid size-12 shrink-0 place-items-center rounded-full sm:size-14" :class="health.failing.length ? 'bg-warn/12 text-warn' : health.pending || !health.healthy ? 'bg-chip text-muted' : 'bg-ok/12 text-ok'" aria-hidden="true">
          <TriangleAlert v-if="health.failing.length" :size="26" />
          <Clock3 v-else-if="health.pending || !health.healthy" :size="26" />
          <CheckCircle2 v-else :size="28" />
        </span>
        <div class="min-w-0">
          <h2 class="text-[19px] font-bold leading-snug text-ink sm:text-[22px]">{{ headline }}</h2>
          <p class="mt-0.5 text-[14px] text-muted">
            <span>正常 <span class="num font-semibold text-ink-2">{{ health.healthy }}</span> 个</span>
            <span v-if="health.pending && health.failing.length"> · 待采集 {{ health.pending }} 个</span>
            <span v-if="health.disabled"> · 已停用 {{ health.disabled }} 个</span>
            <span v-if="health.latest" class="max-sm:block"><span class="max-sm:hidden"> · </span>最近成功 {{ ago(health.latest) }}</span>
          </p>
        </div>
      </section>

      <section v-if="health.failing.length" class="panel overflow-hidden" aria-labelledby="failing-title">
        <header class="px-4 pb-2 pt-4 sm:px-6">
          <h2 id="failing-title" class="text-[17px] font-bold text-warn">采集异常</h2>
          <p class="mt-0.5 text-[13px] text-muted">异常期间，这些来源可能有未收录的新消息。</p>
        </header>
        <ul class="divide-y divide-line-soft px-4 sm:px-6 lg:grid lg:grid-cols-2 lg:gap-x-10 lg:divide-y-0">
          <li v-for="(item, index) in health.failing" :key="`${item.platform}-${item.target_type}-${item.name}-${index}`" class="flex items-center gap-3 py-3 lg:border-t lg:border-line-soft">
            <span class="grid size-9 shrink-0 place-items-center rounded-xl text-xs font-bold text-white" :class="platformInfo(item.platform).badge" aria-hidden="true">{{ platformInfo(item.platform).short }}</span>
            <span class="min-w-0 flex-1">
              <span class="block truncate text-[15px] font-semibold text-ink">{{ item.name }}</span>
              <span class="block truncate text-[13px] text-muted">{{ sourceLabel(item) }}</span>
            </span>
            <span class="shrink-0 text-right text-[13px]">
              <span class="block font-semibold text-warn">连续失败 {{ item.consecutive_failures }} 次</span>
              <span class="block tabular-nums text-muted" :title="item.last_success_at ? fmtTime(item.last_success_at) : undefined">{{ item.last_success_at ? `上次成功 ${ago(item.last_success_at)}` : '尚未成功' }}</span>
            </span>
          </li>
        </ul>
      </section>

      <section aria-label="各分区来源" class="grid items-start gap-3 md:grid-cols-2 md:gap-4">
        <div v-for="(column, index) in columns" :key="index" class="min-w-0 space-y-3 md:space-y-4">
        <article v-for="group in column" :key="group.key" class="panel overflow-hidden">
          <button type="button" class="group flex w-full items-center gap-3 px-4 py-3.5 text-left transition-colors hover:bg-chip/50 sm:px-5" :aria-expanded="opened.includes(group.key)" @click="toggle(group.key)">
            <span class="size-2.5 shrink-0 rounded-full" :class="group.dot" aria-hidden="true" />
            <span class="min-w-0 flex-1">
              <span class="block truncate text-[16px] font-semibold text-ink">{{ group.label }}</span>
              <span class="block truncate text-[13px] text-muted"><span class="num">{{ group.items.length }}</span> 个来源 · {{ group.platforms }}</span>
            </span>
            <span class="shrink-0 text-[13px] tabular-nums text-muted">{{ group.latest ? ago(group.latest) : group.items.some(item => item.enabled) ? '待采集' : '已停用' }}</span>
            <ChevronDown :size="18" class="shrink-0 text-faint transition-transform duration-300" :class="{ 'rotate-180': opened.includes(group.key) }" aria-hidden="true" />
          </button>
          <SmoothCollapse :open="opened.includes(group.key)">
            <ul class="mx-4 divide-y divide-line-soft border-t border-line-soft pb-1.5 sm:mx-5">
              <li v-for="(item, index) in group.items" :key="`${item.platform}-${item.target_type}-${item.name}-${index}`" class="flex items-center gap-3 py-2.5">
                <span class="grid size-6 shrink-0 place-items-center rounded-lg text-[10px] font-bold text-white" :class="platformInfo(item.platform).badge" :title="platformInfo(item.platform).label" aria-hidden="true">{{ platformInfo(item.platform).short }}</span>
                <span class="min-w-0 flex-1 truncate text-[14px] text-ink-2"><span class="font-semibold text-ink">{{ item.name }}</span><span class="ml-2 text-[13px] text-muted">{{ typeLabel(item) }}</span></span>
                <span v-if="!item.enabled" class="chip shrink-0 bg-chip text-muted">已停用</span>
                <span v-else-if="!item.last_success_at" class="chip shrink-0 bg-chip text-muted">待采集</span>
                <span v-else class="shrink-0 text-right text-[13px] tabular-nums text-muted">
                  <span class="block" :title="fmtTime(item.last_success_at)">检查 {{ ago(item.last_success_at) }}</span>
                  <span v-if="item.last_change_at" class="block text-xs" :title="fmtTime(item.last_change_at)">变化 {{ ago(item.last_change_at) }}</span>
                </span>
              </li>
            </ul>
          </SmoothCollapse>
        </article>
        </div>
      </section>
    </div>
  </div>
</template>
