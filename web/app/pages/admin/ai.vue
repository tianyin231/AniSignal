<script setup lang="ts">
import { Bot, Coins, Cpu, Zap } from 'lucide-vue-next'
import { fmtTime } from '~/utils/admin-types'
import { AI_TASK_LABELS, aiCallStatus } from '~/utils/lexicon'

definePageMeta({ layout: 'admin', middleware: 'admin-auth' })
useSeoMeta({ title: 'AI 配置 · AniSignal 管理看板' })

const { api } = useAdminApi()
const { refreshSiteConfig } = useSiteConfig()
const toast = useAdminToast()
const busy = ref(false)
const busyWhat = ref('')

// ---------- 配置 ----------
interface AiConfig {
  base_url: string
  model: string
  api_key_set: boolean
  api_keys_count?: number
  api_keys_tail?: string[]
  price_in: number
  price_out: number
  fallback_base_url?: string
  fallback_model?: string
  fallback_api_key_set?: boolean
  task_models?: Record<string, string>
  daily_token_limit?: number
  daily_cost_limit?: number
}
const TASK_MODEL_FIELDS: Array<{ key: string; hint: string }> = [
  { key: 'review_content', hint: '调用量最高，可指派轻量便宜模型' },
  { key: 'intent_filter', hint: '用户自然语言订阅的意图编译与微批精判，建议指派轻量高速模型' },
  { key: 'brief_content', hint: '开源项目与主题流中文一句话定位与摘要' },
  { key: 'periodic_report', hint: '日报与周报主题聚类与总览' },
  { key: 'translate_content', hint: '外语公告/YouTube 机翻' },
  { key: 'summarize_event', hint: '官方事件核心摘要' },
  { key: 'extract_entities', hint: '结构化日期与兑换码提取' },
  { key: 'discover_products', hint: '官方公告周边建档与核验' },
  { key: 'match_official_content', hint: '多平台官方公告同事件核对' },
]
const config = reactive({
  base_url: '',
  model: '',
  api_key: '',
  api_keys: '',
  price_in: 0,
  price_out: 0,
  fallback_base_url: '',
  fallback_model: '',
  fallback_api_key: '',
  daily_token_limit: 0,
  daily_cost_limit: 0,
  task_models: {} as Record<string, string>,
})
const advancedOpen = ref(false)
const configView = ref<AiConfig | null>(null)
const testResult = ref('')

async function loadConfig() {
  configView.value = await api<AiConfig>('/api/admin/ai/config')
  config.base_url = configView.value.base_url
  config.model = configView.value.model
  config.price_in = configView.value.price_in
  config.price_out = configView.value.price_out
  config.fallback_base_url = configView.value.fallback_base_url || ''
  config.fallback_model = configView.value.fallback_model || ''
  config.fallback_api_key = ''
  config.daily_token_limit = configView.value.daily_token_limit || 0
  config.daily_cost_limit = configView.value.daily_cost_limit || 0
  config.task_models = { ...(configView.value.task_models || {}) }
  config.api_key = ''
}

// ---------- 用量 ----------
interface UsageWindow { calls: number; total_tokens: number; cost: number }
interface BudgetStatus { date: string; today_tokens: number; today_cost: number; daily_token_limit: number; daily_cost_limit: number; tripped: boolean }
interface TaskUsage { task: string; calls: number; failed?: number; prompt_tokens: number; completion_tokens: number; total_tokens: number; cost: number; avg_ms: number }
interface UsageSummary { window_days: number; window: UsageWindow; all_time: UsageWindow; budget?: BudgetStatus; by_task: TaskUsage[] }
interface CallRow { id: number; task: string; ref_id: number | null; model: string; prompt_tokens: number; completion_tokens: number; total_tokens: number; cost: number; duration_ms: number; status: string; created_at: string }
const usage = ref<UsageSummary | null>(null)
const calls = ref<CallRow[]>([])
const days = ref(7)

