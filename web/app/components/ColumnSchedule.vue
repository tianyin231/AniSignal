<script setup lang="ts">
import { CalendarDays, ChevronDown } from 'lucide-vue-next'
import type { CalendarEntry } from '~/composables/usePublicApi'
import { fmtTime } from '~/utils/admin-types'
import { scheduleStatus } from '~/utils/columns'
import { KIND_LABELS } from '~/utils/schedule'

const props = defineProps<{ entries: CalendarEntry[] }>()
const now = useState('column-now', () => Date.now())
let timer: ReturnType<typeof setInterval>
onMounted(() => {
  now.value = Date.now()
  timer = setInterval(() => { now.value = Date.now() }, 30000)
})
onBeforeUnmount(() => clearInterval(timer))
const expanded = ref(false)
const limit = 5
const visible = computed(() => expanded.value ? props.entries : props.entries.slice(0, limit))
function interval(entry: CalendarEntry) {
  const start = fmtTime(entry.start_at)
  const end = fmtTime(entry.end_at)
  if (entry.all_day) return entry.end_at && end.slice(0, 10) !== start.slice(0, 10) ? '至 ' + end.slice(0, 10) : '全天'
  if (!entry.end_at) return start.slice(11)
  if (start.slice(0, 10) === end.slice(0, 10)) return start.slice(11) + ' – ' + end.slice(11)
  return start.slice(11) + ' – ' + end.slice(start.slice(0, 4) === end.slice(0, 4) ? 5 : 0)
}
</script>

<template>
  <section class="panel px-5 pt-4 pb-2" aria-labelledby="schedule-heading">
    <h2 id="schedule-heading" class="flex items-center gap-2 text-base font-bold text-ink">
      <CalendarDays :size="18" class="text-accent-ink" aria-hidden="true" />版本日程
      <span class="num ml-auto text-sm font-medium text-muted">{{ entries.length }}</span>
    </h2>
    <ol class="mt-3 divide-y divide-line-soft">
      <li v-for="entry in visible" :key="entry.id">
        <NuxtLink :to="'/contents/' + entry.content_id" class="group flex items-center gap-4 py-3">
          <time class="num flex w-14 shrink-0 flex-col text-center" :title="fmtTime(entry.start_at)">
            <span class="text-base font-bold text-ink-2">{{ fmtTime(entry.start_at).slice(5, 10) }}</span>
            <span class="text-xs text-muted">{{ fmtTime(entry.start_at).slice(0, 4) }}</span>
          </time>
          <div class="min-w-0 border-l border-line pl-4">
            <div class="mb-1 flex flex-wrap items-center gap-2 text-xs">
              <span class="whitespace-nowrap rounded bg-accent-soft px-1.5 py-0.5 font-medium text-accent-ink">{{ KIND_LABELS[entry.kind] || '日程' }}</span>
              <span class="whitespace-nowrap" :class="scheduleStatus(entry, now) === '进行中' ? 'font-semibold text-ok' : 'text-muted'">{{ scheduleStatus(entry, now) }}</span>
            </div>
            <p class="line-clamp-2 [overflow-wrap:anywhere] text-sm leading-snug font-semibold text-ink group-hover:text-brand-ink" :title="entry.title">
              {{ entry.title }}
            </p>
            <p class="mt-1 text-xs tabular-nums text-muted">{{ interval(entry) }}</p>
          </div>
        </NuxtLink>
      </li>
    </ol>
    <button
      v-if="entries.length > limit" type="button" class="flex h-10 w-full items-center justify-center gap-1 border-t border-line-soft text-[13px] text-muted hover:text-ink"
      :aria-expanded="expanded" @click="expanded = !expanded"
    >
      {{ expanded ? '收起日程' : '全部日程' }}<ChevronDown :size="14" :class="{ 'rotate-180': expanded }" aria-hidden="true" />
    </button>
  </section>
</template>
