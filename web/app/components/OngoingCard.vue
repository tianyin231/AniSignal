<script setup lang="ts">
import type { CalendarEntry } from '~/composables/usePublicApi'
import { communityClasses, communityMeta } from '~/composables/useGameSection'
import { fmtShort, KIND_LABELS, ongoingActivities } from '~/utils/schedule'

/**
 * 进行中：按结束时间排序；圆环为已进行的比例，环内为剩余天数（不足一天显示小时），临近结束标红。
 * 手机端为单行横滑，桌面端为列表。
 */
const props = defineProps<{ entries: CalendarEntry[]; now: number; showCommunity?: boolean }>()

const LIMIT = 5
const HOUR = 3_600_000
const expanded = ref(false)
const all = computed(() => ongoingActivities(props.entries, props.now).map((item) => {
  const meta = communityMeta(item.entry.community)
  const days = Math.floor(item.remainingMs / (24 * HOUR))
  return {
    ...item,
    game: props.showCommunity ? meta?.label : undefined,
    bar: item.endingSoon ? 'bg-hot' : meta ? communityClasses(meta.color).dot : 'bg-accent',
    kind: KIND_LABELS[item.entry.kind] ?? '活动',
    left: days >= 1 ? days : Math.max(1, Math.ceil(item.remainingMs / HOUR)),
    unit: days >= 1 ? '天' : '时',
    end: fmtShort(item.endTs),
  }
}))
</script>

<template>
  <section v-if="all.length" class="panel px-4 pb-1.5 pt-3.5 md:px-5 md:pt-4" aria-labelledby="ongoing-title">
    <h2 id="ongoing-title" class="flex items-baseline justify-between text-[17px] font-bold text-ink">
      进行中<span class="num text-[15px] font-medium text-faint">{{ all.length }}</span>
    </h2>
    <ul v-auto-animate="{ duration: 260 }" class="rail-scroll mt-2 max-sm:-mx-4 max-sm:flex max-sm:snap-x max-sm:scroll-px-4 max-sm:gap-5 max-sm:overflow-x-auto max-sm:px-4">
      <li
        v-for="(item, idx) in all"
        :key="item.entry.id"
        class="border-line-soft max-sm:w-[248px] max-sm:shrink-0 max-sm:snap-start sm:border-t"
        :class="{ 'sm:hidden': !expanded && idx >= LIMIT, 'md:max-lg:hidden': !expanded && idx === LIMIT - 1 }"
      >
        <NuxtLink :to="`/contents/${item.entry.content_id}`" class="group flex items-center gap-3 py-2.5">
          <span class="relative grid size-11 shrink-0 place-items-center" role="img" :aria-label="`剩余 ${item.left} ${item.unit}，已进行 ${item.percent}%`">
            <span class="ring-track absolute inset-0 rounded-full bg-line" aria-hidden="true" />
            <span class="ring-arc absolute inset-0 rounded-full" :class="item.bar" :style="{ '--to': `${item.percent}%` }" aria-hidden="true" />
            <span class="flex items-baseline" :class="item.endingSoon ? 'text-hot' : 'text-ink'" aria-hidden="true">
              <span class="num text-[15px] font-bold">{{ item.left }}</span><span class="text-xs">{{ item.unit }}</span>
            </span>
          </span>
          <span class="min-w-0 flex-1">
            <span class="block truncate text-[15px] font-semibold text-ink group-hover:text-brand-ink">{{ item.entry.title }}</span>
            <span class="mt-0.5 block truncate text-[13px] text-muted">{{ item.game ? `${item.game} · ` : '' }}{{ item.kind }} · {{ item.end }} 结束</span>
          </span>
        </NuxtLink>
      </li>
    </ul>
    <button
      v-if="all.length >= LIMIT"
      type="button"
      class="w-full border-t border-line-soft py-3 text-center text-[13px] font-medium text-muted transition-colors hover:text-ink"
      :class="all.length === LIMIT ? 'hidden md:max-lg:block' : 'max-sm:hidden'"
      :aria-expanded="expanded"
      @click="expanded = !expanded"
    >
      {{ expanded ? '收起' : `展开全部 ${all.length} 项` }}
    </button>
  </section>
</template>

<style scoped>
@property --p {
  syntax: '<percentage>';
  inherits: false;
  initial-value: 0%;
}
.ring-track,
.ring-arc {
  mask: radial-gradient(closest-side, transparent calc(100% - 4.5px), #000 calc(100% - 4px));
}
.ring-arc {
  --p: var(--to);
  mask:
    radial-gradient(closest-side, transparent calc(100% - 4.5px), #000 calc(100% - 4px)) intersect,
    conic-gradient(#000 var(--p), transparent calc(var(--p) + 0.4%));
  animation: ring-fill 0.9s cubic-bezier(0.22, 1, 0.36, 1);
}
@keyframes ring-fill {
  from { --p: 0%; }
}
</style>
