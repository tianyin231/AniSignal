<script setup lang="ts">
import type { ContentList, ContentItem } from '~/utils/admin-types'
import { contentTypeLabels, fmtTime, platformLabels } from '~/utils/admin-types'
import { utcTimestamp } from '~/utils/public-utils'
import { useAdminCommunities } from '~/utils/admin-communities'
import { LockKeyhole, MoreHorizontal, Pencil, RotateCw, Trash2, UnlockKeyhole } from 'lucide-vue-next'
import { DropdownMenuRoot, DropdownMenuTrigger, DropdownMenuPortal, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator } from 'reka-ui'
import { TIER_META, tierLabel } from '~/utils/lexicon'

definePageMeta({ layout: 'admin', middleware: 'admin-auth' })
useSeoMeta({ title: '内容浏览 · AniSignal 管理看板' })

const { api } = useAdminApi()
const toast = useAdminToast()
const { communities: adminCommunities, labelOf, shortOf, badgeOf } = useAdminCommunities()
const items = ref<ContentItem[]>([])
const total = ref(0)
const platform = ref<string>('')
const communityFilter = ref<string>('')
const reviewFilter = ref<string>('')
const tierFilter = ref<string>('')
const hiddenOnly = ref(false)
const manualOnly = ref(false)
const menuItem = 'flex cursor-pointer items-center gap-2 rounded-lg px-3 py-2 text-sm outline-none data-[highlighted]:bg-chip data-[disabled]:opacity-50'
const q = ref('')
const page = ref(1)
const pageSize = 50
const error = ref<string | null>(null)
const loading = ref(false)
const busyId = ref<number | null>(null)
const subtitleItem = ref<ContentItem | null>(null)
const topicPartitions = computed(() => adminCommunities.value.filter(c => c.domain === 'feed'))
const showShareForm = ref(false)
const addingShare = ref(false)
const share = reactive({ community: '', url: '', title: '', author: '', like: '', reply: '' })

function updateSubtitleTime(time: string) {
  const item = subtitleItem.value
  if (item && (!item.subtitle_fetched_at || utcTimestamp(time) > utcTimestamp(item.subtitle_fetched_at))) {
    item.subtitle_fetched_at = time
  }
}

function toggleShareForm() {
  showShareForm.value = !showShareForm.value
  if (showShareForm.value && !topicPartitions.value.some(c => c.key === share.community)) {
    const selected = topicPartitions.value.find(c => c.key === communityFilter.value)
    share.community = selected?.key ?? topicPartitions.value.find(c => c.key === 'xiaoheihe')?.key ?? topicPartitions.value[0]?.key ?? ''
  }
}

async function addShare() {
  if (addingShare.value) return
  addingShare.value = true
  try {
    const result = await api<{ id: number, created: boolean }>('/api/admin/contents/xiaoheihe', {
      method: 'POST', body: {
        ...share,
        like: share.like === '' ? null : Number(share.like),
        reply: share.reply === '' ? null : Number(share.reply),
      },
    })
    toast.ok(result.created ? `已收录 #${result.id}` : `这篇帖子已收录为 #${result.id}`)
    Object.assign(share, { url: '', title: '', author: '', like: '', reply: '' })
    showShareForm.value = false
    await refresh()
  } catch (exc: any) {
    toast.err(exc?.data?.detail ?? exc?.message ?? '收录失败')
  } finally {
    addingShare.value = false
  }
}

let requestId = 0
async function refresh() {
  const id = ++requestId
  loading.value = true
  error.value = null
  try {
    const query: Record<string, string | number | boolean> = { limit: pageSize, offset: (page.value - 1) * pageSize }
    if (platform.value) query.platform = platform.value
    if (communityFilter.value) query.community = communityFilter.value
    if (reviewFilter.value) query.review = reviewFilter.value
    if (hiddenOnly.value) query.hidden = true
    if (manualOnly.value) query.manual = true
    if (tierFilter.value) query.tier = tierFilter.value
    if (q.value.trim()) query.q = q.value.trim()
    const data = await api<ContentList>('/api/admin/contents', { query })
    if (id !== requestId) return
    items.value = data.items
    total.value = data.total
  } catch (exc: any) {
    if (id === requestId) error.value = exc?.message ?? String(exc)
  } finally {
    if (id === requestId) loading.value = false
  }
}

