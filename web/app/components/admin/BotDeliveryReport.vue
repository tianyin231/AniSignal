<script setup lang="ts">
import { ChevronDown, CircleCheck, RefreshCw } from 'lucide-vue-next'
import { BOT_DELIVERY_KINDS, BOT_DELIVERY_STATES, type BotDeliveryState } from '~/utils/lexicon'
import { fmtTime } from '~/utils/admin-types'
import { elapsedTime } from '~/utils/schedule'
import { apiErrorDetail } from '~/utils/api-errors'

interface Delivery {
  id: number
  target_id: number
  name: string
  kind: string
  state: BotDeliveryState
  attempts: number
  created_at: string
  claimed_at: string | null
  updated_at: string
  confirmed_at: string | null
}
interface Report { items: Delivery[], counts: Partial<Record<BotDeliveryState, number>>, next_before: number | null }
interface Detail {
  id: number
  body: string
  rendered_body: string | null
  error: string | null
  status: string
  updated_at: string
  confirmed_at: string | null
  retry_blocked: string | null
  sources: { id: number, title: string | null, published_at: string | null, collected_at: string, reviewed_at: string | null }[]
}
const props = defineProps<{
  clients: { id: string, online: boolean, enabled: boolean, last_seen?: string }[]
  targets: { id: number, name: string, client_id: string, client_name: string, delivery_mode: string }[]
}>()
const emit = defineEmits<{ changed: [] }>()
const { api } = useAdminApi()
const toast = useAdminToast()
const section = ref<HTMLElement>()
const days = ref(7)
const state = ref<BotDeliveryState | ''>('')
const targetId = ref(0)
const loading = ref(false)
const problem = ref('')
const report = ref<Report>({ items: [], counts: {}, next_before: null })
const total = computed(() => Object.values(report.value.counts).reduce((n, count) => n + (count || 0), 0))
const openId = ref<number | null>(null)
const detail = ref<Detail | null>(null)
const action = ref('')
const offline = computed(() => {
  const targets = props.targets.filter(t => t.delivery_mode === 'astrbot')
  const clients = new Map(props.clients.map(c => [c.id, c]))
  const result = new Map<number, (typeof props.clients)[number]>()
  for (const target of targets) {
    const client = clients.get(target.client_id)
    if (client && !client.online) result.set(target.id, client)
  }
  return result
})

let sequence = 0
async function load(more = false) {
  const request = ++sequence
  loading.value = true
  problem.value = ''
  if (!more) {
    openId.value = null
    detail.value = null
  }
  try {
    const result = await api<Report>('/api/admin/bot/delivery-report', { query: {
      days: days.value, target_id: targetId.value || undefined, state: state.value || undefined,
      before_id: more ? report.value.next_before : undefined, limit: 15,
    } })
    if (request !== sequence) return
    if (more) result.items = [...report.value.items, ...result.items]
    report.value = result
  } catch (error) {
    if (request !== sequence) return
    problem.value = apiErrorDetail(error, '投递记录暂时无法加载')
    toast.err(problem.value)
  } finally {
    if (request === sequence) loading.value = false
  }
}
function inspectPending() {
  const change = state.value !== 'unknown' || days.value !== 1 || targetId.value !== 0
  state.value = 'unknown'
  days.value = 1
  targetId.value = 0
  if (!change) load()
  section.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}
watch([days, state, targetId], () => load())
defineExpose({ load, inspectPending })

async function expand(row: Delivery) {
  if (action.value) return
  detail.value = null
  if (openId.value === row.id) {
    openId.value = null
    return
  }
  openId.value = row.id
  try {
    const result = await api<Detail>(`/api/admin/bot/deliveries/${row.id}`)
    if (openId.value !== row.id) return
    if (result.updated_at !== row.updated_at || (result.confirmed_at ? 'confirmed' : result.status) !== row.state) {
      toast.info('投递状态已变化，已刷新记录')
      await load()
      return
    }
    detail.value = result
  } catch (error) {
    if (openId.value !== row.id) return
    openId.value = null
    toast.err(apiErrorDetail(error, '投递详情暂时无法加载'))
  }
}
async function resolve(row: Delivery, command: 'confirm' | 'retry') {
  if (action.value || detail.value?.id !== row.id) return
  const checking = command === 'confirm'
  const message = checking ? '已在目标会话核实收到这条消息？确认后将保留原回执并停止重试。' : '已核实目标会话没有收到这条消息？重试可能导致重复发送。'
  if (!window.confirm(message)) return
  action.value = command
  try {
    const result = await api<{ status?: string, error?: string }>(`/api/admin/bot/deliveries/${row.id}/${command}`, {
      method: 'POST', body: { updated_at: row.updated_at },
    })
    if (checking) toast.ok('已记录人工确认')
    else if (result.status === 'pending') toast.ok('已重新排队')
    else if (result.status === 'accepted') toast.ok('发送通道已接收')
    else toast.err(result.error || '本次投递未完成，请检查结果')
    emit('changed')
  } catch (error) {
    toast.err(apiErrorDetail(error, '操作未完成，请重新核对投递状态'))
    await load()
  } finally {
    action.value = ''
  }
}
</script>

