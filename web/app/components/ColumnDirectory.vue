<script setup lang="ts">
import { ChevronDown, Globe, Library, Rss, Search } from 'lucide-vue-next'
import { communityMeta } from '~/composables/useGameSection'
import type { ColumnEntry } from '~/utils/columns'
import { platformLabel } from '~/utils/lexicon'

const props = defineProps<{ columns: ColumnEntry[], current: ColumnEntry, scope: string }>()
const open = ref(false)
const search = ref('')
const version = computed(() => props.columns.find(c => c.kind === 'version'))
const sources = computed(() => props.columns.filter(c => c.kind === 'source'))
const options = computed(() => {
  const query = search.value.trim().toLowerCase()
  return sources.value.filter(c => !query || [
    c.name, communityMeta(c.community)?.label, platformLabel(c.platform || ''),
  ].some(value => value?.toLowerCase().includes(query)))
})
const to = (c: ColumnEntry) => ({ path: '/columns', query: { community: props.scope, column: c.key } })
</script>

<template>
  <aside class="panel min-w-0 overflow-hidden lg:sticky lg:top-20" aria-label="来源目录" @keydown.esc="open = false">
    <div class="flex items-center gap-2 px-3 py-2 lg:px-5 lg:pt-5 lg:pb-4">
      <Library class="shrink-0 text-muted" :size="17" aria-hidden="true" />
      <h2 class="whitespace-nowrap text-sm font-bold text-ink">
        来源专栏<span class="num ml-1.5 text-xs text-muted">{{ sources.length }}</span>
      </h2>
      <NuxtLink v-if="version" :to="to(version)" class="ml-auto whitespace-nowrap px-1 py-1 text-[13px] text-muted hover:text-brand-ink">版本专栏</NuxtLink>
      <button
        type="button" class="ml-auto flex h-8 shrink-0 items-center gap-1 rounded-lg bg-chip px-2 text-xs font-semibold text-ink-2 lg:hidden"
        :aria-expanded="open" aria-controls="column-choices" @click="open = !open"
      >
        {{ open ? '收起' : '目录' }}<ChevronDown :size="14" :class="{ 'rotate-180': open }" aria-hidden="true" />
      </button>
    </div>
    <div id="column-choices" :class="open ? 'block' : 'hidden lg:block'">
      <div v-if="sources.length > 4" class="relative mx-3 mb-2">
        <Search :size="15" class="absolute top-1/2 left-3 -translate-y-1/2 text-muted" aria-hidden="true" />
        <input v-model="search" type="search" aria-label="搜索来源" class="input h-9 w-full pl-9 text-[13px]" placeholder="搜索分区或来源">
      </div>
      <nav aria-label="选择来源" class="max-h-[48dvh] overflow-y-auto px-2 pb-2 lg:max-h-[calc(100dvh-14rem)]">
        <NuxtLink
          v-for="column in options" :key="column.key" :to="to(column)"
          class="flex items-center gap-3 rounded-[10px] px-3 py-3.5 transition-colors"
          :class="current.key === column.key ? 'bg-accent-soft text-accent-ink' : 'text-ink-2 hover:bg-chip'"
          :aria-current="current.key === column.key ? 'page' : undefined" @click="open = false"
        >
          <GitHubMark v-if="column.platform === 'github'" class="size-[18px] shrink-0" aria-hidden="true" />
          <component :is="column.platform === 'rss' ? Rss : Globe" v-else :size="18" class="shrink-0" aria-hidden="true" />
          <span class="min-w-0 flex-1">
            <span class="block truncate text-sm font-semibold" :title="column.name">{{ column.name }}</span>
            <span class="mt-1 block truncate text-xs text-muted">
              {{ platformLabel(column.platform || '') }}<span v-if="scope === 'all'"> · {{ communityMeta(column.community)?.label }}</span>
            </span>
          </span>
          <span class="num shrink-0 text-[13px]">{{ column.count }}<span class="sr-only"> 条</span></span>
        </NuxtLink>
        <p v-if="!options.length" class="px-3 py-6 text-center text-sm text-muted" role="status">没有匹配的来源</p>
      </nav>
    </div>
  </aside>
</template>