function applyFilters() {
  if (page.value !== 1) page.value = 1
  else refresh()
}

onMounted(refresh)
watch([platform, communityFilter, reviewFilter, hiddenOnly, manualOnly, tierFilter], applyFilters)
watch(page, refresh)

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)))

const metricText = (metrics: Record<string, number> | null) => {
  if (!metrics) return '—'
  const parts: string[] = []
  if (metrics.view !== undefined) parts.push(`播 ${metrics.view}`)
  if (metrics.like !== undefined) parts.push(`赞 ${metrics.like}`)
  if (metrics.reply !== undefined) parts.push(`评 ${metrics.reply}`)
  return parts.join(' · ') || '—'
}

const rereviewBusy = ref(false)
const reviewAfter = ref(0)
watch(communityFilter, () => { reviewAfter.value = 0 })

async function rereviewCommunity() {
  const community = communityFilter.value
  if (!community || rereviewBusy.value) return
  const action = reviewAfter.value ? '继续重审' : '重审'
  if (!confirm(`${action}「${labelOf(community)}」分区？每批最多 500 条，不受其他筛选限制。新判定成功前保留原结果，人工决定仍有效，违规内容会下架。`)) return
  rereviewBusy.value = true
  try {
    const res = await api<{ selected: number, queued: number, next_after: number | null }>('/api/admin/ai/review-community', {
      method: 'POST',
      query: { community, after: reviewAfter.value },
    })
    if (communityFilter.value === community) reviewAfter.value = res.next_after ?? 0
    if (!res.selected) toast.info('该分区暂无可重审内容')
    else if (res.queued < res.selected) toast.info(`已入队 ${res.queued} 条，另有 ${res.selected - res.queued} 条未新增任务`)
    else toast.ok(`已入队重审 ${res.queued} 条`)
    await refresh()
  } catch (exc: any) {
    toast.err(`重审失败：${exc?.data?.detail ?? exc?.message ?? exc}`)
  } finally {
    rereviewBusy.value = false
  }
}

function reviewBadge(item: ContentItem): { label: string; class: string } | null {
  const review = item.review
  if (!review) return null
  if (review.violation) return { label: '违规', class: 'bg-hot/10 text-hot' }
  if (!review.relevant) return { label: '不相关', class: 'bg-warn/10 text-warn' }
  return { label: `AI ${review.quality_score}`, class: 'bg-ok/10 text-ok' }
}

function visibilityLabel(item: ContentItem) {
  if (item.hidden && item.manual_hidden === false) return '审核下架'
  if (item.manual_hidden != null) return item.manual_hidden ? '人工下架' : '人工展示'
  return item.hidden ? '已下架' : item.raw_only ? '仅原文' : '展示中'
}

async function toggleHidden(item: ContentItem, hidden: boolean | null = !item.hidden) {
  if (busyId.value) return
  busyId.value = item.id
  try {
    const data = await api<{ hidden: boolean, manual_hidden: boolean | null }>(`/api/admin/contents/${item.id}/visibility`, {
      method: 'PATCH',
      body: { hidden },
    })
    item.hidden = data.hidden
    item.manual_hidden = data.manual_hidden
    if (hidden !== null) item.raw_only = false
    if (hidden === null) toast.ok('已恢复自动审核，下次审核时更新展示状态')
    else toast.ok(data.hidden ? `已下架 #${item.id}` : `已恢复展示 #${item.id}`)
    if ((hiddenOnly.value && !data.hidden) || (manualOnly.value && hidden === null)) await refresh()
  } catch (exc: any) {
    toast.err(`操作失败：${exc?.message ?? exc}`)
  } finally {
    busyId.value = null
  }
}

