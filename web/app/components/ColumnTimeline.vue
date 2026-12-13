<script setup lang="ts">
import { ArrowUpRight, GitCompareArrows } from 'lucide-vue-next'
import { columnDays, versionLabel, type ColumnItem } from '~/utils/columns'
import { revisionBadgeLabel } from '~/utils/content-diff'
import { platformLabel } from '~/utils/lexicon'
import { cleanPlatformTitle, isRedundantExcerpt } from '~/utils/text'

const props = defineProps<{ items: ColumnItem[], version: boolean }>()
const { mediaMode } = useSiteConfig()
const failed = ref(new Set<number>())
const days = computed(() => columnDays(props.items))
</script>

<template>
  <div class="divide-y divide-line-soft px-4 pb-1 sm:px-6">
    <section v-for="day in days" :key="day.date" class="py-1 sm:grid sm:grid-cols-[76px_minmax(0,1fr)] sm:gap-3 sm:py-2">
      <h3 class="num flex items-center gap-2 pt-3 text-[13px] font-semibold text-ink-2 sm:flex-col sm:items-start sm:gap-0 sm:pt-3.5">
        <time class="flex items-baseline sm:flex-col" :datetime="day.date.replaceAll('/', '-')">
          <span class="sm:order-last sm:text-xs sm:font-medium sm:text-muted">{{ day.date.slice(0, 4) }}<span class="sm:hidden">/</span></span>
          <span class="sm:text-lg sm:leading-6 sm:font-bold">{{ day.date.slice(5) }}</span>
        </time>
      </h3>
      <ol class="min-w-0">
        <li v-for="item in day.entries" :key="item.id" class="group relative flex items-start gap-3 py-3 sm:gap-5 sm:py-3.5">
          <span class="absolute top-6 -bottom-6 left-[3.5px] w-px bg-line group-last:hidden" aria-hidden="true" />
          <span class="relative mt-2 size-2 shrink-0 rounded-full ring-4 ring-card/65" :class="item.official || !version ? 'bg-accent' : 'border-2 border-muted bg-card'" aria-hidden="true" />
          <ColumnImage :src="item.cover" :platform="item.platform" class="mt-1 w-20 sm:w-32 xl:w-36" @failed="failed.add(item.id)" />
          <div class="min-w-0 flex-1">
            <NuxtLink :to="'/contents/' + item.id" class="line-clamp-3 text-[15px] leading-6 font-semibold text-ink hover:text-brand-ink sm:text-base" :title="cleanPlatformTitle(item.title)">
              <span
                v-if="version || item.tag_name" class="mr-2 inline-block max-w-full truncate rounded px-1.5 align-text-bottom text-xs leading-5 font-medium"
                :class="item.official || item.tag_name ? 'bg-accent-soft text-accent-ink' : 'bg-chip text-muted'"
              >{{ version ? versionLabel(item) : item.tag_name }}</span><span class="[overflow-wrap:anywhere]">{{ cleanPlatformTitle(item.title) }}</span>
            </NuxtLink>
            <p v-if="item.excerpt && (!item.cover || failed.has(item.id) || mediaMode(item.platform, 'image') !== 'show') && !isRedundantExcerpt(item.title, item.excerpt)"
              class="mt-1 line-clamp-2 text-[13px] leading-relaxed text-ink-2 [overflow-wrap:anywhere]">{{ item.excerpt }}</p>
            <div class="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs leading-5 text-muted">
              <time class="tabular-nums">{{ item.time }}</time>
              <span v-if="version" class="max-w-full truncate">
                {{ platformLabel(item.platform) }}<span v-if="item.source && item.source !== platformLabel(item.platform)" :class="{ 'hidden sm:inline': item.official }"> · {{ item.source }}</span>
              </span>
              <span v-if="item.metrics?.view" class="whitespace-nowrap">{{ item.metrics.view.toLocaleString('zh-CN') }} {{ item.content_type === 'video' ? '播放' : '浏览' }}</span>
              <span v-if="item.metrics?.like" class="whitespace-nowrap">{{ item.metrics.like.toLocaleString('zh-CN') }} 赞</span>
              <span v-if="item.metrics?.reply" class="whitespace-nowrap">{{ item.metrics.reply.toLocaleString('zh-CN') }} 评论</span>
              <NuxtLink v-if="item.revisions" :class="{ 'rounded bg-brand-soft px-1.5 font-semibold text-brand-ink': item.has_source_revision }" :to="'/contents/' + item.id + '#revisions'" class="link inline-flex items-center gap-1 whitespace-nowrap">
                <GitCompareArrows :size="13" aria-hidden="true" />{{ item.has_source_revision && item.official ? '官方原文修订' : revisionBadgeLabel(item.revisions, item.has_source_revision) }}
              </NuxtLink>
              <NuxtLink v-if="item.event_id" :title="item.event_summary || undefined" :to="'/events/' + item.event_id" class="link whitespace-nowrap">相关事件</NuxtLink>
              <a v-if="item.url" :href="item.url" target="_blank" rel="noopener noreferrer" class="ml-auto inline-flex items-center gap-0.5 whitespace-nowrap hover:text-brand-ink">
                原文<ArrowUpRight :size="13" aria-hidden="true" />
              </a>
            </div>
          </div>
        </li>
      </ol>
    </section>
  </div>
</template>
