<script setup lang="ts">
import type { ApiEvent, ApiEventList } from '~/composables/usePublicApi'
import { fmtTime } from '~/utils/admin-types'
import { categoryMeta, CONFIDENCE_LABEL } from '~/utils/public-utils'
import { apiErrorDetail } from '~/utils/api-errors'
import { platformLabel } from '~/utils/lexicon'
import { useAdminCommunities } from '~/utils/admin-communities'

definePageMeta({ layout: 'admin', middleware: 'admin-auth' })
useSeoMeta({ title: '事件审核 · AniSignal 管理看板' })

const { api } = useAdminApi()
const { communities: adminCommunities, labelOf } = useAdminCommunities()
const events = ref<ApiEvent[]>([])
const total = ref(0)
const error = ref<string | null>(null)
const busy = ref(false)
const toast = useAdminToast()

const selected = ref<ApiEvent | null>(null)
const edit = reactive({ title: '', conclusion: '', status_label: '', importance: false, confidence: 'medium' })
const mergeSource = ref('')
const splitEvidenceIds = ref<number[]>([])
const busyAction = ref<string | null>(null)

const corrections = computed(() => selected.value?.corrections.slice().reverse() ?? [])
const evidences = computed(() => {
  if (!selected.value) return []
  return [
    ...selected.value.sources.map(source => ({ ...source, role: 'support' })),
    ...selected.value.conflicts.map(source => ({ ...source, role: 'conflict' })),
  ]
})

const summaryLabels: Record<string, string> = {
  ai: 'AI 摘要',
  fallback: '安全回退',
  manual: '人工摘要',
  legacy: '历史摘要',
}

const communityFilter = ref('')

const pageSize = 30
const page = ref(1)
const pages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)))
const search = ref('')
const queryText = ref('')
const loading = ref(false)
const reviewPanel = ref<HTMLElement | null>(null)
const listPanel = ref<HTMLElement | null>(null)
let requestId = 0

async function refresh(): Promise<void> {
  const request = ++requestId
  loading.value = true
  error.value = null
  try {
    const query: Record<string, string | number> = { limit: pageSize, offset: (page.value - 1) * pageSize }
    if (communityFilter.value) query.community = communityFilter.value
    if (queryText.value) query.q = queryText.value
    const data = await api<ApiEventList>('/api/admin/events', { query })
    if (request !== requestId) return
    total.value = data.total
    if (page.value > pages.value) {
      page.value = pages.value
      return refresh()
    }
    events.value = data.items
  } catch (exc) {
    if (request !== requestId) return
    events.value = []
    total.value = 0
    error.value = apiErrorDetail(exc, '事件加载失败，请重试')
    toast.err(error.value)
  } finally {
    if (request === requestId) loading.value = false
  }
}

function applyFilters() {
  if (busy.value) return
  page.value = 1
  queryText.value = search.value.trim()
  selected.value = null
  refresh()
}

async function goToPage(next: number) {
  page.value = next
  selected.value = null
  await refresh()
  listPanel.value?.scrollIntoView({ block: 'start' })
}

onMounted(refresh)

async function openEvent(event: ApiEvent) {
  if (busy.value || loading.value) return
  pick(event)
  await nextTick()
  reviewPanel.value?.scrollIntoView({ block: 'start' })
}

function pick(event: ApiEvent) {
  mergeSource.value = ''
  selected.value = event
  splitEvidenceIds.value = []
  edit.title = event.title
  edit.conclusion = event.conclusion ?? ''
  edit.status_label = event.status_label ?? ''
  edit.importance = event.importance
  edit.confidence = event.confidence
}

async function save() {
  if (!selected.value) return
  busy.value = true
  try {
    const updated = await api<ApiEvent>(`/api/admin/events/${selected.value.id}`, { method: 'PUT', body: { ...edit, conclusion: edit.conclusion || null, status_label: edit.status_label || null } })
    toast.ok(updated.manual_locked ? '事件已保存并锁定' : '事件内容未变化')
    await refresh()
    pick(updated)
  } catch (exc) {
    toast.err(apiErrorDetail(exc, '保存失败'))
  } finally {
    busy.value = false
  }
}

