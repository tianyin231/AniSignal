<script setup lang="ts">
import { communityMeta } from '~/composables/useGameSection'
import { fmtTime } from '~/utils/admin-types'
import { newsChannelCopy } from '~/utils/lexicon'

interface Source { id?: string; name: string; platform: string; status: string; last_success_at: string | null; interval_minutes: number }

const props = defineProps<{ community: string }>()
const meta = computed(() => communityMeta(props.community))
const copy = computed(() => newsChannelCopy(props.community, meta.value?.label || props.community))
const apiBase = computed(() => (props.community === 'ai' ? '/api/ai-news' : `/api/news/${props.community}`))
const routeBase = computed(() => `/${props.community}`)

const { api } = usePublicApi()
const { data, error, refresh } = await useAsyncData(
  () => `${props.community}-public-sources`,
  (_app, { signal }) => api<{ sources: Source[] }>(`${apiBase.value}/sources`, { signal }),
)
const rss = computed(() => data.value?.sources.filter(s => s.platform === 'rss') || [])
const platforms = computed(() => data.value?.sources.filter(s => s.platform !== 'rss') || [])
const labels: Record<string, string> = { active: '正常', delayed: '更新延迟', pending: '等待首轮' }
usePageCommunity(() => props.community)
useSeoMeta({ title: () => `${copy.value.sourcesTitle} · AniSignal` })
</script>

<template>
  <div class="space-y-5">
    <BackButton :fallback="routeBase" :label="`返回${copy.title}`" />
    <PageHead :title="copy.sourcesTitle" :count="data?.sources?.length" />
    <p class="wall-surface -mt-2 max-w-3xl text-sm leading-7 text-muted">{{ copy.sourcesIntro }}</p>
    <p v-if="error" class="panel p-5 text-ink-2">来源暂不可用。<button class="ml-3 text-brand-ink" @click="refresh()">重新加载</button></p>
    <section v-for="group in [{ label: '新闻 RSS', items: rss }, { label: '平台与数据库来源', items: platforms }].filter(g => g.items.length)" :key="group.label" class="space-y-3">
      <h2 class="wall-surface w-fit text-[17px] font-bold text-ink">{{ group.label }} <span class="num ml-1 text-sm font-medium text-muted">{{ group.items.length }}</span></h2>
      <ul class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 3xl:grid-cols-4"><li v-for="(source, index) in group.items" :key="source.id || index" class="panel p-4"><div class="flex items-start justify-between gap-3"><h3 class="min-w-0 break-words text-[15px] font-semibold text-ink">{{ source.name }}</h3><span class="shrink-0 text-xs font-medium" :class="source.status === 'active' ? 'text-ok' : source.status === 'delayed' ? 'text-warn' : 'text-muted'">{{ labels[source.status] || source.status }}</span></div><p class="mt-2 text-[13px] text-muted">{{ source.last_success_at ? `最近成功：${fmtTime(source.last_success_at)}` : source.status === 'active' ? '近期已有资料入库' : '等待采集任务更新' }}</p><p v-if="source.platform === 'rss' || source.platform === 'vndb'" class="mt-1 text-xs text-faint">当前采集间隔 {{ source.interval_minutes }} 分钟</p></li></ul>
    </section>
    <p v-if="!error && !rss.length && !platforms.length" class="panel p-6 text-sm text-muted">当前尚未启用该分区的采集来源。</p>
  </div>
</template>
