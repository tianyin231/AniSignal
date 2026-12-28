<script setup lang="ts">
import { ChevronLeft, ChevronRight } from 'lucide-vue-next'

/** 列表底部统一翻页条；只有一页时仅显示总数。 */
defineProps<{ page: number, pages: number, total: number, label?: string }>()
const emit = defineEmits<{ go: [page: number] }>()
const button = 'sd-press inline-flex h-11 items-center gap-1 rounded-xl px-3 text-ink-2 transition-colors hover:bg-chip hover:text-ink disabled:opacity-35 md:h-9'
</script>

<template>
  <footer class="flex items-center justify-between gap-2 border-t border-line px-4 py-2 text-[13px] text-muted sm:px-5">
    <span class="py-2">{{ label ?? '共' }} <span class="num font-semibold text-ink-2">{{ total.toLocaleString('zh-CN') }}</span> 条</span>
    <nav v-if="pages > 1" class="-mr-2 flex items-center" aria-label="翻页">
      <button type="button" :class="button" :disabled="page <= 1" @click="emit('go', page - 1)">
        <ChevronLeft :size="16" aria-hidden="true" />上一页
      </button>
      <span class="num px-1.5 tabular-nums">{{ page }} / {{ pages }}</span>
      <button type="button" :class="button" :disabled="page >= pages" @click="emit('go', page + 1)">
        下一页<ChevronRight :size="16" aria-hidden="true" />
      </button>
    </nav>
  </footer>
</template>
