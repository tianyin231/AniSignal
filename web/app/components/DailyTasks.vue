<script setup lang="ts">
import { ListChecks, X } from 'lucide-vue-next'
import type { CalendarDto, RedeemCodeDto } from '~/composables/usePublicApi'
import { communityMeta } from '~/composables/useGameSection'
import { toTimestamp } from '~/utils/schedule'
import { fmtTime } from '~/utils/admin-types'
import { validCode } from '~/utils/workbench'

const props = defineProps<{ calendar?: CalendarDto | null, codes: RedeemCodeDto[], now: number }>()
const { isCodeClaimed, isScheduleCompleted, toggleScheduleCompleted, hydrated } = useCalendarState()
const dialog = ref<HTMLDialogElement>()
const notice = ref('')
const pending = computed(() => props.codes.filter(c => validCode(c, props.now) && !isCodeClaimed(c.code, c.community)))
const due = computed(() => (props.calendar?.due ?? []).filter(e => toTimestamp(e.due_at) > props.now && !isScheduleCompleted(e.id)))
const label = computed(() => [
  pending.value.length && '待领 ' + pending.value.length + ' 码',
  due.value.length && due.value.length + ' 项临期',
].filter(Boolean).join(' · '))
</script>

<template>
  <button v-if="hydrated && label" type="button" class="inline-flex h-9 items-center gap-2 rounded-full bg-brand-soft px-3 text-[13px] font-medium text-brand-ink"
    aria-haspopup="dialog" @click="notice = ''; dialog?.showModal()">
    <ListChecks :size="16" />{{ label }}
  </button>
  <dialog ref="dialog" aria-labelledby="tasks-title" class="fixed inset-y-0 right-0 left-auto m-0 h-dvh max-h-none w-full max-w-md bg-canvas text-ink backdrop:bg-ink/30" @click.self="dialog?.close()">
    <div class="min-h-full space-y-4 px-4 pb-8">
      <header class="sticky top-0 z-10 flex items-center justify-between bg-canvas py-4">
        <h2 id="tasks-title" class="text-lg font-bold">今日待领与临期</h2>
        <button type="button" aria-label="关闭待办" class="p-2" @click="dialog?.close()"><X :size="18" /></button>
      </header>
      <p v-if="notice" role="status" class="text-sm text-ink-2">{{ notice }}</p>
      <CodesCard :codes="pending" compact show-community claim-on-copy @notice="notice = $event" />
      <section v-if="due.length" class="panel divide-y divide-line-soft px-4">
        <h3 class="py-4 font-bold">48 小时内截止</h3>
        <div v-for="item in due" :key="item.id" class="flex items-center gap-3 py-3">
          <NuxtLink :to="'/contents/' + item.content_id" class="min-w-0 flex-1 text-sm font-medium hover:text-brand-ink" @click="dialog?.close()">
            {{ item.title }}
            <span class="mt-1 block text-xs text-muted">{{ communityMeta(item.community)?.label }} · {{ fmtTime(item.due_at) }}</span>
          </NuxtLink>
          <button type="button" class="shrink-0 rounded-lg bg-chip px-3 py-2 text-xs" @click="toggleScheduleCompleted(item.id); notice = '已标记完成'">标记完成</button>
        </div>
      </section>
      <p v-if="!label" class="py-10 text-center text-sm text-muted">今日待办已完成</p>
    </div>
  </dialog>
</template>
