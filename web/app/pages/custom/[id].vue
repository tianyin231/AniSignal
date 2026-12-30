<script setup lang="ts">
import { Bell, ExternalLink, RefreshCw, Settings2 } from 'lucide-vue-next'
import type { SteamPulseApp } from '~/composables/usePublicApi'
import { apiErrorDetail } from '~/utils/api-errors'
import { customFeedBadge, customKindLabel, STEAM_MONITOR, WEB_PAGE_MONITOR, XIAOHEIHE_ACCOUNT_MONITOR, XIAOHEIHE_MONITOR } from '~/utils/custom-feeds'
import { PAGE_ALERT_LABELS, platformLabel, type PageAlertWhen } from '~/utils/lexicon'
import { imageSrcset, imageUrl } from '~/utils/image'
import { fmtShort, relativeTime, toTimestamp } from '~/utils/schedule'
import { hangClass } from '~/utils/text'

interface CustomItem {
  id: number
  title: string | null
  url: string | null
  cover: string | null
  author_name: string | null
  view: number
  content_type: string
  platform: string
  published_at: string | null
  change_label?: string | null
  change_lines?: string[]
  notify_eligible?: boolean
  matched_terms?: string[]
  alert_when?: PageAlertWhen
}
interface CustomFeedDetail {
  id: number
  name: string
  kind: string
  platform: string
  target_value: string
  target_label: string
  description: string
  source_url: string | null
  min_views: number
  is_public: boolean
  owner_name: string | null
  site_managed: boolean
  community?: string | null
  item_count: number | null
  total: number
  enabled: boolean
  status: string
  is_owner: boolean
  steam_pulse?: SteamPulseApp | null
  items: CustomItem[]
}
interface FeedCard { id: number, name: string, platform: string, item_count: number, target_label: string, target_value: string }

const route = useRoute()
const router = useRouter()
const feedId = computed(() => Number(route.params.id))
const page = computed(() => Math.max(1, Number(route.query.page) || 1))
const alertsOnly = computed(() => route.query.alerts === '1')
function showAlerts(enabled: boolean) {
  router.replace({ query: { ...route.query, alerts: enabled ? '1' : undefined, page: undefined } })
}
const pageSize = 30
const now = useState('custom-reference-time', () => Date.now())
const { api } = usePublicApi()
const forwardedHeaders = useRequestHeaders(['cookie'])
const { error, data, status, refresh } = await useLazyAsyncData(
  () => `custom-feed-${feedId.value}-${page.value}-${alertsOnly.value}`,
  async (_app, { signal }) => {
    try {
      return await api<CustomFeedDetail>(`/api/custom/feeds/${feedId.value}`, {
        headers: forwardedHeaders, signal, query: { page: page.value, page_size: pageSize, alerts_only: alertsOnly.value },
      })
    } catch (exc: any) {
      if (exc?.status === 404) return null
      throw exc
    }
  },
)
const { data: others } = useLazyAsyncData('custom-feeds-sidebar', (_app, { signal }) =>
  api<{ items: FeedCard[] }>('/api/custom/feeds', { signal, query: { page: 1, page_size: 8 } }))

const prevDetail = shallowRef<CustomFeedDetail | null>(data.value ?? null)
watch(data, (val) => {
  if (val !== undefined) prevDetail.value = val
})
watch(feedId, () => {
  prevDetail.value = null
})
// 切换筛选或翻页时保留当前监控外壳，避免整页闪回骨架屏；切换监控或 404 时立即清空。
const detail = computed(() => (data.value !== undefined ? data.value : prevDetail.value))

if (detail.value?.community) await navigateTo({ path: '/', query: { community: detail.value.community } }, { redirectCode: 301 })
watch(() => detail.value?.community, (community) => {
  if (community) navigateTo({ path: '/', query: { community } }, { replace: true })
})

useSeoMeta({ title: () => `${detail.value?.name ?? '定制监控'} · 定制监控 · AniSignal` })

