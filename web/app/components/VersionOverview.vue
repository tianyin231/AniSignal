<script setup lang="ts">
import type { ColumnArchive, ColumnEntry } from '~/utils/columns'
import { columnPeriod } from '~/utils/columns'
import { EDITION_HIGHLIGHTS, EDITION_STATUS } from '~/utils/lexicon'
import { editionElapsedDays, editionProgress, validCode } from '~/utils/workbench'

const props = defineProps<{ game: string, now: number }>()
const { api } = usePublicApi()
const { data } = await useLazyAsyncData('overview-version-' + props.game,
  (_, { signal }) => api<ColumnArchive>('/api/columns', { signal, query: { community: props.game } }))
const current = computed(() => data.value?.columns.find(c => c.kind === 'version' && c.status === 'active' && c.key === data.value?.current))
const next = computed(() => data.value?.columns.find(c => c.kind === 'version' && c.status === 'upcoming' && !c.sparse))
const progress = computed(() => editionProgress(current.value?.launch_at, current.value?.end_at, props.now))
const elapsedDays = computed(() => (progress.value ? null : editionElapsedDays(current.value?.launch_at, props.now)))
const codes = computed(() => data.value?.codes.filter(c => validCode(c, props.now)).length)
const to = (entry: ColumnEntry, tab?: string) => ({ path: '/columns', query: { community: props.game, column: entry.key, tab } })
</script>

<template>
  <section v-if="current && data" class="panel mb-4 flex flex-wrap items-center justify-between gap-3 px-5 py-4" aria-label="当前版本">
    <div class="min-w-0">
      <NuxtLink :to="to(current)" class="font-bold text-ink hover:text-brand-ink">
        <span class="mr-2 text-accent-ink">{{ current.name }} 版本</span>{{ current.subtitle }} ›
      </NuxtLink>
      <div class="mt-2 flex flex-wrap items-center gap-2 text-xs text-muted">
        <template v-if="progress">
          <span class="h-1.5 w-20 overflow-hidden rounded-full bg-chip"><span class="block h-full bg-accent" :style="{ width: progress.percent + '%' }" /></span>
          {{ current.end_estimated === false ? '剩余' : '预计剩余' }} {{ progress.days }} 天
        </template>
        <span v-else-if="elapsedDays">已上线 {{ elapsedDays }} 天</span>
        <span v-else>{{ columnPeriod(current) }}</span>
        <NuxtLink v-if="next" :to="to(next)" class="text-brand-ink">{{ next.name }} {{ EDITION_STATUS.upcoming }}</NuxtLink>
      </div>
    </div>
    <nav class="flex flex-wrap gap-2 text-xs font-medium text-ink-2" aria-label="本版直达">
      <NuxtLink v-for="post in data.highlights" :key="post.id" :to="'/contents/' + post.id" class="rounded-lg bg-chip px-3 py-2 hover:text-brand-ink">{{ EDITION_HIGHLIGHTS[post.kind] }}</NuxtLink>
      <NuxtLink v-if="codes" :to="to(current, 'codes')" class="rounded-lg bg-brand-soft px-3 py-2 text-brand-ink">兑换码 {{ codes }}</NuxtLink>
    </nav>
  </section>
</template>
