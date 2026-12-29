<script setup lang="ts">
import { ArrowUpRight, BadgeCheck, GitCompareArrows } from 'lucide-vue-next'
import type { ApiEvent } from '~/composables/usePublicApi'
import { fmtTime } from '~/utils/admin-types'
import { revisionBadgeLabel } from '~/utils/content-diff'
import { platformMeta, type Platform } from '~/utils/data'
import { hangClass } from '~/utils/text'

// 证据时间线：谁、在哪个平台、什么时候说的排在前面，标题其次；按发布先后排列，时间未知的放最后
const props = defineProps<{ sources: ApiEvent['sources'], conflict?: boolean }>()

const rows = computed(() => [...props.sources]
  .sort((a, b) => (a.published_at ?? '9').localeCompare(b.published_at ?? '9'))
  .map((source, index) => {
    const [date = '', time = ''] = source.published_at ? fmtTime(source.published_at).split(' ') : []
    return {
      ...source,
      key: `${source.content_id}-${index}`,
      date: date.slice(5) || '时间未知',
      time,
      platformLabel: platformMeta[source.platform as Platform]?.label ?? source.platform,
      official: source.identity === 'official',
      revision: source.content_id ? revisionBadgeLabel(source.revision_count, source.has_source_revision) : '',
    }
  }))
</script>

<template>
  <ol>
    <li
      v-for="(source, index) in rows"
      :key="source.key"
      class="group relative grid grid-cols-[12px_minmax(0,1fr)_auto] gap-x-3 sm:grid-cols-[48px_12px_minmax(0,1fr)_auto] sm:gap-x-4"
    >
      <p class="hidden pt-3 text-[13px] leading-snug tabular-nums text-muted sm:block">
        <span class="block font-semibold text-ink-2">{{ source.date }}</span>{{ source.time }}
      </p>
      <!-- 轴线首尾只画到圆点，不多伸一截 -->
      <span class="relative" aria-hidden="true">
        <span v-if="rows.length > 1" class="absolute left-1/2 w-px -translate-x-1/2 bg-line" :class="[index ? 'top-0' : 'top-5', index === rows.length - 1 ? 'h-5' : 'bottom-0']" />
        <span class="absolute left-1/2 top-[18px] size-2.5 -translate-x-1/2 rounded-full" :class="conflict ? 'bg-warn' : source.official ? 'bg-brand' : 'bg-faint'" />
      </span>
      <div class="min-w-0 py-3" :class="{ 'border-t border-line-soft': index }">
        <p class="flex flex-wrap items-center gap-x-1.5 text-[13px] text-muted">
          <span v-if="source.account" class="inline-flex items-center gap-1.5 text-[15px] font-semibold text-ink">
            {{ source.account }}<BadgeCheck v-if="source.official" :size="15" class="shrink-0 text-brand" aria-label="官方" role="img" />
          </span>
          <span class="whitespace-nowrap tabular-nums"><span :class="{ 'text-[15px] font-semibold text-ink': !source.account }">{{ source.platformLabel }}</span><span class="sm:hidden"> · {{ source.date }} {{ source.time }}</span></span>
        </p>
        <NuxtLink v-if="source.content_id" :to="`/contents/${source.content_id}`" class="mt-0.5 block text-[15px] leading-relaxed text-ink-2 transition-colors after:absolute after:inset-0 group-hover:text-brand-ink" :class="hangClass(source.title)">{{ source.title || '查看站内详情' }}</NuxtLink>
        <p v-else-if="source.title" class="mt-0.5 text-[15px] leading-relaxed text-ink-2" :class="hangClass(source.title)">{{ source.title }}</p>
        <NuxtLink
          v-if="source.revision"
          :to="`/contents/${source.content_id}#revisions`"
          class="chip relative z-10 mt-1.5 inline-flex items-center gap-1 font-semibold transition-colors"
          :class="source.has_source_revision ? 'bg-warn/10 text-warn hover:bg-warn/20' : 'bg-chip text-ink-2 hover:bg-line'"
        >
          <GitCompareArrows :size="12" aria-hidden="true" />{{ source.revision }}
        </NuxtLink>
      </div>
      <a v-if="source.url" :href="source.url" target="_blank" rel="noopener" :aria-label="`打开${source.platformLabel}原文`" title="打开原文" class="sd-press relative z-10 -mr-3 grid size-11 place-items-center self-center rounded-xl text-faint hover:bg-chip hover:text-brand-ink">
        <ArrowUpRight :size="18" aria-hidden="true" />
      </a>
    </li>
  </ol>
</template>