const outcome = ref('all')
const usageBusy = ref(false)
const usageError = ref('')
const configError = ref(false)
let usageRequest = 0

async function loadUsage(callsOnly = false) {
  const requestId = ++usageRequest
  usageBusy.value = true
  usageError.value = ''
  try {
    const [u, c] = await Promise.all([
      callsOnly ? usage.value : api<UsageSummary>('/api/admin/ai/usage', { query: { days: days.value } }),
      api<CallRow[]>('/api/admin/ai/calls', { query: { days: days.value, outcome: outcome.value, limit: 30 } }),
    ])
    if (requestId !== usageRequest) return
    usage.value = u
    calls.value = c
  } catch {
    if (requestId !== usageRequest) return
    if (!callsOnly) usage.value = null
    calls.value = []
    usageError.value = '调用记录加载失败'
    toast.err(usageError.value)
  } finally {
    if (requestId === usageRequest) usageBusy.value = false
  }
}

async function refreshConfig() {
  configError.value = false
  try {
    await loadConfig()
  } catch {
    configError.value = true
    toast.err('AI 配置加载失败')
  }
}
onMounted(() => Promise.all([refreshConfig(), loadUsage()]))

async function saveConfig() {
  if (!configView.value || busy.value) return
  busy.value = true; busyWhat.value = 'save'
  try {
    await api('/api/admin/ai/config', {
      method: 'PUT',
      body: {
        ...config,
        api_keys: config.api_keys.trim() ? config.api_keys : null,
      },
    })
    config.api_key = ''
    config.api_keys = ''
    config.fallback_api_key = ''
    toast.ok('LLM 配置已保存')
    await Promise.all([loadConfig(), refreshSiteConfig()])
  } catch (exc: any) {
    toast.err(exc?.data?.detail ?? '保存失败')
  } finally { busy.value = false; busyWhat.value = '' }
}

async function clearKeyPool() {
  if (!confirm('确认清空已保存的 API 密钥池？单独配置的 API Key 不受影响。')) return
  busy.value = true; busyWhat.value = 'clearPool'
  try {
    await api('/api/admin/ai/config', {
      method: 'PUT',
      body: { ...config, api_keys: [] },
    })
    config.api_keys = ''
    toast.ok('密钥池已清空')
    await Promise.all([loadConfig(), refreshSiteConfig()])
  } catch (exc: any) {
    toast.err(exc?.data?.detail ?? '清空失败')
  } finally { busy.value = false; busyWhat.value = '' }
}

async function runTest() {
  if (busy.value) return
  busy.value = true; busyWhat.value = 'test'
  testResult.value = ''
  try {
    const r = await api<{ ok: boolean; message: string }>('/api/admin/ai/test', { method: 'POST' })
    testResult.value = `${new Date().toLocaleTimeString('zh-CN', { hour12: false })} · ${r.message}`
    r.ok ? toast.ok('LLM 连通正常') : toast.err('LLM 连通失败')
    await loadUsage()
  } catch (exc: any) {
    testResult.value = exc?.data?.detail ?? '测试失败'
    toast.err('测试请求失败')
  } finally { busy.value = false; busyWhat.value = '' }
}

async function summarizeAll() {
  if (!confirm('为缺少摘要或使用降级模板的事件补 AI 摘要？人工编辑和锁定的事件会保留。')) return
  busy.value = true; busyWhat.value = 'summarize'
  toast.info('正在提交 AI 摘要任务…')
  try {
    const r = await api<{ candidates: number; queued: number; remaining: number }>('/api/admin/ai/summarize-all', { method: 'POST' })
    toast.info(r.queued ? `已新增 ${r.queued} 条摘要任务，后台处理中；当前待补 ${r.remaining} 条（含队列中）` : r.remaining ? '本批摘要任务已在队列中，请稍后查看调用记录' : '无需补充摘要')
    await loadUsage()
  } catch (exc: any) {
    toast.err(exc?.data?.detail ?? '执行失败')
  } finally { busy.value = false; busyWhat.value = '' }
}

