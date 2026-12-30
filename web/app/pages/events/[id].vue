<script setup lang="ts">
import { ChevronRight, Package, ShieldCheck } from 'lucide-vue-next'
import { hangClass, sameHeadline } from '~/utils/text'
import type { ApiEvent, ApiEventBrief, ContentDetail } from '~/composables/usePublicApi'
import { toAppEvent } from '~/utils/public-utils'
import { regionMeta } from '~/utils/data'
import { communityClasses, communityMeta } from '~/composables/useGameSection'

const route = useRoute()
const { api } = usePublicApi()
const { data: loaded, error } = await useAsyncData(() => `event-${route.params.id}`, async (_app, { signal }) => {
  const event = await api<ApiEvent>(`/api/events/${route.params.id}`, { signal })
  // 事件本身没有图片：借用主证据（官方优先）那条内容的封面作题图，取不到就不显示
  const lead = event.sources.find(s => s.content_id && s.identity === 'official') ?? event.sources.find(s => s.content_id)
  const content = lead?.content_id ? await api<ContentDetail>(`/api/contents/${lead.content_id}`, { signal }).catch(() => null) : null
  return { event, cover: content?.media?.[0] ? { src: content.media[0], platform: content.platform, contentId: content.id } : null }
})
const raw = computed(() => loaded.value?.event)
if (error.value) throw createError({ statusCode: error.value.statusCode || 503, message: error.value.statusCode === 404 ? '事件不存在' : '事件暂时加载失败，请稍后重试', fatal: true })
if (!raw.value)
  throw createError({ statusCode: 404, message: '事件不存在', fatal: true })

const event = computed(() => toAppEvent(raw.value!))
// 顶栏高亮事件所属分区，而不是上次浏览的分区
usePageCommunity(() => raw.value?.community)
const detail = computed(() => raw.value!)
const community = computed(() => communityMeta(detail.value.community))
const { mediaMode } = useSiteConfig()
const cover = computed(() => {
  const hit = loaded.value?.cover
  return hit && mediaMode(hit.platform, 'image') === 'show' ? hit : null
})
const openWithCover = useCoverMorph()

// 结论与标题说的是同一句话时不再重复一遍
const lead = computed(() => {
  const text = (detail.value.summary || event.value.conclusion || '').trim()
  return sameHeadline(text, event.value.title) ? '' : text
})
// 页头与证据链已展示实时类目、首见时间、证据数与来源平台，过滤掉 facts 里可能过期的重复元信息
const META_FACT_LABELS = new Set(['类目', '首见时间', '证据数', '来源平台'])
const facts = computed(() => (detail.value.facts ?? []).filter(fact => fact?.value && !META_FACT_LABELS.has(fact.label)))
const confidenceTone = computed(() => ({ 高: 'text-ok', 中: 'text-brand-ink', 低: 'text-warn' })[event.value.confidence])

const evidenceView = ref<'timeline' | 'table'>('timeline')
const EVIDENCE_VIEWS: { key: 'timeline' | 'table', label: string }[] = [{ key: 'timeline', label: '时间线' }, { key: 'table', label: '表格' }]

// 右栏：同分区的其他事件；不够看时再补同分区内容
const { data: siblings } = await useLazyAsyncData(
  () => `event-siblings-${detail.value.community ?? 'all'}`,
  async (_app, { signal }) => {
    const list = await api<{ items: ApiEventBrief[] }>('/api/events', { query: { community: detail.value.community ?? 'all', limit: 6 }, signal })
    return list.items.map(({ id, title, community, latest_evidence_at, first_seen_at, sources }) => ({ id, title, community, latest_evidence_at, first_seen_at, sources: sources.map(s => ({ platform: s.platform })) }))
  },
)
const others = computed(() => (siblings.value ?? []).filter(item => item.id !== detail.value.id))

useSeoMeta({
  title: () => `${event.value.title} · 事件`,
  description: () => (detail.value.summary || event.value.conclusion || '').replace(/\s+/g, ' ').slice(0, 120) || undefined,
})
</script>