async function togglePin(event: ApiEvent) {
  busy.value = true
  try {
    const updated = await api<ApiEvent>(`/api/admin/events/${event.id}`, { method: 'PUT', body: { importance: !event.importance } })
    toast.ok(event.importance ? '已取消置顶' : '已置顶')
    await refresh()
    if (selected.value?.id === event.id) pick(updated)
  } catch (exc) {
    toast.err(apiErrorDetail(exc, '操作失败'))
  } finally {
    busy.value = false
  }
}

async function toggleLock(event: ApiEvent) {
  busy.value = true
  try {
    const nextLocked = !event.manual_locked
    await api(`/api/admin/events/${event.id}/lock`, { method: 'POST', query: { locked: nextLocked } })
    toast.ok(event.manual_locked ? '已解锁，恢复引擎维护' : '已锁定')
    await refresh()
    if (selected.value?.id === event.id) {
      const updated = events.value.find(item => item.id === event.id)
      if (updated) pick(updated)
      else selected.value = { ...selected.value, manual_locked: nextLocked }
    }
  } catch (exc) {
    toast.err(apiErrorDetail(exc, '操作失败'))
  } finally {
    busy.value = false
  }
}

async function recompute() {
  busy.value = true
  busyAction.value = 'recompute'
  error.value = null
  const selectedId = selected.value?.id
  try {
    toast.info('事件重算执行中…')
    const result = await api<{ events_created: number, evidences_added: number, revisions_written: number }>(
      '/api/admin/events/recompute', { method: 'POST' },
    )
    toast.ok(`重算完成：新建 ${result.events_created} · 证据 +${result.evidences_added} · 修订 +${result.revisions_written}`)
    await refresh()
    if (selectedId) {
      const updated = events.value.find(item => item.id === selectedId)
      if (updated) pick(updated)
      else selected.value = null
    }
  } catch (exc) {
    toast.err(apiErrorDetail(exc, '重算失败'))
  } finally {
    busy.value = false
    busyAction.value = null
  }
}

async function merge() {
  if (!selected.value || !mergeSource.value) return
  const sourceId = Number(mergeSource.value)
  if (!Number.isSafeInteger(sourceId) || sourceId <= 0 || sourceId === selected.value.id) {
    toast.err('请输入同分区内另一事件的编号')
    return
  }
  const targetId = selected.value.id
  if (!confirm(`把事件 #${sourceId} 合并进 #${targetId}？源事件将停用，目标事件将锁定。`)) return
  busy.value = true
  try {
    await api('/api/admin/events/merge', { method: 'POST', body: { source_id: sourceId, target_id: selected.value.id } })
    toast.ok(`事件 #${sourceId} 已合并进来`)
    mergeSource.value = ''
    await refresh()
    const updated = events.value.find(event => event.id === targetId)
    if (updated) pick(updated)
    else selected.value = null
  } catch (exc) {
    toast.err(apiErrorDetail(exc, '合并失败'))
  } finally {
    busy.value = false
  }
}

async function regenerateSummary() {
  if (!selected.value) return
  busy.value = true
  busyAction.value = 'summary'
  error.value = null
  try {
    const result = await api<{ summary_status: string }>(`/api/admin/events/${selected.value.id}/summarize`, { method: 'POST' })
    toast.ok(result.summary_status === 'fallback' ? '模型结果未通过校验，已使用安全回退摘要' : 'AI 摘要已重新生成')
    const eventId = selected.value.id
    await refresh()
    const updated = events.value.find(event => event.id === eventId)
    if (updated) pick(updated)
  } catch (exc) {
    toast.err(apiErrorDetail(exc, '摘要生成失败'))
  } finally {
    busy.value = false
    busyAction.value = null
  }
}

async function removeEvidence(contentId: number) {
  if (!selected.value || !confirm(`从事件 #${selected.value.id} 移除证据内容 #${contentId}？该内容将不再参与自动聚合。`)) return
  busy.value = true
  busyAction.value = `remove-${contentId}`
  error.value = null
  const eventId = selected.value.id
  try {
    const result = await api<{ deactivated: boolean }>(`/api/admin/events/${eventId}/evidences/${contentId}`, { method: 'DELETE' })
    toast.ok(result.deactivated ? '最后一条证据已移除，事件已停用' : '证据已移除并记录排除')
    await refresh()
    const updated = events.value.find(event => event.id === eventId)
    if (updated) pick(updated)
    else selected.value = null
  } catch (exc) {
    toast.err(apiErrorDetail(exc, '移除失败'))
  } finally {
    busy.value = false
    busyAction.value = null
  }
}

