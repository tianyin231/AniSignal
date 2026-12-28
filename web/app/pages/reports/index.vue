<script setup lang="ts">
import { ArrowRight, FileText, Sparkles } from 'lucide-vue-next'
import { communityClasses } from '~/composables/useGameSection'
import { REPORT_PERIOD_LABELS } from '~/utils/lexicon'
import { relativeTime, toTimestamp } from '~/utils/schedule'
import { hangClass } from '~/utils/text'

interface ReportSummary {
  id: number
  scope_type: 'community' | 'custom_bundle'
  scope_key: string
  scope_label: string
  period: 'daily' | 'weekly'
  period_key: string
  title: string
  overview: string
  item_count: number
  ai_generated: boolean
  created_at: string
}

interface CommunityPill {
  key: string
  label: string
  domain: string
  color: string
}

interface ReportsListResp {
  items: ReportSummary[]
  total: number
  communities: CommunityPill[]
}

useSeoMeta({
  title: '周期报告 · AniSignal',
  description: '按日或按周汇总各分区与个人定制监控的重点进展，支持站内精读与定时推送。',
})

const route = useRoute()
const router = useRouter()
const { api } = usePublicApi()
const { user } = useAuth()

const mine = computed(() => route.query.mine === '1' && !!user.value)
const period = computed(() => {
  const p = String(route.query.period ?? '')
  return p === 'daily' || p === 'weekly' ? p : ''
})
const scopeKey = computed(() => (mine.value ? '' : String(route.query.community ?? '')))
const now = useState('reports-reference-time', () => Date.now())
onMounted(() => { now.value = Date.now() })

const { data: rawData, pending, error, refresh } = await useAsyncData(
  () => `periodic-reports-${mine.value ? 'mine' : 'pub'}-${scopeKey.value}-${period.value}`,
  (_app, { signal }) => api<ReportsListResp>('/api/reports', {
    query: {
      scope_key: scopeKey.value || undefined,
      period: period.value || undefined,
      mine: mine.value || undefined,
      limit: 30,
    },
    signal,
  }),
  { watch: [mine, period, scopeKey] },
)
const data = useKeepPrevious(rawData)

const items = computed(() => data.value?.items ?? [])
const communities = computed(() => data.value?.communities ?? [])

const SOURCE_OPTIONS = [{ key: 'public', label: '公开分区' }, { key: 'mine', label: '我的定制报告' }]
const sourceModel = computed({
  get: () => (mine.value ? 'mine' : 'public'),
  set: value => setQuery(value === 'mine' ? { mine: '1', community: undefined } : { mine: undefined }),
})
const PERIOD_OPTIONS = [{ key: '', label: '全部周期' }, { key: 'daily', label: '日报' }, { key: 'weekly', label: '周报' }]
const periodModel = computed({
  get: () => period.value,
  set: value => setQuery({ period: value || undefined }),
})
const communityOptions = computed(() => [
  { key: '', label: '全部分区' },
  ...communities.value.map(c => ({ key: c.key, label: c.label, dot: communityClasses(c.color).dot })),
])
const communityModel = computed({
  get: () => scopeKey.value,
  set: value => setQuery({ community: value || undefined }),
})

function setQuery(patch: Record<string, string | undefined>) {
  const next: Record<string, string> = {}
  const merged = {
    mine: mine.value ? '1' : undefined,
    period: period.value || undefined,
    community: scopeKey.value || undefined,
    ...patch,
  }
  for (const [k, v] of Object.entries(merged)) {
    if (v) next[k] = v
  }
  router.replace({ path: '/reports', query: next })
}
</script>