async function translateMissing() {
  if (!confirm('为外语内容（国际服公告 / YouTube）补机翻？')) return
  busy.value = true; busyWhat.value = 'translate'
  toast.info('正在提交翻译任务…')
  try {
    const r = await api<{ candidates: number; queued: number; remaining: number }>('/api/admin/ai/translate-missing', { method: 'POST' })
    toast.info(r.queued ? `已新增 ${r.queued} 条翻译任务，后台处理中；当前待翻 ${r.remaining} 条（含队列中）` : r.remaining ? '本批翻译任务已在队列中，请稍后查看调用记录' : '无需补充翻译')
    await loadUsage()
  } catch (exc: any) {
    toast.err(exc?.data?.detail ?? '执行失败')
  } finally { busy.value = false; busyWhat.value = '' }
}

async function briefMissing() {
  if (!confirm('为开源项目与启用 AI 解读的主题流补齐中文定位与摘要？')) return
  busy.value = true; busyWhat.value = 'brief'
  toast.info('正在提交内容解读任务…')
  try {
    const r = await api<{ candidates: number; queued: number; remaining: number }>('/api/admin/ai/brief-missing', { method: 'POST' })
    toast.info(r.queued ? `已新增 ${r.queued} 条解读任务，后台处理中；当前待补 ${r.remaining} 条` : r.remaining ? '本批解读任务已在队列中，请稍后查看调用记录' : '所有符合条件的开源与主题流内容均已解读')
    await loadUsage()
  } catch (exc: any) {
    toast.err(exc?.data?.detail ?? '执行失败')
  } finally { busy.value = false; busyWhat.value = '' }
}
</script>

