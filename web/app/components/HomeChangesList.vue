<script setup lang="ts">
import { ChevronDown, Clock3, GitCompareArrows, PackageCheck } from 'lucide-vue-next'
import type { CalendarDto, HomeChanges } from '~/composables/usePublicApi'
import { communityMeta } from '~/composables/useGameSection'
import { fmtShort, homeChanges, relativeTime } from '~/utils/schedule'
import { cleanPlatformTitle } from '~/utils/text'

const props = defineProps<{
  calendar?: CalendarDto | null
  changes?: HomeChanges | null
  now: number
  showCommunity: boolean
}>()
const expanded = ref(false)
const items = computed(() => homeChanges(props.calendar, props.changes, props.now))
const visible = computed(() => expanded.value ? items.value : items.value.slice(0, 3))
</script>

<template>
  <section v-if="items.length" aria-labelledby="changes-heading" class="panel-bleed px-4 md:px-5 lg:flex lg:items-start lg:gap-6">
    <header class="flex shrink-0 items-center justify-between pt-3.5 lg:w-24 lg:flex-col lg:items-start lg:pb-3.5">
      <h2 id="changes-heading" class="text-base font-bold text-ink">近期变化</h2>
      <button
        v-if="items.length > 3" type="button" class="link inline-flex min-h-8 items-center gap-1 text-[13px]"
        aria-controls="home-change-items" :aria-expanded="expanded" @click="expanded = !expanded"
      >
        {{ expanded ? '收起' : `展开 ${items.length} 项` }}
        <ChevronDown :size="14" :class="{ 'rotate-180': expanded }" />
      </button>
    </header>
    <ul id="home-change-items" class="min-w-0 flex-1 divide-y divide-line-soft">
      <li v-for="item in visible" :key="item.to + item.title">
        <NuxtLink
          :to="item.to"
          class="group grid min-h-12 grid-cols-[1fr_auto] items-center gap-x-3 gap-y-1 py-2.5 text-sm sm:grid-cols-[auto_minmax(0,1fr)_auto_auto]"
        >
          <span class="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap text-xs font-semibold"
                :class="item.kind === 'deadline' ? 'text-hot' : item.kind === 'revision' ? 'text-brand-ink' : 'text-ink-2'">
            <Clock3 v-if="item.kind === 'deadline'" :size="15" />
            <GitCompareArrows v-else-if="item.kind === 'revision'" :size="15" />
            <PackageCheck v-else :size="15" />
            {{ item.label }}
          </span>
          <span class="col-span-2 flex min-w-0 items-center gap-2 sm:col-span-1">
            <span v-if="showCommunity && item.community" class="max-w-[32%] shrink-0 truncate text-xs text-muted">{{ communityMeta(item.community)?.label }}</span>
            <span class="truncate font-semibold text-ink group-hover:text-brand-ink" :title="item.title">{{ cleanPlatformTitle(item.title) }}</span>
          </span>
          <span class="col-start-2 row-start-1 max-w-[43vw] truncate text-right text-xs font-medium sm:col-start-auto sm:row-auto sm:max-w-48"
                :class="item.kind === 'deadline' ? 'text-hot' : 'text-ink-2'">{{ item.detail }}</span>
          <span class="hidden w-24 text-right text-xs tabular-nums text-muted sm:block" :title="fmtShort(item.at)">
            {{ item.kind === 'deadline' ? fmtShort(item.at) : relativeTime(item.at, now) }}
          </span>
        </NuxtLink>
      </li>
    </ul>
  </section>
</template>