<template>
  <div class="space-y-5">
    <section class="flex flex-wrap items-end justify-between gap-4">
      <div class="wall-heading">
        <p class="mono mb-1 text-xs tracking-wide text-muted">PERIODIC REPORTS</p>
        <h1 class="sd-page-title">周期报告</h1>
        <p class="mt-1.5 max-w-2xl text-sm leading-relaxed text-muted">按日或按周归档分区与定制监控的重点动态，支持邮件与 Webhook 定时送达。</p>
      </div>
      <NuxtLink
        to="/account?tab=notify#periodic-reports"
        class="btn-primary sd-press inline-flex h-10 shrink-0 items-center gap-1.5 !rounded-xl px-4 text-sm"
      >
        配置定时推送 <ArrowRight :size="15" aria-hidden="true" />
      </NuxtLink>
    </section>

    <section class="panel flex flex-wrap items-center gap-3 p-3.5 sm:p-4">
      <SegTabs v-if="user" v-model="sourceModel" :options="SOURCE_OPTIONS" label="报告来源" />
      <SegTabs v-model="periodModel" :options="PERIOD_OPTIONS" label="报告周期" />
      <FilterChips v-if="!mine && communities.length" v-model="communityModel" :options="communityOptions" label="分区筛选" class="max-w-full" />
    </section>

    <UiNotice v-if="error" tone="warn">
      报告列表加载失败。<button type="button" class="ml-2 font-semibold underline" @click="refresh()">重试</button>
    </UiNotice>

    <UiSkeleton v-else-if="pending && !items.length" variant="reports" :rows="4" label="正在加载周期报告…" />

    <div
      v-else-if="items.length"
      :key="`${mine}-${scopeKey}-${period}`"
      class="sd-slide grid gap-4 transition-opacity duration-200 md:grid-cols-2 xl:grid-cols-3"
      :class="{ 'opacity-65': pending }"
    >
      <NuxtLink
        v-for="row in items"
        :key="row.id"
        :to="`/reports/${row.id}`"
        class="panel sd-tile group flex flex-col p-5 hover:border-brand/50"
      >
        <div class="flex flex-wrap items-center gap-1.5 text-xs">
          <span class="rounded bg-brand-soft px-2 py-0.5 font-semibold text-brand-ink">
            {{ REPORT_PERIOD_LABELS[row.period] ?? row.period }}
          </span>
          <span class="rounded bg-chip px-2 py-0.5 text-ink-2">{{ row.scope_label }}</span>
          <span v-if="row.ai_generated" class="inline-flex items-center gap-1 rounded bg-chip px-2 py-0.5 text-brand-ink">
            <Sparkles :size="11" aria-hidden="true" /> AI 聚类
          </span>
          <span class="mono ml-auto tabular-nums text-faint">{{ row.period_key }}</span>
        </div>

        <h2 class="mt-3 text-[17px] font-bold leading-snug text-ink group-hover:text-brand-ink" :class="hangClass(row.title)">
          {{ row.title }}
        </h2>
        <p v-if="row.overview" class="mt-2 line-clamp-2 text-sm leading-relaxed text-muted">
          {{ row.overview }}
        </p>

        <div class="mt-auto flex items-center justify-between pt-4 text-xs text-faint">
          <span class="tabular-nums">共 {{ row.item_count }} 条</span>
          <span>{{ relativeTime(toTimestamp(row.created_at), now) }}</span>
        </div>
      </NuxtLink>
    </div>

    <div v-else class="panel flex flex-col items-center justify-center px-6 py-12 text-center">
      <span class="grid size-11 place-items-center rounded-2xl bg-chip text-muted" aria-hidden="true">
        <FileText :size="20" />
      </span>
      <p class="mt-3 text-sm font-semibold text-ink">暂无已生成的周期报告</p>
      <p class="mt-1 max-w-md text-xs leading-relaxed text-muted">
        在账号中心开启任意分区或定制监控的日报、周报订阅后，系统会在北京时间 08:30 自动归档并推送，也可随时手动触发生成。
      </p>
      <NuxtLink to="/account?tab=notify#periodic-reports" class="btn-primary mt-4 inline-flex h-9 items-center px-4 text-xs">
        前往配置订阅
      </NuxtLink>
    </div>
  </div>
</template>