<template>
  <section ref="section" class="panel min-w-0 scroll-mt-24 px-4 py-4 sm:px-5" aria-labelledby="delivery-title" :aria-busy="loading">
    <div class="flex flex-wrap items-center gap-2">
      <h2 id="delivery-title" class="mr-auto font-semibold">投递诊断</h2>
      <div class="flex w-full min-w-0 gap-2 sm:w-auto">
        <select v-model.number="targetId" aria-label="投递会话" class="select min-w-0 flex-1 px-2.5 py-2 text-sm sm:max-w-60" :disabled="!!action">
          <option :value="0">全部会话</option>
          <option v-for="target in targets" :key="target.id" :value="target.id">{{ target.name }} · {{ target.client_name }}</option>
        </select>
        <select v-model.number="days" aria-label="投递时段" class="select shrink-0 px-2.5 py-2 text-sm" :disabled="!!action">
          <option :value="1">近 24 小时</option>
          <option :value="7">近 7 天</option>
          <option :value="30">近 30 天</option>
        </select>
      </div>
    </div>
    <div role="group" aria-label="投递状态" class="mt-3 flex flex-wrap gap-1.5">
      <button type="button" class="rounded-lg px-2.5 py-1.5 text-xs font-medium tabular-nums" :class="state ? 'bg-chip text-muted' : 'bg-brand-soft text-brand-ink'" :aria-pressed="!state" :disabled="!!action" @click="state = ''">
        全部 {{ total }}
      </button>
      <template v-for="(label, key) in BOT_DELIVERY_STATES" :key="key">
        <button
          v-if="report.counts[key] || state === key" type="button" :aria-pressed="state === key" :disabled="!!action"
          class="inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium tabular-nums"
          :class="state === key ? 'bg-brand-soft text-brand-ink' : 'bg-chip text-ink-2 hover:text-brand-ink'"
          @click="state = state === key ? '' : key"
        >
          <span v-if="key === 'unknown' || key === 'failed'" class="size-1.5 rounded-full bg-warn" />{{ label }} {{ report.counts[key] || 0 }}
        </button>
      </template>
    </div>
    <p v-if="problem" role="alert" class="mt-4 text-sm text-hot">{{ problem }} <button class="link" @click="load()">重试</button></p>
    <p v-else-if="!report.items.length" class="py-6 text-sm text-muted" role="status">{{ loading ? '正在加载投递记录…' : '该时段暂无符合条件的投递' }}</p>
    <div v-else class="mt-3 divide-y divide-line-soft" :class="{ 'opacity-60': loading }">
      <article v-for="row in report.items" :key="row.id" class="min-w-0">
        <button
          class="flex w-full min-w-0 items-center gap-2 py-3 text-left text-sm hover:text-brand-ink"
          :disabled="loading || !!action" :aria-expanded="openId === row.id" @click="expand(row)"
        >
          <ChevronDown :size="15" class="shrink-0 text-faint transition-transform" :class="{ 'rotate-180': openId === row.id }" />
          <span class="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-1">
            <span class="truncate font-medium">{{ row.name }}</span>
            <span class="whitespace-nowrap text-xs text-muted">{{ BOT_DELIVERY_KINDS[row.kind] || row.kind }}</span>
            <span class="w-full whitespace-nowrap text-xs tabular-nums text-muted sm:ml-auto sm:w-auto">{{ fmtTime(row.created_at) }}</span>
          </span>
          <span class="min-w-16 shrink-0 rounded-md px-2 py-1 text-center text-xs" :class="['accepted', 'confirmed'].includes(row.state) ? 'bg-ok/10 text-ok' : ['failed', 'unknown'].includes(row.state) ? 'bg-warn/10 text-warn' : 'bg-chip text-muted'">
            {{ BOT_DELIVERY_STATES[row.state] }}
          </span>
        </button>
        <div v-if="openId === row.id" class="space-y-3 pb-4 text-sm">
          <p v-if="!detail" role="status" class="py-1 text-muted">正在核对来源…</p>
          <template v-else>
            <p v-if="detail.error" class="break-words text-warn">{{ detail.error }}</p>
            <p v-if="offline.has(row.target_id)" class="text-warn">
              {{ offline.get(row.target_id)?.enabled ? '插件当前离线' : '接入已停用' }} · 最近连接 {{ fmtTime(offline.get(row.target_id)?.last_seen || null) }}
            </p>
            <ol class="grid grid-cols-1 gap-2 rounded-xl bg-chip/60 p-3 text-xs sm:grid-cols-3">
              <li><span class="text-muted">入队 · 尝试 {{ row.attempts }} 次</span><p class="mt-1 font-medium tabular-nums">{{ fmtTime(row.created_at) }}</p></li>
              <li>
                <span class="text-muted">最近领取 <template v-if="elapsedTime(row.created_at, row.claimed_at)">· 等待 {{ elapsedTime(row.created_at, row.claimed_at) }}</template></span>
                <p class="mt-1 font-medium tabular-nums">{{ row.claimed_at ? fmtTime(row.claimed_at) : row.attempts ? '无时间记录' : '尚未领取' }}</p>
              </li>
              <li>
                <span class="text-muted">{{ row.state === 'accepted' ? '确认接收' : '状态更新' }} <template v-if="row.state === 'accepted' && elapsedTime(row.claimed_at, row.updated_at)">· {{ elapsedTime(row.claimed_at, row.updated_at) }}</template></span>
                <p class="mt-1 font-medium tabular-nums">{{ fmtTime(row.updated_at) }}</p>
              </li>
            </ol>
            <p v-if="row.confirmed_at" class="inline-flex items-center gap-1.5 text-ok"><CircleCheck :size="14" />{{ fmtTime(row.confirmed_at) }} 人工确认收到</p>
            <details v-if="detail.sources.length">
              <summary class="cursor-pointer text-sm font-medium text-ink-2">关联来源 · {{ detail.sources.length }}</summary>
              <div v-for="source in detail.sources" :key="source.id" class="mt-2 border-l-2 border-line pl-3">
                <NuxtLink :to="`/contents/${source.id}`" class="link break-words" target="_blank">{{ source.title || ('内容 #' + source.id) }}</NuxtLink>
                <p class="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-xs tabular-nums text-muted">
                  <span v-if="source.published_at">发布 {{ fmtTime(source.published_at) }}</span>
                  <span>采集 {{ fmtTime(source.collected_at) }}</span>
                  <span v-if="source.reviewed_at">审核 {{ fmtTime(source.reviewed_at) }}</span>
                </p>
              </div>
            </details>
            <pre class="max-h-72 overflow-auto whitespace-pre-wrap break-words font-sans leading-relaxed text-ink-2">{{ detail.rendered_body || detail.body }}</pre>
            <details v-if="detail.rendered_body && detail.rendered_body !== detail.body">
              <summary class="cursor-pointer text-muted">原始资料</summary>
              <pre class="mt-2 whitespace-pre-wrap break-words text-xs">{{ detail.body }}</pre>
            </details>
            <div v-if="['failed', 'unknown'].includes(row.state)" class="flex flex-wrap items-center gap-2 border-t border-line-soft pt-3">
              <button v-if="row.state === 'unknown'" type="button" class="btn-primary inline-flex items-center gap-1.5 px-3 py-2 text-sm" :disabled="!!action" @click="resolve(row, 'confirm')">
                <CircleCheck :size="14" />{{ action === 'confirm' ? '确认中…' : '确认已收到' }}
              </button>
              <p v-if="detail.retry_blocked" class="text-xs text-muted">{{ detail.retry_blocked }}</p>
              <button v-else type="button" class="inline-flex items-center gap-1.5 rounded-lg border border-line px-3 py-2 text-sm text-ink-2 hover:bg-chip" :disabled="!!action" @click="resolve(row, 'retry')">
                <RefreshCw :size="14" />{{ action === 'retry' ? '重试中…' : '核对后重试' }}
              </button>
            </div>
          </template>
        </div>
      </article>
    </div>
    <button v-if="report.next_before && !problem" class="mt-2 w-full rounded-lg bg-chip py-2 text-sm text-ink-2 hover:text-brand-ink" :disabled="loading || !!action" @click="load(true)">
      {{ loading ? '加载中…' : '更多记录' }}
    </button>
  </section>
</template>
