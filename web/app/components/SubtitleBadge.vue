<script setup lang="ts">
import { Captions } from 'lucide-vue-next'

defineProps<{ variant?: 'default' | 'hero' }>()
</script>

<template>
  <span
    v-if="variant === 'hero'"
    class="inline-flex h-[26px] shrink-0 items-center gap-1 rounded-[7px] bg-black/55 px-2.5 text-xs font-semibold text-white backdrop-blur-sm"
  >
    <Captions :size="14" aria-hidden="true" />字幕
  </span>
  <span
    v-else
    class="inline-flex shrink-0 items-center rounded-md bg-brand-soft px-1 py-0.5 text-brand-ink"
    title="可查看字幕"
  >
    <Captions :size="15" aria-hidden="true" />
    <span class="sr-only">可查看字幕</span>
  </span>
</template>