async function splitSelectedEvidence() {
  if (!selected.value || !splitEvidenceIds.value.length) return
  if (!confirm(`将所选 ${splitEvidenceIds.value.length} 条证据从事件 #${selected.value.id} 拆成新事件？`)) return
  busy.value = true
  busyAction.value = 'split'
  error.value = null
  try {
    const created = await api<ApiEvent>(`/api/admin/events/${selected.value.id}/split`, {
      method: 'POST',
      body: { content_ids: splitEvidenceIds.value },
    })
    toast.ok(`已拆分为新事件 #${created.id}，两个事件均已锁定`)
    await refresh()
    pick(created)
  } catch (exc) {
    toast.err(apiErrorDetail(exc, '拆分失败'))
  } finally {
    busy.value = false
    busyAction.value = null
  }
}
</script>

<template>
  <div class="space-y-6">
    <div class="wall-heading flex flex-wrap items-center justify-between gap-3">
      <h1 class="text-2xl font-bold">事件审核 <span class="text-base tabular-nums text-muted">{{ total }}</span></h1>
      <button class="btn-primary shrink-0 px-4 py-2" :disabled="busy || loading" @click="recompute">
        {{ busyAction === 'recompute' ? '重算中…' : '重算事件' }}
      </button>
    </div>
    <form class="flex flex-wrap items-center gap-2" @submit.prevent="applyFilters">
      <select
        v-model="communityFilter"
        aria-label="筛选分区"
        class="select h-9 max-w-full px-3 text-sm"
        :disabled="busy"
        @change="applyFilters"
      >
        <option value="">全部分区</option>
        <option v-for="c in adminCommunities" :key="c.key" :value="c.key">{{ c.label }}</option>
      </select>
      <div class="flex min-w-0 flex-1 basis-60 gap-2 sm:max-w-sm">
        <input v-model="search" type="search" aria-label="查询事件" placeholder="事件标题或 #编号" maxlength="100" class="input h-9 min-w-0 flex-1 px-3 text-sm" :disabled="busy">
        <button class="h-9 shrink-0 rounded-md border border-line bg-chip px-3 text-sm" :disabled="busy || loading">{{ loading ? '查询中…' : '查询' }}</button>
      </div>
    </form>
    <p v-if="error" class="panel px-4 py-3 text-sm text-hot">{{ error }}</p>
    <div class="grid grid-cols-1 gap-6 xl:grid-cols-[minmax(0,1fr)_360px]">
      <div ref="listPanel" class="panel h-fit min-w-0 scroll-mt-24 divide-y divide-line-soft" :aria-busy="loading">
        <div
          v-for="event in events"
          :key="event.id"
          class="cursor-pointer px-4 py-3 transition-colors"
          :class="selected?.id === event.id ? 'bg-brand-soft' : 'hover:bg-chip/60'"
          @click="openEvent(event)"
        >
          <div class="flex items-start justify-between gap-3">
            <button class="min-w-0 truncate text-left text-sm font-medium text-ink" :disabled="busy || loading" :title="event.title" @click.stop="openEvent(event)">
              {{ event.title }}
            </button>
            <span class="mono shrink-0 text-xs text-faint">#{{ event.id }}</span>
          </div>
          <div class="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-faint">
            <span class="text-ink-2">{{ labelOf(event.community) }}</span>
            <span class="mono">{{ fmtTime(event.updated_at) }}</span>
            <span class="text-ink-2">{{ categoryMeta[event.category]?.label ?? event.category }}</span>
            <span aria-hidden="true">·</span>
            <span>证据 {{ event.evidence_count }}</span>
            <span aria-hidden="true">·</span>
            <span
              class="rounded px-1.5 py-0.5"
              :class="event.confidence === 'high' ? 'bg-ok/10 text-ok' : event.confidence === 'medium' ? 'bg-brand-soft text-brand-ink' : 'bg-warn/10 text-warn'"
            >可信度{{ CONFIDENCE_LABEL[event.confidence] }}</span>
            <span aria-hidden="true">·</span>
            <span
              class="rounded px-1.5 py-0.5"
              :class="event.summary_status === 'fallback' ? 'bg-warn/10 text-warn' : event.summary_status === 'ai' ? 'bg-brand-soft text-brand-ink' : 'bg-chip text-muted'"
            >{{ summaryLabels[event.summary_status ?? ''] ?? '未生成' }}</span>
            <span aria-hidden="true">·</span>
            <button class="hover:underline" :class="event.importance ? 'text-hot' : 'text-faint'" :disabled="busy || loading" :title="event.importance ? '点击取消置顶' : '置顶到要闻最前'" @click.stop="togglePin(event)">
              {{ event.importance ? '★ 已置顶' : '☆ 置顶' }}
            </button>
            <span aria-hidden="true">·</span>
            <button class="hover:underline" :class="event.manual_locked ? 'text-warn' : 'text-faint'" :disabled="busy || loading" :aria-pressed="event.manual_locked" @click.stop="toggleLock(event)">
              {{ event.manual_locked ? '解锁' : '锁定' }}
            </button>
          </div>
        </div>
        <div v-if="!events.length && !error" class="px-4 py-10 text-center text-sm text-faint">
          {{ loading ? '正在加载…' : '没有符合条件的事件' }}
        </div>
        <nav v-if="pages > 1" aria-label="审核列表分页" class="flex items-center justify-center gap-4 p-3 text-sm">
          <button class="px-2 py-1 disabled:opacity-40" :disabled="busy || loading || page <= 1" @click="goToPage(page - 1)">上一页</button>
          <span class="tabular-nums text-muted">{{ page }} / {{ pages }}</span>
          <button class="px-2 py-1 disabled:opacity-40" :disabled="busy || loading || page >= pages" @click="goToPage(page + 1)">下一页</button>
        </nav>
      </div>
      <fieldset v-if="selected" ref="reviewPanel" :disabled="busy" class="panel order-first h-fit min-w-0 scroll-mt-24 space-y-3 p-4 xl:order-last">
        <div class="flex items-center justify-between">
          <h2 class="text-sm font-semibold">编辑事件 #{{ selected.id }}</h2>
          <div class="flex items-center gap-3 text-xs">
            <NuxtLink v-if="selected.category !== 'ai_news' && selected.evidence_count" :to="`/events/${selected.id}`" target="_blank" class="link">公开页 ↗</NuxtLink>
            <button class="text-muted hover:text-ink" @click="selected = null">关闭</button>
          </div>
        </div>
        <label class="block text-xs font-medium text-muted">标题</label>
        <input v-model="edit.title" aria-label="事件标题" maxlength="255" class="input w-full px-3 py-2 text-sm">
        <label class="block text-xs font-medium text-muted">结论</label>
        <textarea v-model="edit.conclusion" rows="3" class="textarea w-full px-3 py-2 text-sm" />
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="block text-xs font-medium text-muted">可信度</label>
            <select v-model="edit.confidence" class="select mt-1 w-full px-3 py-2 text-sm">
              <option v-for="(label, key) in CONFIDENCE_LABEL" :key="key" :value="key">{{ label }}</option>
            </select>
          </div>
          <div>
            <label class="block text-xs font-medium text-muted">状态标签</label>
            <input v-model="edit.status_label" maxlength="64" class="input mt-1 w-full px-3 py-2 text-sm">
          </div>
        </div>
        <label class="flex items-center gap-2 text-sm">
          <input v-model="edit.importance" type="checkbox" class="checkbox"> 标记为重要事件
        </label>
        <button class="btn-primary w-full px-4 py-2" :disabled="busy || !edit.title.trim()" @click="save">保存并锁定</button>

        <div class="space-y-2 border-t border-line pt-3">
          <div class="flex items-center justify-between">
            <label class="text-xs font-medium text-muted">摘要质量</label>
            <span
              class="chip"
              :class="selected.summary_status === 'fallback' ? 'bg-warn/10 text-warn' : selected.summary_status === 'ai' ? 'bg-brand-soft text-brand-ink' : 'bg-chip text-muted'"
            >{{ summaryLabels[selected.summary_status ?? ''] ?? '未生成' }}</span>
          </div>
          <p class="rounded-md bg-chip/60 px-3 py-2 text-sm leading-6">
            {{ selected.summary || '当前没有摘要。' }}
          </p>
          <p v-if="selected.summary_updated_at" class="text-xs text-muted">
            生成于 {{ fmtTime(selected.summary_updated_at) }}
          </p>
          <button class="min-h-11 w-full rounded-md border border-line px-3 py-2 text-sm" :disabled="busy" @click="regenerateSummary">
            {{ busyAction === 'summary' ? '生成中…' : '重新生成摘要' }}
          </button>
        </div>

        <div class="space-y-2 border-t border-line pt-3">
          <div class="flex items-center justify-between">
            <span class="text-xs font-medium text-muted">证据处理 · {{ selected.evidence_count }} 条</span>
            <span class="mono text-xs text-faint">已选 {{ splitEvidenceIds.length }}</span>
          </div>
          <p class="text-xs leading-5 text-muted">应独立成事件的证据请选择“拆分”；无关内容请选择“移除”。</p>
          <div class="max-h-72 space-y-2 overflow-y-auto pr-1">
            <div v-for="source in evidences" :key="`${source.role}-${source.content_id}`" class="rounded-md border border-line p-2.5">
              <div class="flex items-start gap-2">
                <input v-if="source.content_id" v-model="splitEvidenceIds" type="checkbox" :value="source.content_id" class="checkbox mt-1" :disabled="busy" :aria-label="`选择证据内容 #${source.content_id}`">
                <div class="min-w-0 flex-1">
                  <p class="truncate text-sm font-medium">{{ source.title || `内容 #${source.content_id}` }}</p>
                  <p class="mt-0.5 text-xs text-muted">
                    {{ platformLabel(source.platform) }} · {{ source.account || '未知来源' }} · {{ fmtTime(source.published_at) }}
                    <span v-if="source.role === 'conflict'" class="ml-1 text-hot">冲突证据</span>
                  </p>
                </div>
              </div>
              <div v-if="source.content_id" class="mt-2 flex justify-end gap-3 text-xs">
                <NuxtLink :to="`/contents/${source.content_id}`" target="_blank" class="link inline-flex min-h-11 items-center px-1">查看内容 ↗</NuxtLink>
                <button class="min-h-11 px-1 text-hot hover:underline" :disabled="busy" @click="removeEvidence(source.content_id)">
                  {{ busyAction === `remove-${source.content_id}` ? '移除中…' : '移除' }}
                </button>
              </div>
            </div>
          </div>
          <button
            class="min-h-11 w-full rounded-md border border-brand/30 px-3 py-2 text-sm text-brand-ink"
            :disabled="busy || !splitEvidenceIds.length || splitEvidenceIds.length >= selected.evidence_count"
            @click="splitSelectedEvidence"
          >{{ busyAction === 'split' ? '拆分中…' : `拆分所选证据（${splitEvidenceIds.length}）` }}</button>
        </div>

        <details v-if="corrections.length" :key="selected.id" class="border-t border-line pt-3 text-xs text-muted">
          <summary class="cursor-pointer">修正历史 · {{ corrections.length }} 条</summary>
          <ol class="mt-2 max-h-48 space-y-2 overflow-y-auto">
            <li v-for="(entry, index) in corrections" :key="index" class="break-words">
              <time class="tabular-nums text-faint">{{ fmtTime(entry.at) }}</time>
              {{ entry.note }}
            </li>
          </ol>
        </details>

        <div class="border-t border-line pt-3">
          <label class="block text-xs font-medium text-muted">合并同分区事件</label>
          <div class="mt-1 flex gap-2">
            <input v-model="mergeSource" type="number" placeholder="源事件编号" aria-label="源事件编号" min="1" step="1" class="input mono min-w-0 flex-1 px-3 py-2 text-sm">
            <button class="shrink-0 rounded-md border border-line px-3 py-2 text-sm" :disabled="busy || !mergeSource" @click="merge">合并</button>
          </div>
        </div>
      </fieldset>
      <div v-else class="panel hidden h-fit px-4 py-10 text-center text-sm text-faint xl:block">
        从左侧选择一个事件进行复核或修正。
      </div>
    </div>
  </div>
</template>
