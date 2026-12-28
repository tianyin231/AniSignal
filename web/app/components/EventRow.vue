<script setup lang="ts">
import { BadgeCheck } from 'lucide-vue-next'
import { identityMeta, platformMeta, type AppEvent } from '~/utils/data'
import { communityClasses, communityMeta } from '~/composables/useGameSection'
import { compactTime } from '~/utils/schedule'
import { hangClass } from '~/utils/text'

const props = defineProps<{ event: AppEvent; showCommunity?: boolean }>()

const feedNow = useState('feed-now', () => Date.now())
const timeLabel = computed(() => compactTime(props.event.latestEvidenceAt, feedNow.value))
const identity = computed(() => identityMeta[props.event.identity])
const eventPlatforms = computed(() =>
  [...new Set(props.event.sources.map((s) => s.platform))].map((platform) => ({
    key: platform,
    ...(platformMeta[platform] ?? { label: platform, short: '?', badge: 'bg-slate-500' }),
  })),
)
const multiPlatform = computed(() => eventPlatforms.value.length > 1)
// 聚合视角：事件行标注所属分区
const community = computed(() => {
  if (!props.showCommunity) return null
  const meta = communityMeta(props.event.community)
  return meta ? { label: meta.label, dot: communityClasses(meta.color).dot } : null
})
// 来源账号去重；过多时折叠计数，详情页可见全部
const sourceNames = computed(() => {
  const names = [...new Set(props.event.sources.map((s) => s.account).filter(Boolean))]
  if (names.length === 0) return ''
  if (names.length <= 2) return names.join('、')
  return `${names.slice(0, 2).join('、')} 等 ${names.length} 个来源`
})
</script>

<template>
  <NuxtLink
    :to="`/events/${event.id}`"
    class="sd-feed-row group block border-b border-line-soft px-4 py-4 transition-colors last:border-b-0 hover:bg-line-soft/70 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-brand sm:px-5 sm:py-[18px]"
  >
    <p class="flex min-w-0 items-center gap-1.5 text-[13px] leading-5 text-muted">
      <span v-if="community" class="inline-flex shrink-0 items-center gap-1.5 font-semibold text-ink-2">
        <span class="size-[7px] rounded-full" :class="community.dot" aria-hidden="true" /><template v-if="!sourceNames.includes(community.label)">{{ community.label }}</template>
      </span>
      <span v-if="sourceNames" class="inline-flex min-w-0 items-center gap-1">
        <span class="truncate">{{ sourceNames }}</span>
        <BadgeCheck v-if="event.identity === 'official'" :size="14" class="shrink-0 text-brand" aria-label="官方" role="img" />
      </span>
      <span v-if="event.identity !== 'official'" class="shrink-0 font-medium" :class="identity.text">{{ identity.label }}</span>
      <span v-if="!multiPlatform && eventPlatforms[0]" class="shrink-0 text-faint before:mr-1.5 before:content-['·'] max-sm:hidden">{{ eventPlatforms[0].label }}</span>
      <time class="shrink-0 whitespace-nowrap tabular-nums text-faint before:mr-1.5 before:content-['·']" :title="`首次出现 ${event.firstSeenAt}`">{{ timeLabel }}</time>
    </p>
    <h2 class="mt-1 text-pretty text-[17px] font-semibold leading-[1.4] text-ink transition-colors group-hover:text-brand-ink" :class="hangClass(event.title)">
      {{ event.title?.trim() || '未命名事件' }}
    </h2>
    <p class="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px] text-muted empty:hidden">
      <span v-if="multiPlatform" class="inline-flex items-center gap-1.5">
        <span class="flex -space-x-1" aria-hidden="true">
          <span
            v-for="platform in eventPlatforms"
            :key="platform.key"
            class="grid size-[18px] place-items-center rounded-full text-[8px] font-bold text-white ring-2 ring-card"
            :class="platform.badge"
          >{{ platform.short }}</span>
        </span>
        {{ eventPlatforms.map(p => p.label).join('、') }}
      </span>
      <span v-if="multiPlatform" class="rounded-lg bg-brand-soft px-1.5 py-0.5 text-xs font-semibold text-brand-ink">跨平台</span>
      <span v-if="event.important" class="rounded-lg bg-hot/10 px-1.5 py-0.5 text-xs font-semibold text-hot">重要</span>
      <span v-if="event.statusChange" class="font-semibold text-brand-ink">变化：{{ event.statusChange }}</span>
      <span v-if="event.corrections?.length" class="font-semibold text-amber-700 dark:text-amber-300">有更新记录</span>
    </p>
  </NuxtLink>
</template>
