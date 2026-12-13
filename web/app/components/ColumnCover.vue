<script setup lang="ts">
import { editionDates, type ColumnEntry, type ColumnHighlight } from '~/utils/columns'
import { EDITION_HIGHLIGHTS, EDITION_STATUS } from '~/utils/lexicon'
import { fmtTime } from '~/utils/admin-types'
import { cleanPlatformTitle } from '~/utils/text'

const props = defineProps<{ entry: ColumnEntry, game: string, highlights: ColumnHighlight[] }>()
const { mediaMode } = useSiteConfig()
const failed = ref<string[]>([])
const cover = computed(() => props.entry.covers?.find(c => !failed.value.includes(c.cover) && mediaMode(c.platform, 'image') === 'show'))
</script>

<template>
  <header class="relative isolate flex flex-col items-center gap-4 overflow-hidden bg-linear-to-br from-accent-soft to-card p-4 sm:flex-row sm:p-6 lg:gap-8">
    <div class="min-w-0 w-full flex-1 sm:pl-3">
      <p class="flex flex-wrap items-center gap-2 text-sm font-semibold text-accent-ink">
        {{ game }}<span v-if="entry.subtitle">· {{ entry.name }} 版本</span>
        <span v-if="entry.status" class="whitespace-nowrap rounded-full bg-card px-2.5 py-1 text-xs">{{ EDITION_STATUS[entry.status] }}</span>
      </p>
      <h1 id="column-title" class="my-3 text-2xl leading-tight font-bold text-balance text-ink [overflow-wrap:anywhere] lg:text-4xl">
        {{ entry.subtitle ? cleanPlatformTitle(entry.subtitle) : entry.name + ' 版本' }}
      </h1>
      <p class="text-[13px] tabular-nums text-ink-2">官方发布 {{ editionDates(entry) }}</p>
      <p v-if="entry.launch_at && entry.end_at" class="mt-1 text-[13px] tabular-nums text-ink-2">
        预估周期 {{ fmtTime(entry.launch_at).slice(0, 10) }} – {{ fmtTime(entry.end_at).slice(0, 10) }}
      </p>
      <p class="mt-4 flex flex-wrap gap-x-5 gap-y-1 text-sm text-ink-2">
        <span>官方 <b class="num">{{ entry.official }}</b></span>
        <span v-if="entry.activity_count">活动与卡池 <b class="num">{{ entry.activity_count }}</b></span>
        <span v-if="entry.revision_count">原文修订 <b class="num">{{ entry.revision_count }}</b></span>
      </p>
    </div>
    <ColumnImage v-if="cover" :key="cover.cover" :src="cover.cover" :platform="cover.platform" hero class="w-full sm:w-[46%]" @failed="failed.push(cover.cover)" />
    <div v-else class="pointer-events-none absolute inset-0 -z-10 opacity-20" aria-hidden="true"><ColumnLandscape /></div>
  </header>
  <nav v-if="highlights.length" aria-label="重点公告" class="grid gap-1 p-2 sm:grid-cols-2" :class="highlights.length === 4 ? 'xl:grid-cols-4' : highlights.length === 3 ? 'xl:grid-cols-3' : ''">
    <NuxtLink v-for="post in highlights" :key="post.id" :to="'/contents/' + post.id" class="group flex min-w-0 items-center gap-3 rounded-xl p-2 hover:bg-chip">
      <ColumnImage :src="post.cover" :platform="post.cover_platform" class="w-20 lg:w-24 xl:w-20" />
      <div class="min-w-0">
        <p class="flex flex-wrap items-center gap-x-2 text-xs">
          <strong class="whitespace-nowrap text-accent-ink">{{ EDITION_HIGHLIGHTS[post.kind] }}</strong>
          <time class="whitespace-nowrap tabular-nums text-muted">{{ fmtTime(post.at).slice(5) }}</time>
        </p>
        <p class="mt-1 line-clamp-2 text-sm font-semibold text-ink [overflow-wrap:anywhere] group-hover:text-brand-ink">{{ cleanPlatformTitle(post.title) }}</p>
      </div>
    </NuxtLink>
  </nav>
</template>
