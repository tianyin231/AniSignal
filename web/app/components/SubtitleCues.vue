<script setup lang="ts">
import type { SubtitleTrack } from '~/composables/usePublicApi'
import { formatSubtitleTime } from '~/utils/text'

defineProps<{ bvid: string, page: number, cues: SubtitleTrack['cues'] }>()
</script>

<template>
  <ol class="max-h-[52dvh] overflow-y-auto border-t border-line px-4 py-2 text-sm">
    <li v-for="(cue, index) in cues" :key="index" class="flex items-baseline gap-3 py-1.5">
      <a class="link mono shrink-0 text-xs" :href="`https://www.bilibili.com/video/${encodeURIComponent(bvid)}/?p=${page}&t=${Math.floor(cue.start)}`" target="_blank" rel="noopener noreferrer">{{ formatSubtitleTime(cue.start) }}</a>
      <span class="min-w-0 whitespace-pre-wrap break-words leading-relaxed">{{ cue.text }}</span>
    </li>
  </ol>
</template>
