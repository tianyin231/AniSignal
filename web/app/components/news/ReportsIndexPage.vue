<script setup lang="ts">
import { communityMeta } from '~/composables/useGameSection'
import { newsChannelCopy } from '~/utils/lexicon'

const props = defineProps<{ community: string }>()
const meta = computed(() => communityMeta(props.community))
const copy = computed(() => newsChannelCopy(props.community, meta.value?.label || props.community))
const apiBase = computed(() => (props.community === 'ai' ? '/api/ai-news' : `/api/news/${props.community}`))
const routeBase = computed(() => `/${props.community}`)

const { api } = usePublicApi()
const kinds = [{ key: 'daily', label: '日报' }, { key: 'weekly', label: '周报' }, { key: 'monthly', label: '月报' }]
const { data } = await useAsyncData(
  () => `${props.community}-reports-index`,
  () => Promise.all(kinds.map(async kind => ({
    ...kind,
    ...await api<{ items: { key: string; title: string; issueNumber: number; count: number }[] }>(`${apiBase.value}/engine/reports/${kind.key}`),
  }))),
)
const visibleKinds = computed(() => (data.value || []).filter(kind => kind.key === 'daily' || kind.items.length))
usePageCommunity(() => props.community)
useSeoMeta({ title: () => `${copy.value.reportsLabel} · AniSignal` })
</script>

<template>
  <div class="space-y-5">
    <BackButton :fallback="routeBase" :label="`返回${copy.title}`" />
    <PageHead :title="copy.reportsLabel" />
    <p class="wall-surface -mt-2 w-fit text-sm text-muted">每篇综述仅引用公开资讯条目；若引用条目撤下，对应条目将同步隐藏。</p>
    <div class="grid items-start gap-5" :class="visibleKinds.length > 1 ? 'md:grid-cols-3' : 'max-w-2xl'">
      <section v-for="kind in visibleKinds" :key="kind.key" class="panel p-5">
        <h2 class="text-[17px] font-bold text-ink">{{ kind.label }}</h2>
        <p v-if="!kind.items.length" class="mt-4 text-sm text-muted">首期尚未发布（配置 AI 模型并产生资讯后每日自动生成）</p>
        <ul class="mt-3 divide-y divide-line-soft">
          <li v-for="issue in kind.items" :key="issue.key" class="py-3">
            <NuxtLink :to="`${routeBase}/reports/${kind.key}/${issue.key}`" class="group block text-[15px] font-medium text-ink transition-colors hover:text-brand-ink">
              {{ issue.title || issue.key }}
              <span class="mt-1 block text-xs tabular-nums text-muted">第 {{ issue.issueNumber }} 期 · {{ issue.count }} 条</span>
            </NuxtLink>
          </li>
        </ul>
      </section>
    </div>
  </div>
</template>