const badge = computed(() => customFeedBadge(detail.value?.platform ?? ''))
const totalPages = computed(() => Math.max(1, Math.ceil((detail.value?.total ?? 0) / pageSize)))
function goPage(value: number) {
  router.replace({ query: { ...route.query, page: value > 1 ? value : undefined } })
  window.scrollTo({ top: 0, behavior: 'smooth' })
}
const triggering = ref(false)
const triggerMsg = ref('')
async function triggerCollect() {
  if (!detail.value || triggering.value) return
  triggering.value = true
  triggerMsg.value = ''
  try {
    await $fetch(`/api/account/custom-feeds/${detail.value.id}/collect`, { method: 'POST' })
    triggerMsg.value = '已加入采集队列，稍后刷新查看最新条目'
  } catch (exc) {
    triggerMsg.value = apiErrorDetail(exc, '手动刷新失败')
  } finally {
    triggering.value = false
  }
}
const rows = computed(() => (detail.value?.items ?? []).map((item) => {
  const ts = toTimestamp(item.published_at)
  return {
    ...item,
    platformLabel: platformLabel(item.platform),
    views: item.view ? `${item.view.toLocaleString('zh-CN')} ${item.content_type === 'notice' || item.content_type === 'post' ? '阅读' : '播放'}` : '',
    time: Number.isFinite(ts) ? relativeTime(ts, now.value) : '',
    exactTime: Number.isFinite(ts) ? fmtShort(ts) : '',
  }
}))
const latest = computed(() => (page.value === 1 ? rows.value[0]?.time : '') || '')
const stateChip = computed(() => {
  if (!detail.value) return null
  if (detail.value.status !== 'active') return { label: '管理员已停用', tone: 'bg-hot/10 text-hot' }
  if (!detail.value.enabled) return { label: '已暂停', tone: 'bg-chip text-muted' }
  return null
})
const sidebar = computed(() => (others.value?.items ?? []).filter(feed => feed.id !== feedId.value).slice(0, 6))
const emptyText = computed(() => {
  const d = detail.value
  if (!d) return ''
  if (d.total) return '这一页没有内容，请返回上一页。'
  if (alertsOnly.value) return '暂无符合提醒条件的变化'
  if (d.status !== 'active') return '该监控已被管理员停用。'
  return d.enabled ? '还没有抓到内容，监控会在后台持续抓取。' : '监控已暂停，恢复后会继续抓取。'
})
</script>

