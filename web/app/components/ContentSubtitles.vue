<script setup lang="ts">
import { Captions, ChevronDown } from 'lucide-vue-next'
import type { SubtitleTrack } from '~/composables/usePublicApi'
import { subtitleLabel } from '~/utils/text'

const props = defineProps<{ contentId: number, bvid: string, pages: number[] }>()
const { api } = usePublicApi()
const page = ref(props.pages[0]!)
const track = shallowRef<SubtitleTrack>()
const cache = new Map<number, SubtitleTrack>()
const loading = ref(false)
const error = ref('')
const controller = new AbortController()

async function load() {
  if (loading.value) return
  const targetPage = page.value
  const cached = cache.get(targetPage)
  if (cached) {
    error.value = ''
    track.value = cached
    return
  }
  loading.value = true
  track.value = undefined
  error.value = ''
  try {
    const data = await api<SubtitleTrack>(`/api/contents/${props.contentId}/subtitles`, {
      query: { page: targetPage }, signal: controller.signal,
    })
    cache.set(targetPage, data)
    track.value = data
  } catch (err: any) {
    if (!controller.signal.aborted) error.value = err?.statusCode === 404 ? '暂无可用字幕' : '字幕加载失败'
  } finally {
    loading.value = false
  }
}

function onToggle(event: Event) {
  if ((event.target as HTMLDetailsElement).open && !track.value) load()
}

onBeforeUnmount(() => controller.abort())
</script>

<template>
  <details class="panel group min-w-0 overflow-hidden text-sm" @toggle="onToggle">
    <summary class="flex cursor-pointer list-none items-center gap-2 px-4 py-3 font-semibold text-ink sm:px-5 [&::-webkit-details-marker]:hidden">
      <Captions :size="18" class="text-brand-ink" aria-hidden="true" />
      视频字幕
      <ChevronDown :size="16" class="ml-auto text-muted transition-transform group-open:rotate-180" aria-hidden="true" />
    </summary>
    <div class="flex flex-wrap items-center gap-3 px-4 pb-3 text-xs text-muted sm:px-5">
      <select v-if="pages.length > 1" v-model.number="page" aria-label="选择分 P" class="rounded-md border border-line bg-card px-2 py-1 text-ink" :disabled="loading" @change="load">
        <option v-for="p in pages" :key="p" :value="p">P{{ p }}</option>
      </select>
      <span v-else-if="page > 1" class="mono">P{{ page }}</span>
      <span v-if="track">{{ subtitleLabel(track.language) }} · {{ track.cues.length }} 条</span>
      <span v-else-if="error && !loading" role="status">{{ error }}</span>
      <button v-if="error && !loading" type="button" class="link" @click="load">重新加载</button>
    </div>
    <UiSkeleton v-if="loading && !track" variant="lines" :rows="3" label="正在读取字幕…" class="px-4 pb-4 sm:px-5" />
    <SubtitleCues v-if="track" :bvid="bvid" :page="page" :cues="track.cues" />
  </details>
</template>