<template>
  <div class="space-y-6">
    <div class="wall-heading">
      <h1 class="text-2xl font-bold">AI 配置</h1>
      <p class="mt-0.5 text-sm text-muted">
        配置 OpenAI 兼容接口，管理事件摘要与内容翻译任务，跟踪 token 消耗与费用。
      </p>
    </div>

    <!-- 状态卡 -->
    <div class="grid grid-cols-2 gap-3 lg:grid-cols-4">
      <div class="panel px-4 py-3">
        <p class="flex items-center gap-1.5 text-xs text-muted"><Bot :size="13" /> 模型</p>
        <p class="mt-1 truncate text-sm font-semibold">{{ configView?.model || '未配置' }}</p>
        <p class="mono mt-0.5 truncate text-[11px] text-faint">{{ configView?.base_url || '—' }}</p>
      </div>
      <div class="panel px-4 py-3">
        <p class="flex items-center gap-1.5 text-xs text-muted"><Zap :size="13" /> {{ days }} 天调用</p>
        <p class="mono mt-1 text-xl font-semibold">{{ usage?.window.calls ?? '—' }}</p>
      </div>
      <div class="panel px-4 py-3">
        <p class="flex items-center gap-1.5 text-xs text-muted"><Cpu :size="13" /> {{ days }} 天 tokens</p>
        <p class="mono mt-1 text-xl font-semibold">{{ usage?.window.total_tokens?.toLocaleString() ?? '—' }}</p>
      </div>
      <div class="panel px-4 py-3">
        <p class="flex items-center gap-1.5 text-xs text-muted"><Coins :size="13" /> {{ days }} 天费用</p>
        <p class="mono mt-1 text-xl font-semibold">{{ usage?.window.cost?.toFixed(4) ?? '—' }}</p>
      </div>
    </div>

    <!-- 配置 -->
    <section class="panel p-5">
      <h2 class="text-sm font-semibold">接口配置</h2>
      <p class="mt-1 text-xs leading-relaxed text-muted">
        API Key <template v-if="configView?.api_key_set">已设置（留空保存 = 保留）</template><template v-else>未设置</template>；
        定价用于费用估算（每百万 token 单价，输入/输出分开），填 0 则费用记 0。
      </p>
      <div class="mt-4 grid gap-3 sm:grid-cols-2">
        <div class="sm:col-span-2">
          <label class="block text-xs font-medium text-muted">Base URL</label>
          <input v-model="config.base_url" placeholder="https://api.deepseek.com/v1" class="input mt-1 w-full px-3 py-2 text-sm">
        </div>
        <div>
          <label class="block text-xs font-medium text-muted">模型名</label>
          <input v-model="config.model" class="input mt-1 w-full px-3 py-2 text-sm">
        </div>
        <div>
          <label class="block text-xs font-medium text-muted">API Key（留空保留）</label>
          <input v-model="config.api_key" type="password" placeholder="sk-…" class="input mt-1 w-full px-3 py-2 text-sm">
        </div>
        <div class="sm:col-span-2">
          <label class="block text-xs font-medium text-muted">
            密钥池（每行一个，留空保存 = 保留现有池）
            <template v-if="configView?.api_keys_count">
              · 当前 {{ configView.api_keys_count }} 把<template v-if="configView.api_keys_tail?.length">（尾号 {{ configView.api_keys_tail.join(' / ') }}）</template>
            </template>
          </label>
          <textarea v-model="config.api_keys" rows="3" placeholder="sk-…（每行一个，请求时自动轮询分摊，命中限流自动换下一把）" class="input mono mt-1 w-full px-3 py-2 text-sm"></textarea>
        </div>
        <div>
          <label class="block text-xs font-medium text-muted">输入单价（/百万 tokens）</label>
          <input v-model.number="config.price_in" type="number" step="0.1" min="0" class="input mono mt-1 w-full px-3 py-2 text-sm">
        </div>
        <div>
          <label class="block text-xs font-medium text-muted">输出单价（/百万 tokens）</label>
          <input v-model.number="config.price_out" type="number" step="0.1" min="0" class="input mono mt-1 w-full px-3 py-2 text-sm">
        </div>
      </div>

      <!-- 高可用与成本控制折叠面板 -->
      <div class="mt-4 rounded-xl border border-line bg-chip/30 p-3.5">
        <button
          type="button"
          class="flex w-full items-center justify-between text-left text-xs font-semibold text-ink"
          :aria-expanded="advancedOpen"
          @click="advancedOpen = !advancedOpen"
        >
          <span>
            高可用与成本控制（备用 Provider 降级 · 按任务分层模型 · 每日预算熔断）
            <span v-if="configView?.fallback_model || configView?.daily_token_limit || configView?.daily_cost_limit" class="ml-1.5 rounded bg-brand-soft px-1.5 py-0.5 text-[10px] text-brand-ink">已启用</span>
          </span>
          <span class="text-muted">{{ advancedOpen ? '收起' : '展开配置' }}</span>
        </button>

        <div v-if="advancedOpen" class="mt-3 space-y-4 border-t border-line-soft pt-3">
          <div>
            <p class="text-xs font-semibold text-ink-2">备用 Provider（主力密钥池全部 429 / 故障时自动降级）</p>
            <div class="mt-2 grid gap-3 sm:grid-cols-3">
              <div>
                <label class="block text-[11px] text-muted">备用 Base URL</label>
                <input v-model="config.fallback_base_url" placeholder="https://api.openai.com/v1" class="input mt-1 w-full px-3 py-1.5 text-xs">
              </div>
              <div>
                <label class="block text-[11px] text-muted">备用模型名</label>
                <input v-model="config.fallback_model" placeholder="qwen-turbo / deepseek-chat" class="input mt-1 w-full px-3 py-1.5 text-xs">
              </div>
              <div>
                <label class="block text-[11px] text-muted">备用 API Key（{{ configView?.fallback_api_key_set ? '已设置，留空保留' : '可选' }}）</label>
                <input v-model="config.fallback_api_key" type="password" placeholder="sk-…" class="input mt-1 w-full px-3 py-1.5 text-xs">
              </div>
            </div>
          </div>

          <div>
            <p class="text-xs font-semibold text-ink-2">每日预算熔断（北京时间 0 点重置；填 0 = 不限制）</p>
            <div class="mt-2 grid gap-3 sm:grid-cols-2">
              <div>
                <label class="block text-[11px] text-muted">每日 Token 上限</label>
                <input v-model.number="config.daily_token_limit" type="number" step="100000" min="0" class="input mono mt-1 w-full px-3 py-1.5 text-xs">
              </div>
              <div>
                <label class="block text-[11px] text-muted">每日费用上限</label>
                <input v-model.number="config.daily_cost_limit" type="number" step="1" min="0" class="input mono mt-1 w-full px-3 py-1.5 text-xs">
              </div>
            </div>
          </div>

          <div>
            <p class="text-xs font-semibold text-ink-2">按任务覆盖模型（留空使用主模型；高吞吐任务可切轻量模型省流）</p>
            <div class="mt-2 grid gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
              <div v-for="field in TASK_MODEL_FIELDS" :key="field.key">
                <label class="block text-[11px] text-muted">{{ AI_TASK_LABELS[field.key] }} <span class="text-faint">· {{ field.hint }}</span></label>
                <input v-model="config.task_models[field.key]" :placeholder="config.model || '沿用主模型'" class="input mt-1 w-full px-2.5 py-1.5 text-xs">
              </div>
            </div>
          </div>
        </div>
      </div>

      <div class="mt-4 flex flex-wrap items-center gap-2">
        <button v-if="configError" class="btn-primary px-4 py-2" @click="refreshConfig">重新加载配置</button>
        <button v-else class="btn-primary px-4 py-2" :disabled="busy || !configView" @click="saveConfig">{{ busyWhat === 'save' ? '保存中…' : '保存配置' }}</button>
        <button class="rounded-md border border-line px-4 py-2 text-sm" :disabled="busy" @click="runTest">{{ busyWhat === 'test' ? '测试中…' : '连通测试' }}</button>
        <button v-if="configView?.api_keys_count" type="button" class="rounded-md border border-red-500/30 px-3 py-2 text-xs text-red-600 hover:bg-red-500/10 dark:text-red-300" :disabled="busy" @click="clearKeyPool">{{ busyWhat === 'clearPool' ? '清空中…' : '清空密钥池' }}</button>
        <span v-if="testResult" class="text-xs" :class="testResult.includes('失败') || testResult.includes('未配置') ? 'text-red-500' : 'text-emerald-600 dark:text-emerald-400'">{{ testResult }}</span>
      </div>
    </section>

    <AdminNewsEditorial />

    <!-- 批量任务 -->
    <section class="panel p-5">
      <h2 class="text-sm font-semibold">批量任务</h2>
      <p class="mt-1 text-xs leading-relaxed text-muted">
        平时事件摘要随采集自动触发；这里可后台补齐缺失与降级摘要，保留人工编辑和锁定内容。每批最多 200 条摘要或 50 条翻译，可稍后查看调用记录并继续补齐。翻译针对国际服公告与 YouTube 内容。
      </p>
      <div class="mt-3 flex flex-wrap gap-2">
        <button class="btn-primary px-4 py-2" :disabled="busy" @click="summarizeAll">{{ busyWhat === 'summarize' ? '执行中…' : '补事件摘要' }}</button>
        <button class="rounded-md border border-line px-4 py-2 text-sm hover:bg-chip" :disabled="busy" @click="briefMissing">{{ busyWhat === 'brief' ? '执行中…' : '补开源/主题流解读' }}</button>
        <button class="rounded-md border border-line px-4 py-2 text-sm hover:bg-chip" :disabled="busy" @click="translateMissing">{{ busyWhat === 'translate' ? '执行中…' : '补内容翻译' }}</button>
      </div>
    </section>

    <!-- 用量 -->
    <section class="panel p-5">
      <div class="flex items-center justify-between">
        <h2 class="text-sm font-semibold">用量统计</h2>
        <select v-model.number="days" aria-label="用量与调用记录时间范围" class="select py-1 pr-8 pl-2 text-xs" :disabled="busy || usageBusy" @change="loadUsage()">
          <option :value="1">近 1 天</option>
          <option :value="7">近 7 天</option>
          <option :value="30">近 30 天</option>
          <option :value="90">近 90 天</option>
        </select>
      </div>
      <div v-if="usage?.budget" class="mt-3 rounded-xl border px-4 py-3 text-xs" :class="usage.budget.tripped ? 'border-hot/50 bg-hot/10 text-hot' : 'border-line-soft bg-chip/40 text-muted'">
        今日（{{ usage.budget.date }}）已消耗 <span class="mono font-semibold text-ink">{{ usage.budget.today_tokens.toLocaleString() }}</span> tokens
        <template v-if="usage.budget.daily_token_limit"> / 上限 <span class="mono font-semibold">{{ usage.budget.daily_token_limit.toLocaleString() }}</span></template>
        · 费用 <span class="mono font-semibold text-ink">{{ usage.budget.today_cost.toFixed(4) }}</span>
        <template v-if="usage.budget.daily_cost_limit"> / 上限 <span class="mono font-semibold">{{ usage.budget.daily_cost_limit }}</span></template>
        <span v-if="usage.budget.tripped" class="ml-2 font-bold">已触发日预算熔断，非关键后台 AI 任务已暂停至明日 00:00</span>
      </div>
      <div class="mt-3 grid grid-cols-2 gap-3">
        <div class="rounded-xl bg-chip/60 px-4 py-3">
          <p class="text-xs text-muted">累计 tokens</p>
          <p class="mono mt-1 text-lg font-semibold">{{ usage?.all_time.total_tokens?.toLocaleString() ?? '—' }}</p>
        </div>
        <div class="rounded-xl bg-chip/60 px-4 py-3">
          <p class="text-xs text-muted">累计费用</p>
          <p class="mono mt-1 text-lg font-semibold">{{ usage?.all_time.cost?.toFixed(4) ?? '—' }}</p>
        </div>
      </div>
      <div v-if="usage?.by_task?.length" class="mt-4 overflow-x-auto">
        <table class="w-full whitespace-nowrap text-sm">
          <thead>
            <tr class="border-b border-line text-left text-xs text-faint">
              <th class="py-2 pr-3 font-medium">任务</th>
              <th class="py-2 pr-3 font-medium">调用</th>
              <th class="py-2 pr-3 font-medium">失败</th>
              <th class="py-2 pr-3 font-medium">输入</th>
              <th class="py-2 pr-3 font-medium">输出</th>
              <th class="py-2 pr-3 font-medium">tokens</th>
              <th class="py-2 pr-3 font-medium">费用</th>
              <th class="py-2 font-medium">平均耗时</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="t in usage.by_task" :key="t.task" class="border-b border-line-soft last:border-0">
              <td class="py-2 pr-3">{{ AI_TASK_LABELS[t.task] ?? t.task }}</td>
              <td class="mono py-2 pr-3">{{ t.calls }}</td>
              <td class="mono py-2 pr-3" :class="(t.failed ?? 0) > 0 ? 'text-hot font-semibold' : 'text-faint'">{{ t.failed ?? 0 }}</td>
              <td class="mono py-2 pr-3">{{ t.prompt_tokens.toLocaleString() }}</td>
              <td class="mono py-2 pr-3">{{ t.completion_tokens.toLocaleString() }}</td>
              <td class="mono py-2 pr-3">{{ t.total_tokens.toLocaleString() }}</td>
              <td class="mono py-2 pr-3">{{ t.cost.toFixed(4) }}</td>
              <td class="mono py-2">{{ (t.avg_ms / 1000).toFixed(1) }}s</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else class="mt-3 text-sm text-muted">{{ usageBusy ? '正在加载…' : usageError || '暂无 AI 调用记录。' }}</p>
    </section>

    <!-- 最近调用 -->
    <section class="panel" :aria-busy="usageBusy">
      <div class="flex flex-wrap items-center justify-between gap-2 px-5 py-3.5">
        <h2 class="text-sm font-semibold">最近调用 · 近 {{ days }} 天</h2>
        <select
          v-model="outcome" class="select py-1 pr-8 pl-2 text-xs" aria-label="调用状态"
          :disabled="busy || usageBusy" @change="loadUsage(true)"
        >
          <option value="all">全部状态</option>
          <option value="issues">异常与回退</option>
          <option value="deferred">已暂缓</option>
          <option value="pending">处理中</option>
        </select>
      </div>
      <p v-if="usageError" class="px-5 py-8 text-center text-sm text-hot">
        {{ usageError }}。<button type="button" class="underline" @click="loadUsage()">重试</button>
      </p>
      <table v-else-if="calls.length" class="block w-full text-sm md:table" :class="{ 'opacity-60': usageBusy }">
        <thead class="hidden md:table-header-group">
          <tr class="border-b border-line-soft text-left text-xs text-muted dark:border-line">
            <th class="px-4 py-2.5 font-medium">时间</th>
            <th class="px-3 py-2.5 font-medium">任务</th>
            <th class="px-3 py-2.5 font-medium">tokens</th>
            <th class="px-3 py-2.5 font-medium">费用</th>
            <th class="px-3 py-2.5 font-medium">耗时</th>
            <th class="px-4 py-2.5 font-medium">状态</th>
          </tr>
        </thead>
        <tbody class="block md:table-row-group">
          <tr
            v-for="c in calls" :key="c.id"
            class="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-1.5 border-b border-line-soft px-5 py-3 last:border-0 md:table-row md:p-0"
          >
            <td class="mono row-start-2 whitespace-nowrap text-xs text-muted md:px-4 md:py-2.5">{{ fmtTime(c.created_at) }}</td>
            <td class="col-start-1 row-start-1 min-w-0 break-words md:px-3 md:py-2.5">
              {{ AI_TASK_LABELS[c.task] ?? c.task }}<span v-if="c.ref_id" class="mono ml-1 text-xs text-faint">#{{ c.ref_id }}</span>
            </td>
            <td class="mono text-xs md:px-3 md:py-2.5 md:text-sm">
              {{ c.total_tokens.toLocaleString() }}<span class="md:hidden"> tokens</span>
              <span class="ml-1 hidden text-xs text-faint md:inline">({{ c.prompt_tokens }}+{{ c.completion_tokens }})</span>
            </td>
            <td class="mono text-xs max-md:text-right md:px-3 md:py-2.5 md:text-sm">
              <span class="text-muted md:hidden">费用 </span>{{ c.cost.toFixed(6) }}
            </td>
            <td class="mono col-start-2 row-start-2 text-xs text-muted max-md:text-right md:px-3 md:py-2.5">{{ (c.duration_ms / 1000).toFixed(1) }}s</td>
            <td class="col-start-2 row-start-1 max-md:text-right md:px-4 md:py-2.5">
              <span class="chip whitespace-nowrap" :class="aiCallStatus(c.status).tone">{{ aiCallStatus(c.status).label }}</span>
            </td>
          </tr>
        </tbody>
      </table>
      <p v-else class="px-5 py-8 text-center text-sm text-muted">{{ usageBusy ? '正在加载…' : '暂无符合条件的记录。' }}</p>
    </section>
  </div>
</template>