<template>
  <div class="space-y-4">
    <BackButton fallback="/custom" label="返回定制监控" />

    <div v-if="status === 'pending' && !detail" role="status" class="space-y-4">
      <span class="sr-only">正在加载监控详情…</span>
      <div class="sd-skeleton h-20 w-2/3 rounded-2xl" aria-hidden="true" />
      <UiSkeleton variant="feed" :rows="5" label="正在加载监控动态…" />
    </div>
    <section v-else-if="error || !detail" class="panel px-5 py-14 text-center">
      <p class="text-sm text-muted">{{ error ? '监控暂时加载失败，请稍后刷新。' : '监控不存在，或者是私有监控，需要登录所属账号后查看。' }}</p>
      <div class="mt-4 flex justify-center gap-3 text-sm">
        <button v-if="error" type="button" class="btn-primary h-9 px-4" @click="refresh()">重新加载</button>
        <NuxtLink to="/custom" class="link inline-flex h-9 items-center">浏览公开监控</NuxtLink>
      </div>
    </section>

    <template v-else>
      <section class="mb-2 flex flex-wrap items-start justify-between gap-4">
        <div class="wall-heading flex min-w-0 items-start gap-4">
          <span class="grid size-12 shrink-0 place-items-center rounded-2xl text-base font-bold text-white shadow-card" :class="badge.badge" :title="badge.label">{{ badge.short }}</span>
          <div class="min-w-0">
            <p v-if="detail.kind !== XIAOHEIHE_MONITOR.kind" class="mono text-xs tracking-wide text-muted">{{ customKindLabel(detail.kind) }} · {{ detail.target_label || detail.target_value }}</p>
            <h1 class="sd-page-title mt-1" :class="hangClass(detail.name)">{{ detail.name }}</h1>
            <div class="mt-2 flex flex-wrap items-center gap-2 text-xs text-muted">
              <span class="rounded px-1.5 py-0.5 font-medium" :class="detail.site_managed ? 'bg-brand-soft text-brand-ink' : 'bg-chip text-ink-2'">{{ detail.site_managed ? '站点维护' : detail.owner_name || '匿名用户' }}</span>
              <span v-if="!detail.is_public" class="rounded bg-chip px-1.5 py-0.5 font-medium text-ink-2">私有 · 仅自己可见</span>
              <span v-if="stateChip" class="rounded px-1.5 py-0.5 font-medium" :class="stateChip.tone">{{ stateChip.label }}</span>
              <span><span class="num text-sm font-bold text-ink">{{ detail.total.toLocaleString('zh-CN') }}</span> 条</span>
              <span v-if="latest">· 最新一条 {{ latest }}</span>
            </div>
          </div>
        </div>
        <div class="flex flex-wrap gap-2">
          <a v-if="detail.source_url" :href="detail.source_url" target="_blank" rel="noopener" class="sd-press inline-flex h-10 items-center gap-1.5 rounded-xl border border-line bg-card px-3.5 text-sm font-medium text-ink-2 transition-colors hover:text-ink md:h-9">
            <ExternalLink :size="14" /> {{ detail.kind === XIAOHEIHE_ACCOUNT_MONITOR.kind ? '打开小黑盒主页' : detail.kind === STEAM_MONITOR.kind ? '打开 Steam 商店' : detail.platform === 'web_page' ? '打开目标网页' : detail.platform === 'github' ? '打开 GitHub 仓库' : '源地址' }}
          </a>
          <NuxtLink v-if="detail.kind === XIAOHEIHE_MONITOR.kind" to="/contents?community=xiaoheihe" class="sd-press inline-flex h-10 items-center rounded-xl border border-line bg-card px-3.5 text-sm font-medium text-ink-2 hover:text-ink md:h-9">
            小黑盒分区
          </NuxtLink>
          <button
            v-if="detail.kind !== XIAOHEIHE_MONITOR.kind && detail.is_owner && detail.enabled && detail.status === 'active'"
            type="button"
            class="sd-press inline-flex h-10 items-center gap-1.5 rounded-xl border border-line bg-card px-3.5 text-sm font-medium text-ink-2 transition-colors hover:bg-chip hover:text-ink disabled:opacity-50 md:h-9"
            :disabled="triggering"
            @click="triggerCollect"
          >
            <RefreshCw :size="14" /> {{ triggering ? '排队中…' : '立即采集' }}
          </button>
          <NuxtLink v-if="detail.is_owner" to="/account?tab=custom" class="btn-primary sd-press inline-flex h-10 items-center gap-1.5 !rounded-xl px-3.5 md:h-9">
            <Settings2 :size="15" /> 管理监控
          </NuxtLink>
        </div>
      </section>
      <p v-if="triggerMsg" class="mb-4 rounded-xl bg-chip px-3.5 py-2 text-xs text-ink-2">{{ triggerMsg }}</p>

      <div class="sd-detail">
        <section class="panel min-w-0 overflow-clip" aria-label="监控内容">
          <div v-if="detail.is_owner && detail.kind === WEB_PAGE_MONITOR.kind" role="group" aria-label="变更记录" class="flex gap-4 border-b border-line-soft px-4 text-sm font-medium sm:px-5">
            <button type="button" :aria-pressed="!alertsOnly" class="border-b-2 py-3" :class="alertsOnly ? 'border-transparent text-muted' : 'border-brand text-brand-ink'" @click="showAlerts(false)">全部记录</button>
            <button type="button" :aria-pressed="alertsOnly" class="inline-flex items-center gap-1 border-b-2 py-3" :class="alertsOnly ? 'border-brand text-brand-ink' : 'border-transparent text-muted'" @click="showAlerts(true)">
              <Bell :size="14" />符合条件
            </button>
          </div>
          <div class="sd-rows-2">
            <article v-for="item in rows" :key="item.id" class="sd-feed-row group flex gap-3.5 border-b border-line-soft px-4 py-4 transition-colors last:border-0 hover:bg-line-soft/70 sm:gap-6 sm:px-5 sm:py-[18px]">
              <div class="min-w-0 flex-1">
                <p class="flex min-w-0 items-center gap-1.5 text-[13px] leading-5 text-muted">
                  <span class="font-medium text-ink-2">{{ item.platformLabel }}</span>
                  <span v-if="item.author_name" class="truncate before:mr-1.5 before:content-['·']">{{ item.author_name }}</span>
                  <span v-if="item.time" class="shrink-0 whitespace-nowrap tabular-nums text-faint before:mr-1.5 before:content-['·']" :title="item.exactTime">{{ item.time }}</span>
                </p>
                <a v-if="item.url" :href="item.url" target="_blank" rel="noopener" class="mt-1 line-clamp-2 block text-pretty text-[17px] font-semibold leading-[1.4] text-ink transition-colors group-hover:text-brand-ink" :class="hangClass(item.title || item.url)">
                  {{ item.title || item.url }}
                </a>
                <p v-else class="mt-1 line-clamp-2 text-pretty text-[17px] font-semibold leading-[1.4] text-ink" :class="hangClass(item.title)">{{ item.title }}</p>
                <p v-if="item.views" class="mt-1.5 text-[13px] text-muted">{{ item.views }}</p>
                <p v-if="item.alert_when && item.notify_eligible && item.matched_terms?.length" class="mt-2 flex items-start gap-1.5 break-words text-xs font-medium text-brand-ink">
                  <Bell :size="13" class="mt-px shrink-0" /><span class="min-w-0">{{ PAGE_ALERT_LABELS[item.alert_when] }} · {{ item.matched_terms.join('、') }}</span>
                </p>
                <ul v-if="item.change_lines?.length" class="mt-2 space-y-1 rounded-xl bg-chip/70 px-3 py-2 text-xs leading-relaxed text-ink-2">
                  <li v-for="(line, idx) in item.change_lines" :key="idx" class="break-words">{{ line }}</li>
                </ul>
              </div>
              <a
                v-if="item.cover"
                :href="item.url ?? undefined"
                target="_blank"
                rel="noopener"
                tabindex="-1"
                aria-hidden="true"
                class="aspect-[4/3] w-[108px] shrink-0 self-start overflow-hidden rounded-xl bg-chip sm:aspect-[16/10] sm:w-[160px]"
              >
                <img
                  referrerpolicy="no-referrer"
                  loading="lazy"
                  sizes="(min-width: 640px) 160px, 108px"
                  :srcset="imageSrcset(item.cover, [160, 320])"
                  :src="imageUrl(item.cover, 320)"
                  alt=""
                  decoding="async"
                  class="sd-tile-img size-full object-cover"
                >
              </a>
            </article>
          </div>
          <p v-if="!rows.length" class="px-5 py-16 text-center text-sm text-muted">{{ emptyText }}</p>
          <PagerBar v-if="detail.total" :page="page" :pages="totalPages" :total="detail.total" @go="goPage" />
        </section>

        <aside class="space-y-4 lg:sticky lg:top-[88px]">
          <SteamPulseCard v-if="detail.steam_pulse" :apps="[detail.steam_pulse]" />
          <section class="panel p-5" aria-labelledby="about-title">
            <h2 id="about-title" class="text-[17px] font-bold text-ink">关于此监控</h2>
            <p v-if="detail.description" class="mt-2 text-[13px] leading-relaxed text-muted">{{ detail.description }}</p>
            <dl class="mt-3 divide-y divide-line-soft border-t border-line-soft text-[13px]">
              <div class="flex justify-between gap-3 py-2"><dt class="text-muted">类型</dt><dd class="text-ink-2">{{ customKindLabel(detail.kind) }}</dd></div>
              <div v-if="detail.kind !== XIAOHEIHE_MONITOR.kind" class="flex justify-between gap-3 py-2"><dt class="text-muted">监控对象</dt><dd class="min-w-0 truncate text-ink-2">{{ detail.target_label || detail.target_value }}</dd></div>
              <div v-if="detail.min_views > 0" class="flex justify-between gap-3 py-2"><dt class="text-muted">播放量门槛</dt><dd class="num text-ink-2">≥ {{ detail.min_views.toLocaleString('zh-CN') }}</dd></div>
              <div class="flex justify-between gap-3 py-2"><dt class="text-muted">维护者</dt><dd class="text-ink-2">{{ detail.site_managed ? 'AniSignal' : detail.owner_name || '匿名用户' }}</dd></div>
            </dl>
          </section>
          <section v-if="sidebar.length" class="panel px-5 pb-2 pt-4" aria-labelledby="others-title">
            <header class="flex items-center justify-between">
              <h2 id="others-title" class="text-[17px] font-bold text-ink">其他公开监控</h2>
              <NuxtLink to="/custom" class="link text-[13px]">全部</NuxtLink>
            </header>
            <ul class="mt-2">
              <li v-for="feed in sidebar" :key="feed.id" class="border-t border-line-soft">
                <NuxtLink :to="`/custom/${feed.id}`" class="group flex items-center gap-3 py-2.5">
                  <span class="grid size-7 shrink-0 place-items-center rounded-lg text-[10px] font-bold text-white" :class="customFeedBadge(feed.platform).badge">{{ customFeedBadge(feed.platform).short }}</span>
                  <span class="min-w-0 flex-1 truncate text-sm text-ink-2 group-hover:text-brand-ink">{{ feed.name }}</span>
                  <span class="num shrink-0 text-xs text-faint">{{ feed.item_count }}</span>
                </NuxtLink>
              </li>
            </ul>
          </section>
        </aside>
      </div>
    </template>
  </div>
</template>
