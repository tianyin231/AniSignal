<script setup lang="ts">
import { ArrowUpRight } from 'lucide-vue-next'
import type { ApiProductSignal } from '~/composables/usePublicApi'
import { fmtTime } from '~/utils/admin-types'
import { decodeEntities } from '~/utils/text'

const props = defineProps<{ items: ApiProductSignal[]; community?: string }>()

const signalLabels: Record<string, string> = { consumer_received: '实物开箱', quality_issue: '质量反馈' }

interface SignalGroup {
  key: string
  id: number
  labels: string[]
  meta: string
  summary: string
  quote: string
  contentId: number | null
  community?: string | null
  url?: string | null
}

// 同一条内容可能同时是开箱与质量反馈：按内容合并成一个条目、轴徽章并排，
// 不再同标题同链接出现两张卡。摘要里的 HTML 实体一并还原。
const groups = computed<SignalGroup[]>(() => {
  const buckets = new Map<string, [ApiProductSignal, ...ApiProductSignal[]]>()
  for (const item of props.items) {
    const key = item.content_id ? `c${item.content_id}` : `s${item.id}`
    const bucket = buckets.get(key)
    if (bucket) bucket.push(item)
    else buckets.set(key, [item])
  }
  return [...buckets.values()].map((bucket) => {
    const first = bucket[0]
    const summary = [...new Set(bucket.map(item => decodeEntities(item.summary || '').trim()).filter(Boolean))].join('；')
    const quote = decodeEntities(
      bucket.map(item => item.claim_quote || '').find(Boolean) || '',
    )
    return {
      key: first.content_id ? `c${first.content_id}` : `s${first.id}`,
      id: first.id,
      labels: [...new Set(bucket.map(item => signalLabels[item.signal_type] || item.signal_label || '动态'))],
      meta: [first.account || first.platform, fmtTime(first.occurred_at)].filter(Boolean).join(' · '),
      summary,
      quote: quote && quote !== summary ? quote : '',
      contentId: first.content_id ?? null,
      community: first.community,
      url: bucket.map(item => item.url).find(Boolean) ?? null,
    }
  })
})
</script>

<template>
  <ol v-if="items.length" class="divide-y divide-line-soft">
    <li v-for="group in groups" :key="group.key" class="group relative flex items-center gap-3 py-4 first:pt-0 last:pb-0">
      <div class="min-w-0 flex-1 [overflow-wrap:anywhere]">
      <p class="flex flex-wrap items-center gap-x-2 gap-y-1 text-[13px] text-muted">
        <span v-for="label in group.labels" :key="label" class="chip font-semibold" :class="label === '质量反馈' ? 'bg-warn/10 text-warn' : 'bg-brand-soft text-brand-ink'">{{ label }}</span>
        <span class="tabular-nums">{{ group.meta }}</span>
      </p>
      <p class="mt-1.5 text-[15px] font-semibold leading-relaxed text-ink">
        <NuxtLink v-if="group.contentId" :to="{ path: `/contents/${group.contentId}`, query: { community: group.community || community } }" class="transition-colors after:absolute after:inset-0 hover:text-brand-ink">{{ group.summary || '查看站内原文' }}</NuxtLink>
        <template v-else>{{ group.summary }}</template>
      </p>
      <blockquote v-if="group.quote" class="mt-2 border-l-2 border-line pl-3 text-[14px] leading-relaxed text-muted">{{ group.quote }}</blockquote>
      </div>
      <a v-if="group.url" :href="group.url" target="_blank" rel="noopener noreferrer" aria-label="打开来源" title="打开来源" class="sd-press relative z-10 -mr-3 grid size-11 shrink-0 place-items-center rounded-xl text-faint hover:bg-chip hover:text-brand-ink">
        <ArrowUpRight :size="18" aria-hidden="true" />
      </a>
    </li>
  </ol>
  <p v-else class="py-8 text-center text-sm text-muted">暂无履约信号。</p>
</template>