async function deleteContent(item: ContentItem) {
  if (busyId.value) return
  if (!window.confirm(`确定彻底删除 #${item.id}「${item.title || item.external_id}」？该操作不可恢复。`)) return
  busyId.value = item.id
  try {
    await api(`/api/admin/contents/${item.id}`, { method: 'DELETE' })
    toast.ok(`已删除 #${item.id}`)
    await refresh()
  } catch (exc: any) {
    toast.err(`删除失败：${exc?.message ?? exc}`)
  } finally {
    busyId.value = null
  }
}

// 编辑：产生新版本，不改写历史
const editing = ref<ContentItem | null>(null)
const editTitle = ref('')
const editText = ref('')
const editSaving = ref(false)

async function openEdit(item: ContentItem) {
  if (busyId.value) return
  busyId.value = item.id
  try {
    const detail = await api<{ title: string | null; text: string | null; version: number | null }>(`/api/admin/contents/${item.id}/detail`)
    editing.value = { ...item, version: detail.version }
    editTitle.value = detail.title ?? ''
    editText.value = detail.text ?? ''
  } catch (exc: any) {
    toast.err(`读取失败：${exc?.data?.detail ?? exc?.message ?? exc}`)
  } finally {
    busyId.value = null
  }
}

async function saveEdit() {
  if (!editing.value || editSaving.value) return
  editSaving.value = true
  try {
    const data = await api<{ version: number }>(`/api/admin/contents/${editing.value.id}`, {
      method: 'PATCH',
      body: { title: editTitle.value, text: editText.value, base_version: editing.value.version },
    })
    toast.ok(`#${editing.value.id} 已修订为 v${data.version}`)
    editing.value = null
    await refresh()
  } catch (exc: any) {
    toast.err(exc?.data?.detail ?? `保存失败：${exc?.message ?? exc}`)
  } finally {
    editSaving.value = false
  }
}

async function rereview(item: ContentItem) {
  if (busyId.value) return
  busyId.value = item.id
  try {
    await api(`/api/admin/contents/${item.id}/review`, { method: 'POST' })
    toast.ok(item.manual_hidden == null ? `#${item.id} 已加入重审队列` : '已加入重审队列，保留人工决定，违规内容仍会下架')
  } catch (exc: any) {
    toast.err(`提交失败：${exc?.data?.detail ?? exc?.message ?? exc}`)
  } finally {
    busyId.value = null
  }
}
</script>

