<script setup lang="ts">
import { communityMeta } from '~/composables/useGameSection'
import { fmtTime } from '~/utils/admin-types'
import { newsChannelCopy } from '~/utils/lexicon'
import { hangClass } from '~/utils/text'

interface Item {
  id: string; title: string; originalTitle: string | null; summary: string | null; reason: string | null
  source: { name: string }; links: { original: string }; publishedAt: string | null; selected: boolean
  readingMode: string; body: { zh: string | null; original: string | null; complete: boolean } | null
  hasTranslation: boolean; group: { factId: string; additionalSourceCount: number } | null
  story: { publicId: string; title: string } | null; relatedStories: { publicId: string; title: string }[]
}

const props = defineProps<{ community: string }>()
const meta = computed(() => communityMeta(props.community))
const copy = computed(() => newsChannelCopy(props.community, meta.value?.label || props.community))
const apiBase = computed(() => (props.community === 'ai' ? '/api/ai-news' : `/api/news/${props.community}`))
const routeBase = computed(() => `/${props.community}`)

const route = useRoute()
const { api } = usePublicApi()
const original = ref(false)
const { data: item, error, refresh } = await useAsyncData(
  () => `${props.community}-item-${route.params.id}-${original.value}`,
  (_app, { signal }) => api<Item>(`${apiBase.value}/engine/items/${encodeURIComponent(String(route.params.id))}${original.value ? '/original' : ''}`, { signal }),
)
usePageCommunity(() => props.community)
useSeoMeta({ title: () => `${item.value?.title || '快讯详情'} · AniSignal`, description: () => item.value?.summary || '' })
const { data: reports } = await useAsyncData(() => `${props.community}-group-${item.value?.group?.factId}`, async () => {
  if (!item.value?.group?.factId) return null
  return api<{ reports: { id: string; title: string; source: { name: string }; originalUrl: string }[] }>(`${apiBase.value}/engine/groups/${item.value.group.factId}/reports`)
})
</script>

<template>
  <div class="mx-auto max-w-[56rem] space-y-5">
    <BackButton :fallback="routeBase" :label="`返回${copy.title}`" />
    <div v-if="error" class="panel p-6"><p class="text-ink">这条报道暂不可用，可能已撤稿。</p><button class="mt-4 text-sm text-brand-ink" @click="refresh()">重新加载</button></div>
    <article v-else-if="item" class="panel overflow-hidden">
      <div class="sd-detail-body">
        <p class="mb-3 text-[13px] tabular-nums text-muted">{{ item.selected ? '编辑精选' : copy.title }} · {{ item.source.name }} · {{ item.publishedAt ? fmtTime(item.publishedAt) : '来源时间未知' }}</p>
        <h1 class="sd-detail-title" :class="hangClass(item.title)">{{ item.title }}</h1>
        <p v-if="item.originalTitle && item.originalTitle !== item.title" class="mt-3 text-sm text-muted">{{ item.originalTitle }}</p>
        <p v-if="item.summary" class="mt-5 max-w-[46rem] whitespace-pre-line text-[17px] leading-[1.8] text-ink-2">{{ item.summary }}</p>
        <p v-if="item.reason" class="mt-4 max-w-[46rem] border-l-2 border-accent pl-4 text-sm leading-7 text-ink-2">精选理由：{{ item.reason }}</p>
        <div class="my-6 flex flex-wrap gap-4 border-y border-line py-3 text-sm">
          <a v-if="item.links.original" :href="item.links.original" target="_blank" rel="noopener noreferrer" class="link font-medium">查看来源原文 ↗</a>
          <button v-if="item.hasTranslation" class="sd-press text-ink-2 hover:text-ink" @click="original = !original">{{ original ? '阅读中文' : '阅读原文' }}</button>
          <NuxtLink v-if="item.story" :to="`${routeBase}/stories/${item.story.publicId}`" class="link font-medium">事件进展 →</NuxtLink>
        </div>
        <p v-if="item.readingMode === 'summary-only'" class="text-sm text-muted">本站展示摘要，完整内容请阅读来源原文。</p>
        <div v-if="item.body?.zh || item.body?.original" class="news-article max-w-[46rem] text-[17px] leading-[1.8] text-ink-2" v-html="item.body.zh || item.body.original" />
        <p v-if="item.body && !item.body.complete" class="mt-4 text-xs text-muted">正文尚未完整，详细内容以来源原文为准。</p>
      </div>
    </article>
    <section v-if="reports?.reports?.length" class="panel p-5 sm:p-6">
      <h2 class="sd-detail-h2">同一事实的其他报道</h2>
      <ul class="mt-3 divide-y divide-line-soft"><li v-for="report in reports.reports" :key="report.id" class="py-2.5 first:pt-0 last:pb-0"><NuxtLink :to="`${routeBase}/items/${report.id}`" class="text-[15px] text-ink-2 hover:text-brand-ink">{{ report.title }} <span class="text-xs text-muted">· {{ report.source.name }}</span></NuxtLink></li></ul>
    </section>
    <p class="wall-surface w-fit text-xs text-muted">整理并保留来源；精选代表编辑判断。</p>
  </div>
</template>

<style scoped>
.news-article :deep(p), .news-article :deep(ul), .news-article :deep(ol) { margin: 1em 0; }
.news-article :deep(a) { color: var(--sd-brand-ink); text-decoration: underline; }
.news-article :deep(img), .news-article :deep(video) { max-width: 100%; border-radius: 12px; }
.news-article :deep(pre) { overflow-x: auto; padding: 1rem; background: var(--sd-chip); border-radius: 8px; }
.news-article :deep(h2), .news-article :deep(h3) { margin: 1.5em 0 .5em; font-weight: 700; color: var(--sd-ink); }
</style>
