<script setup lang="ts">
import { Pause, Play, Plus, RefreshCw } from 'lucide-vue-next'
import type { CustomFeedRow, CustomQuota } from '~/composables/useAccountCenter'
import { apiErrorDetail } from '~/utils/api-errors'
import { customFeedBadge, customKindLabel } from '~/utils/custom-feeds'
import { loginRoute } from '~/utils/safe-redirect'
import { relativeTime, toTimestamp } from '~/utils/schedule'

useSeoMeta({ title: '定制监控 · AniSignal', description: '支持 B 站、RSS 订阅、网页监测、GitHub / GitCode、YouTube、Steam 与小黑盒，按需启停并推送更新。' })

interface CustomFeedCard {
  id: number
  name: string
  kind: string
  platform: string
  target_value: string
  target_label: string
  description: string
  item_count: number
  owner_name: string | null
  site_managed: boolean
  latest_at: string | null
  latest_items?: { title: string | null, url: string | null, published_at: string | null }[]
}

const { api } = usePublicApi()
const route = useRoute()
const router = useRouter()
const pageSize = 30
// 后端公开列表的分页上界是 10000（MAX_PAGE_OFFSET），折算成页数后前后端一致
const MAX_PAGE = Math.floor(10_000 / pageSize) + 1
const page = computed(() => Math.min(MAX_PAGE, Math.max(1, Number(route.query.page) || 1)))
const now = useState('custom-reference-time', () => Date.now())

const { data, status, error, refresh } = await useLazyAsyncData(
  () => `custom-feeds-${page.value}`,
  (_app, { signal }) => api<{ items: CustomFeedCard[], total: number }>('/api/custom/feeds', { signal, query: { page: page.value, page_size: pageSize } }),
  { watch: [page] },
)
const items = computed(() => (data.value?.items ?? []).map((feed) => {
  const latest = toTimestamp(feed.latest_at)
  return {
    ...feed,
    badge: customFeedBadge(feed.platform),
    kindLabel: customKindLabel(feed.kind),
    updated: Number.isFinite(latest) ? `${relativeTime(latest, now.value)}更新` : '等待首次采集',
    previews: (feed.latest_items ?? []).map(item => ({ ...item, time: relativeTime(toTimestamp(item.published_at), now.value) })),
  }
}))
const totalPages = computed(() => Math.min(MAX_PAGE, Math.max(1, Math.ceil((data.value?.total ?? 0) / pageSize))))
const itemTotal = computed(() => (data.value?.items ?? []).reduce((sum, feed) => sum + feed.item_count, 0))
const lastUpdate = computed(() => {
  const latest = Math.max(...(data.value?.items ?? []).map(feed => toTimestamp(feed.latest_at)).filter(Number.isFinite))
  return Number.isFinite(latest) ? relativeTime(latest, now.value) : ''
})
const goPage = (p: number) => router.replace({ query: { ...route.query, page: p > 1 ? String(p) : undefined } })

// 侧栏"我的监控"：登录后读取自己的监控（含私有）
const { user, loaded } = useAuth()
const mine = ref<CustomFeedRow[] | null>(null)
const quota = ref<CustomQuota | null>(null)
watch(user, async (value) => {
  if (!value) {
    mine.value = quota.value = null
    return
  }
  try {
    [mine.value, quota.value] = await Promise.all([
      $fetch<CustomFeedRow[]>('/api/account/custom-feeds'),
      $fetch<CustomQuota>('/api/account/custom-quota'),
    ])
  } catch {
    mine.value = []
  }
}, { immediate: import.meta.client })
const manageTo = '/account?tab=custom'
const createTo = '/account?tab=custom&create=1'
const mineBusyId = ref<number | null>(null)
const mineNotice = ref<{ tone: 'ok' | 'error'; text: string } | null>(null)

async function toggleMine(row: CustomFeedRow) {
  if (mineBusyId.value || row.status !== 'active') return
  mineBusyId.value = row.id
  mineNotice.value = null
  try {
    await $fetch(`/api/account/custom-feeds/${row.id}`, { method: 'PATCH', body: { enabled: !row.enabled } })
    row.enabled = !row.enabled
    mineNotice.value = { tone: 'ok', text: row.enabled ? `已恢复「${row.name}」` : `已暂停「${row.name}」` }
  } catch (exc) {
    mineNotice.value = { tone: 'error', text: apiErrorDetail(exc, '状态切换失败') }
  } finally {
    mineBusyId.value = null
  }
}