<template>
  <div class="space-y-6">
    <div class="wall-heading flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1 class="text-2xl font-bold">内容管理</h1>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <button type="button" class="rounded-md border border-line px-3 py-2 text-sm hover:bg-chip" :aria-expanded="showShareForm" @click="toggleShareForm">
          {{ showShareForm ? '收起录入' : '收录小黑盒帖子' }}
        </button>
        <input
          v-model="q"
          placeholder="标题关键词"
          class="input w-44 px-3 py-2 text-sm"
          @keyup.enter="page = 1; refresh()"
        >
        <select
          v-model="tierFilter"
          class="select px-3 py-2 text-sm"
        >
          <option value="">全部策略</option>
          <option v-for="(tier, key) in TIER_META" :key="key" :value="key">{{ tier.label }}</option>
        </select>
        <select
          v-model="communityFilter"
          class="select px-3 py-2 text-sm"
        >
          <option value="">全部分区</option>
          <option v-for="c in adminCommunities" :key="c.key" :value="c.key">{{ c.label }}</option>
        </select>
        <select
          v-model="reviewFilter"
          class="select px-3 py-2 text-sm"
        >
          <option value="">全部审核结果</option>
          <option value="violation">违规</option>
          <option value="irrelevant">不相关</option>
          <option value="ok">正常</option>
        </select>
        <select
          v-model="platform"
          class="select px-3 py-2 text-sm"
        >
          <option value="">全部平台</option>
          <option v-for="(label, value) in platformLabels" :key="value" :value="value">{{ label }}</option>
        </select>
        <label class="inline-flex cursor-pointer items-center gap-1.5 text-sm text-ink-2">
          <input v-model="hiddenOnly" type="checkbox" class="checkbox">
          仅看已下架
        </label>
        <label class="inline-flex cursor-pointer items-center gap-1.5 text-sm text-ink-2">
          <input v-model="manualOnly" type="checkbox" class="checkbox">
          仅看人工决定
        </label>
        <button class="btn-primary px-4 py-2 text-sm" :disabled="loading" @click="applyFilters">
          {{ loading ? '查询中…' : '查询' }}
        </button>
        <button
          v-if="communityFilter && !topicPartitions.some(c => c.key === communityFilter)"
          class="cursor-pointer rounded-md border border-brand/40 px-4 py-2 text-sm text-brand-ink transition-colors hover:bg-brand-soft disabled:cursor-not-allowed disabled:opacity-50"
          :disabled="rereviewBusy || loading"
          title="按分区重新审核，每批最多 500 条"
          @click="rereviewCommunity"
        >
          {{ rereviewBusy ? '重审入队中…' : reviewAfter ? '继续重审下一批' : '重审本分区' }}
        </button>
      </div>
    </div>

    <section v-if="showShareForm" class="panel p-4">
      <form v-if="topicPartitions.length" class="grid gap-3 sm:grid-cols-2" @submit.prevent="addShare">
        <label class="grid gap-1 text-sm">
          主题流分区
          <select v-model="share.community" class="select px-3 py-2" required>
            <option v-for="c in topicPartitions" :key="c.key" :value="c.key">{{ c.label }}</option>
          </select>
        </label>
        <label class="grid gap-1 text-sm">
          公开分享链接
          <input v-model.trim="share.url" type="url" class="input px-3 py-2" maxlength="512" required>
        </label>
        <label class="grid gap-1 text-sm">
          原帖标题
          <input v-model.trim="share.title" class="input px-3 py-2" maxlength="240" required>
        </label>
        <label class="grid gap-1 text-sm">
          原作者昵称
          <input v-model.trim="share.author" class="input px-3 py-2" maxlength="64" required>
        </label>
        <label class="grid gap-1 text-sm">
          点赞数（可选）
          <input v-model="share.like" type="number" min="0" max="2147483647" class="input px-3 py-2">
        </label>
        <label class="grid gap-1 text-sm">
          评论数（可选）
          <input v-model="share.reply" type="number" min="0" max="2147483647" class="input px-3 py-2">
        </label>
        <button type="submit" class="btn-primary justify-self-start px-4 py-2 text-sm" :disabled="addingShare">
          {{ addingShare ? '正在收录…' : '收录帖子' }}
        </button>
      </form>
      <NuxtLink v-else to="/admin/targets" class="link text-sm">先创建一个主题流分区</NuxtLink>
    </section>

    <p v-if="error" class="panel px-4 py-3 text-sm text-red-600 dark:text-red-400">{{ error }}</p>

    <div class="panel overflow-x-auto">
      <table class="block w-full text-sm lg:table">
        <thead class="hidden whitespace-nowrap lg:table-header-group">
          <tr class="border-b border-line-soft text-left text-xs text-muted dark:border-line">
            <th class="px-4 py-2.5 font-medium">标题</th>
            <th class="px-4 py-2.5 font-medium">平台与策略</th>
            <th class="px-4 py-2.5 font-medium">审核与展示</th>
            <th class="px-4 py-2.5 font-medium">采集</th>
            <th class="px-4 py-2.5 font-medium">指标</th>
            <th class="px-4 py-2.5 font-medium">操作</th>
          </tr>
        </thead>
        <tbody class="block lg:table-row-group">
          <tr v-for="item in items" :key="item.id" class="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-2 border-b border-line-soft px-4 py-3 last:border-0 lg:table-row lg:p-0">
            <td class="col-span-2 min-w-0 lg:max-w-64 lg:px-4 lg:py-2.5">
              <a v-if="item.url" :href="item.url" target="_blank" rel="noopener" class="link block truncate font-medium">{{ item.title || item.external_id }}</a>
              <span v-else class="block truncate">{{ item.title || item.external_id }}</span>
              <span class="mono text-xs text-faint">v{{ item.version ?? '?' }} · {{ item.external_id }}</span>
              <div
                v-if="item.platform === 'bilibili' && item.content_type === 'video' && /^BV[\da-zA-Z]{10}$/.test(item.external_id)"
                class="mt-1 flex flex-wrap items-center gap-1.5 text-xs"
              >
                <button type="button" class="link whitespace-nowrap" @click="subtitleItem = item">查看字幕</button>
                <span
                  v-if="item.subtitle_fetched_at"
                  class="chip bg-ok/10 text-ok"
                  :title="`最后获取 ${fmtTime(item.subtitle_fetched_at)}`"
                >已缓存</span>
              </div>
              <p v-if="item.review?.reason" class="mt-0.5 truncate text-xs text-faint" :title="item.review.reason">AI：{{ item.review.reason }}</p>
            </td>
            <td class="text-xs text-ink-2 lg:whitespace-nowrap lg:px-4 lg:py-2.5">
              {{ platformLabels[item.platform] ?? item.platform }}
              <span class="chip ml-1 whitespace-nowrap" :class="badgeOf(item.community)">{{ shortOf(item.community) }}</span>
              <p class="mt-1 text-muted" :title="(item.matched_keywords || []).join('、')">{{ tierLabel(item.tier) }}</p>
            </td>
            <td class="whitespace-nowrap lg:px-4 lg:py-2.5">
              <span v-if="item.platform === 'xiaoheihe'" class="text-xs text-muted">公开原帖</span>
              <span
                v-else-if="reviewBadge(item)"
                class="inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-medium"
                :class="reviewBadge(item)!.class"
                :title="item.review?.reason ?? undefined"
              >{{ reviewBadge(item)!.label }}</span>
              <span v-else class="text-xs text-faint">未审核</span>
              <div class="mt-1 flex items-center gap-1 text-xs" :class="item.hidden ? 'text-muted' : 'text-brand-ink'">
                <LockKeyhole v-if="item.manual_hidden != null" :size="12" />{{ visibilityLabel(item) }}
              </div>
            </td>
            <td class="mono whitespace-nowrap text-xs text-muted lg:px-4 lg:py-2.5">
              {{ fmtTime(item.collected_at) }}
              <p v-if="item.published_at && item.published_at > item.collected_at" class="text-xs text-warn">
                来源时间晚于采集时间 · {{ fmtTime(item.published_at) }}
              </p>
            </td>
            <td class="mono min-w-0 text-xs text-ink-2 max-lg:col-start-1 max-lg:row-start-4 lg:whitespace-nowrap lg:px-4 lg:py-2.5">{{ metricText(item.latest_metrics) }}</td>
            <td class="whitespace-nowrap max-lg:col-start-2 max-lg:row-span-2 max-lg:row-start-3 lg:px-4 lg:py-2.5">
              <div class="flex items-center gap-1">
                <button
                  type="button" :disabled="busyId !== null" :aria-busy="busyId === item.id"
                  class="rounded-lg border border-line px-2.5 py-1.5 text-xs text-ink-2 hover:bg-chip disabled:opacity-40"
                  @click="toggleHidden(item)"
                >{{ busyId === item.id ? '处理中…' : item.hidden ? '恢复' : '下架' }}</button>
                <DropdownMenuRoot :modal="false">
                  <DropdownMenuTrigger as-child>
                    <button type="button" :disabled="busyId !== null" :aria-label="`更多操作 · ${item.title || item.external_id}`" class="grid size-8 place-items-center rounded-lg text-muted hover:bg-chip hover:text-ink disabled:opacity-40">
                      <MoreHorizontal :size="16" />
                    </button>
                  </DropdownMenuTrigger>
                  <DropdownMenuPortal>
                    <DropdownMenuContent align="end" :side-offset="5" :collision-padding="10" class="popover sd-menu-content z-50 w-44 p-1 text-ink-2">
                      <DropdownMenuItem :class="menuItem" @select="openEdit(item)"><Pencil :size="14" />修订内容</DropdownMenuItem>
                      <DropdownMenuItem v-if="item.manual_hidden != null" :class="menuItem" @select="toggleHidden(item, null)">
                        <UnlockKeyhole :size="14" />恢复自动审核
                      </DropdownMenuItem>
                      <DropdownMenuItem v-if="item.version && item.platform !== 'xiaoheihe' && !topicPartitions.some(c => c.key === item.community)" :class="menuItem" @select="rereview(item)">
                        <RotateCw :size="14" />重新审核
                      </DropdownMenuItem>
                      <DropdownMenuSeparator class="my-1 h-px bg-line-soft" />
                      <DropdownMenuItem :class="[menuItem, 'text-hot']" @select="deleteContent(item)"><Trash2 :size="14" />彻底删除</DropdownMenuItem>
                    </DropdownMenuContent>
                  </DropdownMenuPortal>
                </DropdownMenuRoot>
              </div>
            </td>
          </tr>
          <tr v-if="items.length === 0 && !loading">
            <td colspan="6" class="px-4 py-10 text-center text-sm text-faint">
              没有符合条件的内容
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-if="totalPages > 1" class="flex items-center justify-center gap-4 text-sm">
      <button
        class="rounded-md border border-line px-3 py-1.5 disabled:opacity-40"
        :disabled="page <= 1"
        @click="page--"
      >
        上一页
      </button>
      <span class="mono">{{ page }} / {{ totalPages }}</span>
      <button
        class="rounded-md border border-line px-3 py-1.5 disabled:opacity-40"
        :disabled="page >= totalPages"
        @click="page++"
      >
        下一页
      </button>
    </div>

    <!-- 编辑弹层 -->
    <AdminVideoSubtitles v-if="subtitleItem" :item="subtitleItem" @cached="updateSubtitleTime" @close="subtitleItem = null" />
    <div v-if="editing" class="fixed inset-0 z-50 grid place-items-center bg-ink/40 p-4" @click.self="!editSaving && (editing = null)">
      <div role="dialog" aria-modal="true" aria-labelledby="revision-heading" class="panel max-h-[calc(100dvh-2rem)] w-full max-w-2xl overflow-y-auto p-5">
        <h2 id="revision-heading" class="text-sm font-semibold">修订内容 #{{ editing.id }}（保存后产生新版本，历史保留）</h2>
        <label for="revision-title" class="mt-3 block text-xs font-medium text-muted">标题</label>
        <input
          id="revision-title" v-model="editTitle" :disabled="editSaving"
          class="input mt-1 w-full px-3 py-2 text-sm"
        >
        <label for="revision-text" class="mt-3 block text-xs font-medium text-muted">正文</label>
        <textarea
          id="revision-text" v-model="editText" :disabled="editSaving"
          rows="8"
          class="textarea mt-1 w-full px-3 py-2 text-sm"
        />
        <div class="mt-4 flex justify-end gap-2">
          <button class="rounded-md border border-line px-4 py-2 text-sm" :disabled="editSaving" @click="editing = null">取消</button>
          <button class="btn-primary px-4 py-2 text-sm" :disabled="editSaving" @click="saveEdit">
            {{ editSaving ? '保存中…' : '保存新版本' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
