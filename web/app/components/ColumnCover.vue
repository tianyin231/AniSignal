<script setup lang="ts">
import { CalendarDays, FileText, Play, Radio } from 'lucide-vue-next'
import { columnPeriod, type ColumnEntry, type ColumnHighlight } from '~/utils/columns'
import { EDITION_HIGHLIGHTS, EDITION_STATUS } from '~/utils/lexicon'
import { fmtTime } from '~/utils/admin-types'
import { cleanPlatformTitle } from '~/utils/text'

const props = defineProps<{ entry: ColumnEntry, game: string, highlights: ColumnHighlight[] }>()
const { mediaMode } = useSiteConfig()
const icons = { trailer: Play, preview: Radio, update: FileText, events: CalendarDays }
const skipped = ref(new Set<string>())
const candidates = computed(() => (props.entry.covers || []).filter(c =>
  !skipped.value.has(c.cover) && mediaMode(c.platform, 'image') === 'show'))
const cover = computed(() => candidates.value[0])

function skipCover() {
  if (cover.value) skipped.value.add(cover.value.cover)
}
function checkAspect(image: HTMLImageElement) {
  if (image.naturalHeight > image.naturalWidth && candidates.value.length > 1) skipCover()
}
</script>

<template>
  <section class="panel overflow-hidden" aria-labelledby="column-title">
    <header class="relative isolate flex flex-col justify-center"
      :class="{ 'sm:min-h-[240px] lg:min-h-[clamp(280px,25vw,344px)]': cover }">
      <ColumnImage
        v-if="cover" :key="cover.cover" :src="cover.cover" :platform="cover.platform" hero
        class="edition-art aspect-video w-full sm:absolute sm:inset-y-0 sm:right-0 sm:h-full sm:w-[55%]"
        @loaded="checkAspect" @failed="skipCover"
      />
      <div v-else class="edition-glow pointer-events-none absolute inset-0 -z-10" aria-hidden="true" />
      <div class="relative px-5 py-6 sm:px-7 lg:px-10 lg:py-8" :class="cover ? '-mt-8 sm:mt-0 sm:w-[52%]' : 'sm:w-2/3'">
        <p class="flex items-center gap-3 text-sm font-semibold text-accent-ink">
          {{ game }}<span v-if="entry.subtitle" class="num border-l border-accent/40 pl-3">{{ entry.name }} 版本</span>
        </p>
        <h1 id="column-title" class="my-3 text-2xl leading-tight font-bold text-balance text-ink [overflow-wrap:anywhere] sm:text-3xl lg:text-4xl">
          {{ entry.subtitle ? cleanPlatformTitle(entry.subtitle) : entry.name + ' 版本' }}
        </h1>
        <p class="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-[13px] tabular-nums text-ink-2">
          <span v-if="entry.status" class="inline-flex items-center gap-1.5 whitespace-nowrap font-semibold text-accent-ink">
            <span class="size-1.5 rounded-full bg-current" />{{ EDITION_STATUS[entry.status] }}
          </span>
          <span class="whitespace-nowrap">{{ columnPeriod(entry) }}</span>
        </p>
        <dl class="mt-5 flex flex-wrap items-baseline gap-x-6 gap-y-1 text-xs text-ink-2">
          <div class="flex items-baseline gap-2"><dt>官方</dt><dd class="num text-lg font-bold text-ink">{{ entry.official }}</dd></div>
          <div v-if="entry.activity_count" class="flex items-baseline gap-2"><dt>活动与卡池</dt><dd class="num text-lg font-bold text-ink">{{ entry.activity_count }}</dd></div>
          <div v-if="entry.revision_count" class="flex items-baseline gap-2"><dt>原文修订</dt><dd class="num text-lg font-bold text-ink">{{ entry.revision_count }}</dd></div>
        </dl>
      </div>
    </header>
    <nav v-if="highlights.length" aria-label="重点公告" class="grid gap-2 border-t border-line-soft p-3"
      :class="{ 'sm:grid-cols-2': highlights.length === 2, 'sm:grid-cols-3': highlights.length === 3, 'sm:grid-cols-2 xl:grid-cols-4': highlights.length === 4 }">
      <NuxtLink v-for="post in highlights" :key="post.id" :to="'/contents/' + post.id"
        class="group flex min-w-0 items-center gap-3 rounded-xl bg-chip/55 p-2.5 transition-colors hover:bg-accent-soft sm:max-lg:flex-col sm:max-lg:items-start">
        <ColumnImage :src="post.cover" :platform="post.cover_platform" class="w-20 sm:max-lg:w-full lg:w-24">
          <span class="grid aspect-video w-20 shrink-0 place-items-center rounded-lg bg-accent-soft text-accent-ink sm:max-lg:w-full lg:w-24">
            <component :is="icons[post.kind]" :size="22" aria-hidden="true" />
          </span>
        </ColumnImage>
        <div class="min-w-0">
          <p class="flex flex-wrap items-center gap-x-2 text-xs">
            <strong class="whitespace-nowrap text-accent-ink">{{ EDITION_HIGHLIGHTS[post.kind] }}</strong>
            <time class="whitespace-nowrap tabular-nums text-muted">{{ fmtTime(post.at).slice(5) }}</time>
          </p>
          <p class="mt-1 line-clamp-2 text-sm font-semibold text-ink [overflow-wrap:anywhere] group-hover:text-brand-ink">{{ cleanPlatformTitle(post.title) }}</p>
        </div>
      </NuxtLink>
    </nav>
  </section>
</template>

<style scoped>
.edition-glow {
  background: radial-gradient(ellipse at 85% 35%, color-mix(in srgb, var(--sd-accent) 12%, transparent), transparent 65%);
}
.edition-art {
  mask-image: linear-gradient(to bottom, var(--sd-ink) 62%, transparent);
}
@media (min-width: 40rem) {
  .edition-art {
    mask-image: linear-gradient(to bottom, var(--sd-ink) 88%, color-mix(in srgb, var(--sd-ink) 28%, transparent)),
      linear-gradient(to right, transparent, color-mix(in srgb, var(--sd-ink) 55%, transparent) 22%, var(--sd-ink) 46%);
    mask-composite: intersect;
  }
}
</style>