async function refreshMine(row: CustomFeedRow) {
  if (mineBusyId.value || !row.enabled || row.status !== 'active') return
  mineBusyId.value = row.id
  mineNotice.value = null
  try {
    await $fetch(`/api/account/custom-feeds/${row.id}/collect`, { method: 'POST' })
    mineNotice.value = { tone: 'ok', text: `「${row.name}」已加入采集队列` }
  } catch (exc) {
    mineNotice.value = { tone: 'error', text: apiErrorDetail(exc, '手动刷新失败') }
  } finally {
    mineBusyId.value = null
  }
}
</script>

<template>
  <div>
    <PageHead title="定制监控" :count="data?.total" inline>
      <p v-if="items.length" class="wall-surface mr-2 text-[13px] text-muted max-md:hidden">
        已收录 <span class="num font-semibold text-ink-2">{{ itemTotal.toLocaleString('zh-CN') }}</span> 条<template v-if="lastUpdate"> · {{ lastUpdate }}更新</template>
      </p>
      <NuxtLink :to="user ? createTo : loginRoute(createTo)" class="btn-primary sd-press inline-flex h-10 items-center gap-1.5 !rounded-xl px-4">
        <Plus :size="17" aria-hidden="true" />新建监控
      </NuxtLink>
    </PageHead>

    <div class="sd-detail">
      <div>
        <UiSkeleton v-if="status === 'pending' && !data" variant="reports" :rows="4" label="正在加载定制监控…" />
        <UiNotice v-else-if="error" tone="warn">
          监控列表暂时加载失败。<button type="button" class="ml-1 font-semibold underline" @click="refresh()">重新加载</button>
        </UiNotice>
        <div v-else-if="items.length" class="grid gap-3 sm:grid-cols-2 sm:gap-4 3xl:grid-cols-3">
          <NuxtLink v-for="feed in items" :key="feed.id" v-rise :to="`/custom/${feed.id}`" class="panel sd-press group flex flex-col p-4 sm:p-5">
            <div class="flex items-center gap-3">
              <span class="grid size-10 shrink-0 place-items-center rounded-xl text-[13px] font-bold text-white" :class="feed.badge.badge" :title="feed.badge.label">{{ feed.badge.short }}</span>
              <div class="min-w-0 flex-1">
                <h2 class="truncate text-[17px] font-bold text-ink transition-colors group-hover:text-brand-ink">{{ feed.name }}</h2>
                <p class="truncate text-[13px] text-muted">{{ feed.kindLabel }} · {{ feed.target_label || feed.target_value }}</p>
              </div>
            </div>
            <!-- 有最新内容时直接看内容；说明只在还没有内容时补位 -->
            <ul v-if="feed.previews.length" class="mt-3 space-y-2 border-t border-line-soft pt-3" aria-label="最新内容">
              <li v-for="(item, index) in feed.previews" :key="index" class="flex items-baseline gap-3 text-[14px]">
                <span class="min-w-0 flex-1 truncate text-ink-2">{{ item.title || '（无标题）' }}</span>
                <span class="shrink-0 text-[13px] tabular-nums text-muted">{{ item.time }}</span>
              </li>
            </ul>
            <p v-else-if="feed.description" class="mt-3 line-clamp-2 text-[14px] leading-relaxed text-muted">{{ feed.description }}</p>
            <footer class="mt-auto flex items-center gap-1.5 pt-3.5 text-[13px] text-muted">
              <span class="shrink-0"><span class="num font-semibold text-ink-2">{{ feed.item_count }}</span> 条 · {{ feed.updated }}</span>
              <span class="ml-auto truncate" :class="{ 'font-medium text-brand-ink': feed.site_managed }" :title="feed.site_managed ? '由 AniSignal 维护，保留原始发布时间与原文链接' : undefined">{{ feed.site_managed ? '站点维护' : feed.owner_name || '匿名用户' }}</span>
            </footer>
          </NuxtLink>
        </div>
        <MonitorScenarios v-else wide />
        <div v-if="totalPages > 1" class="panel mt-4 overflow-hidden"><PagerBar class="!border-t-0" :page="page" :pages="totalPages" :total="data?.total ?? 0" @go="goPage" /></div>
      </div>

      <!-- 手机上，已有监控的人先看到自己的监控 -->
      <aside class="space-y-4 lg:sticky lg:top-[88px]" :class="{ 'max-lg:order-first': mine?.length }">
        <section class="panel px-4 pb-4 pt-4 md:px-5" aria-labelledby="mine-title">
          <header class="flex items-center justify-between gap-3">
            <h2 id="mine-title" class="text-[17px] font-bold text-ink">我的监控</h2>
            <p v-if="quota && !quota.admitted" class="text-[13px] text-muted">尚未开通使用权限</p>
            <NuxtLink v-else-if="mine?.length" :to="manageTo" class="link text-[13px]">{{ quota ? `管理 ${quota.used} / ${quota.max_feeds}` : '管理' }}</NuxtLink>
          </header>

          <template v-if="loaded && user">
            <UiNotice v-if="mineNotice" :tone="mineNotice.tone" class="mt-3">{{ mineNotice.text }}</UiNotice>
            <ul v-if="mine?.length" class="-mb-2 mt-2">
              <li v-for="row in mine.slice(0, 6)" :key="row.id" class="flex items-center border-t border-line-soft py-1">
                <NuxtLink :to="`/custom/${row.id}`" class="group flex min-h-11 min-w-0 flex-1 items-center gap-2.5 text-[15px]">
                  <span class="size-2 shrink-0 rounded-full" :class="row.status !== 'active' ? 'bg-hot' : row.enabled ? 'bg-ok' : 'bg-faint'" aria-hidden="true" />
                  <span class="min-w-0 truncate font-medium text-ink transition-colors group-hover:text-brand-ink">{{ row.name }}</span>
                  <span v-if="!row.is_public" class="chip shrink-0 bg-chip text-muted">私有</span>
                  <span class="num ml-auto shrink-0 pr-1 text-[13px] text-muted">{{ row.item_count }}</span>
                </NuxtLink>
                <button
                  v-if="row.kind !== 'hot_posts'"
                  type="button"
                  class="sd-press grid size-10 shrink-0 place-items-center rounded-xl text-muted transition-colors hover:bg-chip hover:text-ink disabled:opacity-40 md:size-9"
                  :disabled="mineBusyId === row.id || !row.enabled || row.status !== 'active'"
                  :title="`立即刷新：${row.name}`"
                  :aria-label="`立即刷新：${row.name}`"
                  @click="refreshMine(row)"
                >
                  <RefreshCw :size="15" :class="{ 'animate-spin': mineBusyId === row.id }" aria-hidden="true" />
                </button>
                <button
                  type="button"
                  class="sd-press -mr-2 grid size-10 shrink-0 place-items-center rounded-xl text-muted transition-colors hover:bg-chip hover:text-ink disabled:opacity-40 md:size-9"
                  :disabled="mineBusyId === row.id || row.status !== 'active'"
                  :title="`${row.enabled ? '暂停' : '恢复'}：${row.name}`"
                  :aria-label="`${row.enabled ? '暂停' : '恢复'}：${row.name}`"
                  @click="toggleMine(row)"
                >
                  <Pause v-if="row.enabled" :size="15" aria-hidden="true" /><Play v-else :size="15" aria-hidden="true" />
                </button>
              </li>
            </ul>
            <p v-else-if="mine" class="mt-2 text-[14px] text-muted">还没有创建监控。</p>
          </template>
          <template v-else>
            <p class="mt-2 text-[14px] leading-relaxed text-muted">登录后可新建监控，随时启停或立即刷新，并选择仅自己可见或公开共享。</p>
            <NuxtLink :to="loginRoute('/custom')" class="sd-press mt-3 inline-flex h-10 items-center rounded-xl bg-brand-soft px-4 text-sm font-semibold text-brand-ink hover:bg-brand/20">登录 / 注册</NuxtLink>
          </template>
        </section>
        <MonitorScenarios v-if="items.length" :class="{ 'max-lg:hidden': mine?.length }" />
      </aside>
    </div>
  </div>
</template>
