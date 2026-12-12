<script setup lang="ts">
import { CalendarDays, FileText, Play, Radio } from 'lucide-vue-next'
import { channelThemeClass } from '~/composables/useGameSection'
import type { ColumnEntry, ColumnHighlight } from '~/utils/columns'
import { imageSrcset, imageUrl } from '~/utils/image'
import { cleanPlatformTitle } from '~/utils/text'

const props = defineProps<{ entry: ColumnEntry, game: string, highlights: ColumnHighlight[] }>()
const { mediaMode } = useSiteConfig()
const shortcuts = {
  update: { label: '更新公告', icon: FileText },
  preview: { label: '版本前瞻', icon: Radio },
  trailer: { label: '版本 PV', icon: Play },
  events: { label: '活动一览', icon: CalendarDays },
}
const failed = ref(false)
const cover = computed(() => {
  const pictures = props.highlights.filter(h => h.cover && mediaMode(h.platform, 'image') === 'show')
  return (pictures.find(h => h.kind === 'trailer') ?? pictures.find(h => h.kind === 'preview') ?? pictures[0])?.cover || undefined
})
watch(cover, () => { failed.value = false })
</script>

<template>
  <header class="dark relative isolate flex min-h-48 items-center overflow-hidden bg-card px-5 py-6 max-[375px]:px-3.5 sm:min-h-56 sm:px-9 sm:py-8 lg:min-h-60 lg:px-11" :class="channelThemeClass(entry.community)">
    <div class="pointer-events-none absolute inset-0 -z-10 overflow-hidden" aria-hidden="true">
      <img
        v-if="cover && !failed" :src="imageUrl(cover, 1280)" :srcset="imageSrcset(cover, [640, 960, 1280])"
        sizes="(min-width: 1280px) 860px, (min-width: 640px) 72vw, 100vw"
        alt="" referrerpolicy="no-referrer" fetchpriority="high" class="absolute inset-y-0 right-0 size-full object-cover object-center sm:w-[72%]"
        @error="failed = true"
      >
      <ColumnLandscape v-else />
      <div class="absolute inset-0 bg-linear-to-r from-card from-16% via-card/80 via-40% to-transparent to-75% max-sm:via-card/75 max-sm:via-56% max-sm:to-95%" />
      <div class="absolute inset-x-0 bottom-0 h-1/2 bg-linear-to-t from-canvas/70 to-transparent sm:hidden" />
    </div>
    <div class="min-w-0 flex-1">
      <h1 id="column-title" class="flex flex-col items-start font-bold text-ink [text-shadow:0_2px_12px_var(--sd-bg)]">
        <span class="flex max-w-[78%] items-center gap-3 text-sm leading-6 text-accent-ink sm:text-base">
          <span class="truncate">{{ game }}</span>
          <template v-if="entry.subtitle">
            <span class="h-3 w-px bg-accent-ink/50" aria-hidden="true" />
            <span class="whitespace-nowrap"><span class="num text-lg sm:text-xl">{{ entry.name }}</span> 版本</span>
          </template>
        </span>
        <span
          class="mt-2 max-w-[83%] text-balance leading-tight tracking-wide [overflow-wrap:anywhere] sm:max-w-[66%]"
          :class="(entry.subtitle?.length || entry.name.length) > 12 ? 'text-[22px] sm:text-[32px]' : 'text-[27px] max-[360px]:text-2xl sm:text-[38px] lg:text-[44px]'"
        >
          <template v-if="entry.subtitle">{{ cleanPlatformTitle(entry.subtitle) }}</template>
          <template v-else><span class="num">{{ entry.name }}</span> 版本</template>
        </span>
      </h1>
      <nav v-if="highlights.length" aria-label="重点公告" class="mt-6 flex flex-wrap items-center gap-2 max-[360px]:gap-1.5 sm:mt-7 sm:gap-3">
        <NuxtLink
          v-for="(post, index) in highlights" :key="post.id" :to="'/contents/' + post.id"
          :title="cleanPlatformTitle(post.title)" :aria-label="shortcuts[post.kind].label + '，' + cleanPlatformTitle(post.title)"
          class="inline-flex h-9 items-center justify-center gap-1.5 whitespace-nowrap rounded-[9px] px-2.5 text-xs font-semibold transition-colors max-[375px]:gap-1 max-[375px]:px-1.5 sm:h-10 sm:gap-2 sm:px-4 sm:text-sm"
          :class="!index ? 'bg-accent-ink text-canvas hover:bg-ink' : 'border border-ink/20 bg-chip/80 text-ink backdrop-blur-sm hover:bg-line'"
        >
          <component :is="shortcuts[post.kind].icon" :size="15" aria-hidden="true" />{{ shortcuts[post.kind].label }}
        </NuxtLink>
      </nav>
    </div>
  </header>
</template>
