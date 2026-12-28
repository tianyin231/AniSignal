<script setup lang="ts">
import { LayoutGroup, motion } from 'motion-v'
import type { CalendarDto, CodesDto } from '~/composables/usePublicApi'
import { communityClasses, communityMeta } from '~/composables/useGameSection'
import { weekAgenda } from '~/utils/schedule'
import { NuxtLink } from '#components'
import { SPRING_PILL } from '~/utils/motion'

/**
 * 未来一周日程：上方七天日期条，圆点为当天有安排的分区；下方为所选日期的开始、结束与到期。
 * 默认选中最近有安排的一天。
 */
const props = defineProps<{
  calendar: CalendarDto | null | undefined
  codes: CodesDto | null | undefined
  now: number
  calendarScope: string
  showCommunity?: boolean
}>()

const LIMIT = 5
const agenda = computed(() => weekAgenda(props.calendar, props.codes?.items, props.now))
const picked = ref<string | null>(null)
const slideDir = ref(0)
function pick(key: string) {
  slideDir.value = Math.sign(key.localeCompare(selected.value.key))
  picked.value = key
}
watch(() => props.calendarScope, () => { picked.value = null })
const selected = computed(() =>
  agenda.value.days.find(d => d.key === picked.value)
  ?? agenda.value.days.find(d => d.items.length)
  ?? agenda.value.days[0]!,
)
const days = computed(() => agenda.value.days.map(day => ({
  ...day,
  dots: [...new Set(day.items.map(i => communityMeta(i.community)?.color ?? 'blue'))].slice(0, 3).map(c => communityClasses(c).dot),
})))
const rows = computed(() => selected.value.items.slice(0, LIMIT).map((item) => {
  const meta = communityMeta(item.community)
  return { ...item, game: props.showCommunity ? meta?.label : undefined, dot: communityClasses(meta?.color ?? 'blue').dot }
}))
const rest = computed(() => selected.value.items.length - rows.value.length)
const phoneRest = computed(() => Math.max(0, selected.value.items.length - 2))
const calendarTo = computed(() => ({ path: '/calendar', query: { community: props.calendarScope } }))
</script>

<template>
  <section class="panel px-4 pb-2 pt-3.5 md:px-5 md:pt-4" aria-labelledby="week-title">
    <header class="flex items-center justify-between">
      <h2 id="week-title" class="text-[17px] font-bold text-ink">未来一周</h2>
      <NuxtLink :to="calendarTo" class="link text-[13px]">活动日历</NuxtLink>
    </header>
    <LayoutGroup id="home-week">
      <div class="-mx-1.5 mt-2.5 grid grid-cols-7" role="group" aria-label="选择日期">
        <button
          v-for="day in days"
          :key="day.key"
          type="button"
          class="sd-press relative isolate flex h-[62px] flex-col items-center justify-center rounded-xl"
          :class="selected.key === day.key ? 'text-card' : day.items.length ? 'text-ink hover:bg-chip' : 'text-faint hover:bg-chip'"
          :aria-pressed="selected.key === day.key"
          :aria-label="`${day.month} 月 ${day.day} 日，${day.items.length} 项安排`"
          @click="pick(day.key)"
        >
          <motion.span
            v-if="selected.key === day.key"
            layout-id="home-week-pill"
            :transition="SPRING_PILL"
            class="pointer-events-none absolute inset-0 -z-10 rounded-xl bg-ink"
            aria-hidden="true"
          />
          <span class="text-xs leading-4" :class="selected.key === day.key ? 'opacity-75' : 'text-muted'">{{ day.label }}</span>
          <span class="num text-[17px] font-bold leading-6">{{ day.day }}</span>
          <span class="mt-0.5 flex h-1.5 items-center gap-[3px]" aria-hidden="true">
            <span v-for="(dot, i) in day.dots" :key="i" class="size-[5px] rounded-full" :class="dot" />
          </span>
        </button>
      </div>
    </LayoutGroup>
    <ol v-if="rows.length" :key="selected.key" class="sd-slide mt-2.5" :style="{ '--dir': slideDir }">
      <li v-for="(item, index) in rows" :key="item.key" class="border-t border-line-soft" :class="{ 'max-md:hidden': index >= 2 }">
        <component
          :is="item.to ? NuxtLink : 'div'"
          :to="item.to"
          class="group flex items-center gap-3 py-2.5"
        >
          <span class="mono w-10 shrink-0 text-[13px] text-ink-2">{{ item.time }}</span>
          <span class="h-8 w-[3px] shrink-0 rounded-full" :class="item.dot" aria-hidden="true" />
          <span class="min-w-0 flex-1">
            <span class="block truncate text-[15px] font-semibold text-ink group-hover:text-brand-ink">{{ item.title }}</span>
            <span class="mt-0.5 block truncate text-[13px] text-muted">{{ item.game ? `${item.game} · ` : '' }}<span :class="{ 'text-hot': item.closing }">{{ item.kind }}</span></span>
          </span>
        </component>
      </li>
    </ol>
    <p v-else class="mt-2.5 border-t border-line-soft py-6 text-center text-sm text-muted">当天没有安排</p>
    <NuxtLink
      v-if="rest > 0 || agenda.later"
      :to="calendarTo"
      class="block border-t border-line-soft py-3 text-[13px] text-muted transition-colors hover:text-ink max-md:hidden"
    >
      <template v-if="rest > 0">当天另有 {{ rest }} 项</template><template v-if="rest > 0 && agenda.later"> · </template><template v-if="agenda.later">一周后还有 {{ agenda.later }} 项</template>
    </NuxtLink>
    <NuxtLink
      v-if="phoneRest > 0 || agenda.later"
      :to="calendarTo"
      class="block border-t border-line-soft py-3 text-[13px] text-muted transition-colors hover:text-ink md:hidden"
    >
      <template v-if="phoneRest > 0">当天另有 {{ phoneRest }} 项</template><template v-if="phoneRest > 0 && agenda.later"> · </template><template v-if="agenda.later">一周后还有 {{ agenda.later }} 项</template>
    </NuxtLink>
  </section>
</template>
