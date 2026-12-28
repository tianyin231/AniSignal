<script setup lang="ts">
import { GitCompareArrows, PackageCheck } from 'lucide-vue-next'
import type { HomeChanges } from '~/composables/usePublicApi'
import { communityClasses, communityMeta } from '~/composables/useGameSection'
import { fmtShort, homeChanges, relativeTime } from '~/utils/schedule'
import { cleanPlatformTitle, hangClass } from '~/utils/text'

/** 近期变化：官方原文修订与周边履约进展。截止类提醒由「进行中」与「未来一周」呈现，不在此重复。 */
const props = defineProps<{ changes?: HomeChanges | null; now: number; showCommunity?: boolean }>()
const rows = computed(() => homeChanges(null, props.changes, props.now).slice(0, 5).map((item) => {
  const meta = props.showCommunity ? communityMeta(item.community) : undefined
  return { ...item, game: meta?.label, dot: meta ? communityClasses(meta.color).dot : '' }
}))
</script>

<template>
  <section v-if="rows.length" class="panel px-4 pb-2 pt-3.5 md:px-5 md:pt-4" aria-labelledby="changes-title">
    <h2 id="changes-title" class="text-[17px] font-bold text-ink">近期变化</h2>
    <ul class="mt-2">
      <li v-for="row in rows" :key="row.to + row.title" class="border-t border-line-soft">
        <NuxtLink :to="row.to" class="group flex gap-3 py-2.5">
          <span class="mt-0.5 grid size-7 shrink-0 place-items-center rounded-lg" :class="row.kind === 'revision' ? 'bg-amber-500/12 text-amber-700 dark:text-amber-300' : 'bg-brand-soft text-brand-ink'" aria-hidden="true">
            <GitCompareArrows v-if="row.kind === 'revision'" :size="14" />
            <PackageCheck v-else :size="14" />
          </span>
          <span class="min-w-0 flex-1">
            <span class="line-clamp-2 text-[15px] font-semibold leading-snug text-ink group-hover:text-brand-ink" :class="hangClass(row.title)">{{ cleanPlatformTitle(row.title) }}</span>
            <span class="mt-1 flex items-center gap-1.5 text-[13px] text-muted">
              <span v-if="row.game" class="size-[7px] shrink-0 rounded-full" :class="row.dot" aria-hidden="true" />
              <span class="truncate">{{ row.game ? `${row.game} · ` : '' }}{{ row.detail || row.label }}</span>
              <span class="ml-auto shrink-0 text-faint" :title="fmtShort(row.at)">{{ relativeTime(row.at, now) }}</span>
            </span>
          </span>
        </NuxtLink>
      </li>
    </ul>
  </section>
</template>
