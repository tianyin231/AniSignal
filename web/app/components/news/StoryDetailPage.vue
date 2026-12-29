<script setup lang="ts">
import { communityMeta } from '~/composables/useGameSection'
import { fmtTime } from '~/utils/admin-types'
import { newsChannelCopy } from '~/utils/lexicon'
import { hangClass } from '~/utils/text'

interface Report { id: string; title: string; summary: string | null; source: { name: string }; publishedAt: string }
interface Story {
  title: string; digest: string | null; summary: string | null; latest: string | null
  sourceCount: number; reportCount: number; latestAt: string | null; status: string
  developments: { factId: string; title: string; firstReportAt: string; reportCount: number; representative: Report }[]
  timeline: Report[]; related: { publicId: string; title: string }[]
}

const props = defineProps<{ community: string }>()
const meta = computed(() => communityMeta(props.community))
const copy = computed(() => newsChannelCopy(props.community, meta.value?.label || props.community))
const apiBase = computed(() => (props.community === 'ai' ? '/api/ai-news' : `/api/news/${props.community}`))
const routeBase = computed(() => `/${props.community}`)

const route = useRoute()
const { api } = usePublicApi()
const { data: story, error, refresh } = await useAsyncData(
  () => `${props.community}-story-${route.params.id}`,
  (_app, { signal }) => api<Story>(`${apiBase.value}/engine/stories/${encodeURIComponent(String(route.params.id))}`, { signal }),
)
usePageCommunity(() => props.community)
useSeoMeta({ title: () => `${story.value?.title || '事件进展'} · AniSignal` })
</script>

<template>
  <div class="mx-auto max-w-[56rem] space-y-5">
    <BackButton :fallback="`${routeBase}?mode=hot`" :label="`返回${copy.title}热点`" />
    <div v-if="error" class="panel p-6">事件暂不可用。<button class="ml-3 text-brand-ink" @click="refresh()">重试</button></div>
    <template v-else-if="story">
      <section class="panel overflow-hidden">
        <div class="sd-detail-body">
          <p class="mb-3 text-[13px] tabular-nums text-muted">{{ story.sourceCount }} 个来源 · {{ story.reportCount }} 篇报道 · {{ story.latestAt ? fmtTime(story.latestAt) : '' }}</p>
          <h1 class="sd-detail-title" :class="hangClass(story.title)">{{ story.title }}</h1>
          <p v-if="story.digest || story.summary" class="mt-5 max-w-[46rem] whitespace-pre-line text-[17px] leading-[1.8] text-ink-2">{{ story.digest || story.summary }}</p>
          <p v-if="story.latest" class="mt-4 max-w-[46rem] rounded-xl bg-chip p-4 text-sm leading-7 text-ink-2">最新进展：{{ story.latest }}</p>
        </div>
      </section>
      <section class="panel overflow-hidden">
        <div class="sd-detail-body">
          <h2 class="sd-detail-h2">事实与进展</h2>
          <ol class="mt-5 space-y-6 border-l border-line pl-5"><li v-for="fact in story.developments" :key="fact.factId">
            <time class="text-xs tabular-nums text-muted">{{ fmtTime(fact.firstReportAt) }} · {{ fact.reportCount }} 篇报道</time>
            <h3 class="mt-1 text-[16px] font-semibold text-ink">{{ fact.title }}</h3>
            <p class="mt-2 max-w-[46rem] text-sm leading-7 text-ink-2">{{ fact.representative.summary }}</p>
            <NuxtLink :to="`${routeBase}/items/${fact.representative.id}`" class="link mt-2 inline-block text-sm">{{ fact.representative.source.name }} · 阅读报道 →</NuxtLink>
          </li></ol>
        </div>
      </section>
      <section class="panel overflow-hidden"><div class="sd-detail-body"><h2 class="sd-detail-h2">报道时间线</h2><ul class="mt-4 divide-y divide-line-soft"><li v-for="report in story.timeline" :key="report.id" class="py-3"><NuxtLink :to="`${routeBase}/items/${report.id}`" class="text-[15px] font-semibold text-ink hover:text-brand-ink">{{ report.title }}</NuxtLink><p class="mt-1 text-xs tabular-nums text-muted">{{ report.source.name }} · {{ fmtTime(report.publishedAt) }}</p></li></ul></div></section>
      <section v-if="story.related.length" class="panel p-5 sm:p-6"><h2 class="sd-detail-h2">相关事件</h2><NuxtLink v-for="related in story.related" :key="related.publicId" :to="`${routeBase}/stories/${related.publicId}`" class="link mt-3 block text-sm">{{ related.title }} →</NuxtLink></section>
    </template>
  </div>
</template>
