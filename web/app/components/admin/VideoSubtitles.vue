<script setup lang="ts">
import type { ContentItem } from '~/utils/admin-types'
import { fmtTime, platformLabels } from '~/utils/admin-types'
import type { SubtitleTrack } from '~/composables/usePublicApi'
import { subtitleLabel } from '~/utils/text'

interface Subtitles extends Partial<SubtitleTrack> {
  status: 'ready' | 'absent' | 'login_required'
  pages?: number
  fetched_at?: string
  cache_hit?: boolean
}

const props = defineProps<{ item: ContentItem }>()
const emit = defineEmits<{ close: [], cached: [time: string] }>()
const { api } = useAdminApi()
const toast = useAdminToast()
const dialog = ref<HTMLDialogElement>()
const page = ref(1)
const pages = ref(1)
const loading = ref(false)
const message = ref('')
const result = shallowRef<Subtitles>()
const controller = new AbortController()

async function load(refresh = false) {
  if (loading.value) return
  loading.value = true
  message.value = ''
  if (!refresh) result.value = undefined
  try {
    const data = await api<Subtitles>(`/api/admin/contents/${props.item.id}/subtitles`, {
      method: 'POST', query: { page: page.value, refresh }, signal: controller.signal,
    })
    if (controller.signal.aborted) return
    if (data.status === 'login_required') message.value = `请先在「分区与信源」登录 ${platformLabels.bilibili}`
    if (data.status === 'absent') message.value = '暂无可用字幕'
    if (data.status === 'ready' || !result.value?.cues) {
      result.value = data
      if (data.pages) pages.value = data.pages
    }
    if (message.value) {
      toast.info(message.value)
    } else {
      if (data.fetched_at) emit('cached', data.fetched_at)
      toast.ok(`${data.cache_hit ? '已从缓存读取' : '已获取并缓存'} ${data.cues?.length} 条字幕`)
    }
  } catch (err: any) {
    if (controller.signal.aborted) return
    message.value = err?.data?.detail || '获取字幕失败，请稍后重试'
    toast.err(message.value)
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  dialog.value?.showModal()
  load()
})
onBeforeUnmount(() => controller.abort())
</script>

<template>
  <dialog ref="dialog" class="m-auto w-[min(40rem,92vw)] rounded-2xl border border-line bg-card text-sm text-ink" aria-label="视频字幕" @close="$emit('close')">
    <header class="flex items-center gap-3 border-b border-line px-4 py-3">
      <h2 class="min-w-0 flex-1 truncate font-semibold">{{ item.title || item.external_id }}</h2>
      <button type="button" class="link shrink-0" @click="dialog?.close()">关闭</button>
    </header>
    <div class="flex flex-wrap items-center gap-3 px-4 py-3">
      <select v-if="pages > 1" v-model.number="page" aria-label="选择分 P" class="rounded-md border border-line bg-card px-2 py-1" :disabled="loading" @change="load()">
        <option v-for="p in pages" :key="p" :value="p">P{{ p }}</option>
      </select>
      <span v-if="result?.cues" class="text-muted">{{ subtitleLabel(result.language) }} · {{ result.cues.length }} 条</span>
      <span v-else role="status">{{ loading ? '正在获取字幕…' : message }}</span>
      <button type="button" class="link ml-auto whitespace-nowrap disabled:opacity-50" :disabled="loading" @click="load(true)">{{ loading && result?.cues ? '更新中…' : '重新获取' }}</button>
    </div>
    <p v-if="message && result?.cues" role="status" class="px-4 pb-3 text-warn">{{ message }}，仍显示上次获取的字幕</p>
    <div v-if="result?.fetched_at" class="flex flex-wrap items-center gap-2 px-4 pb-3 text-xs">
      <span class="chip bg-ok/10 text-ok">已缓存</span>
      <span class="whitespace-nowrap text-muted">最后获取 {{ fmtTime(result.fetched_at) }}</span>
    </div>
    <div v-else-if="result && !loading" class="px-4 pb-3"><span class="chip bg-chip text-muted">未缓存</span></div>
    <SubtitleCues v-if="result?.cues" :bvid="item.external_id" :page="page" :cues="result.cues" />
  </dialog>
</template>