<template>
  <div v-if="event" class="space-y-3 md:space-y-4">
    <BackButton fallback="/events" label="返回事件库" />

    <div class="sd-detail">
      <article class="panel overflow-hidden">
        <div class="sd-detail-body">
          <header>
            <div class="flex flex-wrap items-center gap-2 text-xs">
              <span v-if="community" class="inline-flex items-center gap-1.5 text-[13px] font-semibold text-ink-2">
                <span class="size-2 rounded-full" :class="communityClasses(community.color).dot" aria-hidden="true" />{{ community.label }}
              </span>
              <IdentityBadge :identity="event.identity" />
              <span class="chip bg-chip text-ink-2">{{ event.category }}</span>
              <span v-if="event.important" class="chip bg-hot/10 font-semibold text-hot">重要</span>
              <span v-if="event.statusChange" class="chip bg-brand-soft font-semibold text-brand-ink">{{ event.statusChange }}</span>
            </div>
            <h1 class="sd-detail-title mt-3" :class="hangClass(event.title)">{{ event.title }}</h1>
            <p class="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1.5 text-[13px] text-muted">
              <span class="inline-flex items-center gap-1 font-semibold" :class="confidenceTone" :title="detail.confidence_reason || undefined">
                <ShieldCheck :size="15" aria-hidden="true" />可信度{{ event.confidence }}
              </span>
              <span><span class="num font-semibold text-ink-2">{{ event.evidenceCount }}</span> 条证据</span>
              <span v-if="event.regions.length">{{ event.regions.map(region => regionMeta[region]).join(' / ') }}</span>
              <span class="whitespace-nowrap tabular-nums">{{ event.updatedAt }} 更新</span>
            </p>
          </header>

          <NuxtLink
            v-if="cover"
            :to="`/contents/${cover.contentId}`"
            aria-label="查看主证据原文"
            class="sd-press group mt-5 block overflow-hidden rounded-xl empty:hidden"
            @click.capture="openWithCover($event, String(cover.contentId))"
          >
            <DetailHero :src="cover.src" wide />
          </NuxtLink>

          <h2 class="sr-only">当前结论</h2>
          <p v-if="lead" class="mt-6 max-w-[46rem] text-[17px] font-medium leading-[1.75] text-ink sm:text-[19px]">{{ lead }}</p>

          <dl v-if="facts.length" class="mt-6 grid grid-cols-2 gap-x-6 gap-y-4 border-y border-line-soft py-5 sm:grid-cols-3 xl:grid-cols-4">
            <div v-for="fact in facts" :key="fact.label" class="min-w-0">
              <dt class="text-[13px] text-muted">{{ fact.label }}</dt>
              <dd class="mt-0.5 text-[17px] font-semibold leading-snug text-ink [overflow-wrap:anywhere]">{{ fact.value }}</dd>
            </div>
          </dl>

          <section class="mt-8" aria-labelledby="evidence-title">
            <div class="flex min-h-[38px] items-center justify-between gap-3">
              <h2 id="evidence-title" class="sd-detail-h2">证据链</h2>
              <SegTabs v-if="detail.sources.length > 1" v-model="evidenceView" :options="EVIDENCE_VIEWS" label="证据链视图" />
            </div>
            <EvidenceList v-if="evidenceView === 'timeline'" class="mt-2" :sources="detail.sources" />
            <SourceTable v-else class="mt-2" :sources="event.sources" />
            <p class="mt-3 text-[13px] tabular-nums text-muted">首次发现 {{ event.firstSeenAt }}</p>
          </section>

          <section v-if="detail.conflicts?.length" class="mt-8 rounded-xl bg-warn/8 p-4 sm:p-5">
            <h2 class="text-[17px] font-bold text-warn">冲突证据</h2>
            <EvidenceList class="-mb-2 mt-1" :sources="detail.conflicts" conflict />
          </section>

          <section v-if="event.corrections?.length" class="mt-8" aria-labelledby="corrections-title">
            <h2 id="corrections-title" class="sd-detail-h2">更新记录</h2>
            <ol class="mt-2 divide-y divide-line-soft">
              <li v-for="(item, index) in event.corrections" :key="index" class="py-3 sm:grid sm:grid-cols-[140px_minmax(0,1fr)] sm:gap-4">
                <span class="text-[13px] tabular-nums text-muted sm:pt-0.5">{{ item.at }}</span>
                <p class="mt-0.5 text-[15px] leading-relaxed text-ink-2 sm:mt-0">{{ item.note }}</p>
              </li>
            </ol>
          </section>
        </div>
      </article>

      <aside class="space-y-4 lg:sticky lg:top-[88px]">
        <NuxtLink
          v-if="detail.product_slug"
          :to="{ path: `/products/${detail.product_slug}`, query: { community: detail.community } }"
          class="panel sd-press group flex items-center gap-3 px-4 py-3.5 md:px-5"
        >
          <span class="grid size-10 shrink-0 place-items-center rounded-xl bg-brand-soft text-brand-ink"><Package :size="19" aria-hidden="true" /></span>
          <span class="min-w-0 flex-1 text-[15px] font-semibold text-ink group-hover:text-brand-ink">关联商品进展</span>
          <ChevronRight :size="17" class="shrink-0 text-faint transition-transform group-hover:translate-x-0.5" aria-hidden="true" />
        </NuxtLink>
        <EventsCard :events="others" :title="community ? `更多${community.label}事件` : '更多事件'" :more-to="{ path: '/events', query: { community: detail.community } }" />
        <ReadNext v-if="detail.community && others.length < 4" :community="detail.community" :exclude="detail.sources.map(s => s.content_id ?? 0)" :limit="4" />
        <SubscribeCta />
      </aside>
    </div>
  </div>
</template>
