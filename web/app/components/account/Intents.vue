<script setup lang="ts">
import {
  Bell,
  BellOff,
  Bot,
  ChevronDown,
  ExternalLink,
  FlaskConical,
  MoreHorizontal,
  Pencil,
  Plus,
  RotateCcw,
  SlidersHorizontal,
  Sparkles,
  Trash2,
  X,
} from 'lucide-vue-next'
import type { CompiledIntentSpec, IntentPreviewResult, UserIntentRow } from '~/composables/useAccountCenter'
import { communityClasses, communityDisplayLabel } from '~/composables/useGameSection'
import {
  INTENT_PRESETS,
  INTENT_SCOPE_LABELS,
  INTENT_SENSITIVITY_META,
  platformLabel,
  type IntentPreset,
  type IntentScopeKey,
  type IntentSensitivityKey,
} from '~/utils/lexicon'
import { relativeTime, toTimestamp } from '~/utils/schedule'

const center = useAccountCenter()
const { intents, intentsMeta, intentBusy, intentError, intentMessage, intentFilterId, feedMode, loading, errors } = center
const { communities: activeCommunities } = useGameSection()

const communityOptions = computed(() =>
  activeCommunities.value.map(item => ({
    key: item.key,
    label: communityDisplayLabel(item),
    dot: communityClasses(item.color).dot,
  })),
)

const full = computed(() => intents.value.length >= intentsMeta.value.max_intents)
const openMenuId = ref<number | null>(null)
const modalOpen = ref(false)
const editingId = ref<number | null>(null)
const scopeOpen = ref(false)
const rulesOpen = ref(false)
const nearMissesOpen = ref(false)
const previewing = ref(false)
const previewError = ref('')
const previewResult = ref<IntentPreviewResult | null>(null)
const now = ref(Date.now())

const form = reactive({
  name: '',
  prompt: '',
  communities: [] as string[],
  identity_scope: 'all' as IntentScopeKey,
  sensitivity: 'balanced' as IntentSensitivityKey,
  push_enabled: true,
  bot_target_ids: [] as number[],
  daily_push_limit: 5,
  recallMode: 'broad' as 'broad' | 'open',
  recallTermsText: '',
  excludeTermsText: '',
})
const compiledDirty = ref(false)

const SENSITIVITY_OPTIONS: readonly IntentSensitivityKey[] = ['strict', 'balanced', 'broad']
const SCOPE_OPTIONS: readonly IntentScopeKey[] = ['all', 'official']

const splitTerms = (value: string) => [...new Set(value.split(/[,，\n]+/).map(v => v.trim()).filter(Boolean))]

function applyCompiledToEditor(spec: CompiledIntentSpec | null | undefined) {
  if (!spec) {
    form.recallMode = 'broad'
    form.recallTermsText = ''
    form.excludeTermsText = ''
    compiledDirty.value = false
    return
  }
  form.recallMode = spec.recall_mode === 'open' ? 'open' : 'broad'
  form.recallTermsText = (spec.recall_terms ?? []).join('，')
  form.excludeTermsText = (spec.exclude_terms ?? []).join('，')
  compiledDirty.value = false
}

function openCreate(preset?: IntentPreset) {
  editingId.value = null
  form.name = preset?.title ?? ''
  form.prompt = preset?.prompt ?? ''
  form.communities = preset ? [...preset.communities] : []
  form.identity_scope = preset?.identity_scope ?? 'all'
  form.sensitivity = preset?.sensitivity ?? 'balanced'
  form.push_enabled = true
  form.bot_target_ids = []
  form.daily_push_limit = 5
  applyCompiledToEditor(null)
  scopeOpen.value = Boolean(
    (preset && (preset.communities.length || preset.identity_scope === 'official'))
    || intentsMeta.value.bot_targets.length > 0,
  )
  rulesOpen.value = false
  nearMissesOpen.value = false
  previewResult.value = null
  previewError.value = ''
  intentError.value = intentMessage.value = ''
  modalOpen.value = true
}

function openEdit(row: UserIntentRow) {
  openMenuId.value = null
  editingId.value = row.id
  form.name = row.name
  form.prompt = row.prompt
  form.communities = [...(row.communities ?? [])]
  form.identity_scope = row.identity_scope ?? 'all'
  form.sensitivity = row.sensitivity ?? 'balanced'
  form.push_enabled = row.push_enabled
  form.bot_target_ids = [...(row.bot_target_ids ?? [])]
  form.daily_push_limit = row.daily_push_limit || 5
  applyCompiledToEditor(row.compiled_spec)
  scopeOpen.value = Boolean((row.communities?.length ?? 0) > 0 || row.identity_scope === 'official' || (row.bot_target_ids?.length ?? 0) > 0)
  rulesOpen.value = false
  nearMissesOpen.value = false
  previewResult.value = null
  previewError.value = ''
  intentError.value = intentMessage.value = ''
  modalOpen.value = true
}

function closeModal() {
  if (previewing.value || intentBusy.value) return
  modalOpen.value = false
}

function toggleCommunity(key: string) {
  form.communities = form.communities.includes(key)
    ? form.communities.filter(k => k !== key)
    : [...form.communities, key]
}

function toggleBotTarget(id: number) {
  form.bot_target_ids = form.bot_target_ids.includes(id)
    ? form.bot_target_ids.filter(item => item !== id)
    : [...form.bot_target_ids, id]
}

function buildEditedCompiledSpec(): CompiledIntentSpec | undefined {
  const base = previewResult.value?.compiled
    ?? intents.value.find(item => item.id === editingId.value)?.compiled_spec
  if (!base && !compiledDirty.value) return undefined
  return {
    summary: base?.summary || form.name.trim() || form.prompt.trim().slice(0, 24),
    recall_mode: form.recallMode,
    recall_terms: splitTerms(form.recallTermsText),
    exclude_terms: splitTerms(form.excludeTermsText),
    positive_criteria: base?.positive_criteria ?? [form.prompt.trim().slice(0, 80)],
    negative_criteria: base?.negative_criteria ?? [],
    compiled_with_ai: base?.compiled_with_ai ?? false,
  }
}

async function runPreview(useManualRules = false) {
  if (previewing.value || form.prompt.trim().length < 4) return
  previewing.value = true
  previewError.value = ''
  try {
    const body: Record<string, unknown> = {
      prompt: form.prompt.trim(),
      communities: form.communities,
      identity_scope: form.identity_scope,
      sensitivity: form.sensitivity,
      days: 7,
    }
    if (useManualRules) {
      body.compiled_override = buildEditedCompiledSpec()
    }
    const res = await center.previewIntent(body)
    previewResult.value = res
    now.value = Date.now()
    if (!form.name.trim() && res.compiled?.summary) {
      form.name = res.compiled.summary.slice(0, 64)
    }
    applyCompiledToEditor(res.compiled)
  } catch (exc) {
    previewError.value = exc instanceof Error ? exc.message : '试跑失败，请稍后重试'
  } finally {
    previewing.value = false
  }
}

async function submit() {
  if (form.prompt.trim().length < 4 || intentBusy.value) return
  const compiledSpec = (previewResult.value || compiledDirty.value) ? buildEditedCompiledSpec() : undefined
  if (editingId.value === null) {
    const ok = await center.createIntent({
      name: form.name.trim() || null,
      prompt: form.prompt.trim(),
      communities: form.communities,
      identity_scope: form.identity_scope,
      sensitivity: form.sensitivity,
      compiled_spec: compiledSpec ?? null,
      push_enabled: form.push_enabled,
      bot_target_ids: form.bot_target_ids,
      daily_push_limit: form.daily_push_limit,
      backfill_24h: true,
    })
    if (ok) modalOpen.value = false
    return
  }

  const ok = await center.updateIntent(
    editingId.value,
    {
      name: form.name.trim() || undefined,
      prompt: form.prompt.trim(),
      communities: form.communities,
      identity_scope: form.identity_scope,
      sensitivity: form.sensitivity,
      compiled_spec: compiledSpec ?? undefined,
      push_enabled: form.push_enabled,
      bot_target_ids: form.bot_target_ids,
      daily_push_limit: form.daily_push_limit,
    },
    '语义意图已更新',
  )
  if (ok) modalOpen.value = false
}

function toggleEnabled(row: UserIntentRow) {
  void center.updateIntent(row.id, { enabled: !row.enabled }, row.enabled ? '语义意图已暂停' : '语义意图已恢复')
}

function togglePush(row: UserIntentRow) {
  openMenuId.value = null
  void center.updateIntent(
    row.id,
    { push_enabled: !row.push_enabled },
    row.push_enabled ? `「${row.name}」已关闭推送` : `「${row.name}」已开启推送`,
  )
}

function clearNegatives(row: UserIntentRow) {
  openMenuId.value = null
  void center.updateIntent(row.id, { clear_negative_examples: true }, `已清空「${row.name}」的负样本校准`)
}

function removeRow(row: UserIntentRow) {
  openMenuId.value = null
  if (confirm(`确认删除语义意图「${row.name}」及其命中记录？`)) {
    void center.deleteIntent(row.id)
  }
}

function onDocClick(event: MouseEvent) {
  if (openMenuId.value === null) return
  const target = event.target as HTMLElement | null
  if (!target?.closest('[data-intent-menu]')) openMenuId.value = null
}
function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    if (openMenuId.value !== null) openMenuId.value = null
    else if (modalOpen.value) closeModal()
  }
}
onMounted(() => {
  document.addEventListener('click', onDocClick)
  document.addEventListener('keydown', onKeydown)
})
onBeforeUnmount(() => {
  document.removeEventListener('click', onDocClick)
  document.removeEventListener('keydown', onKeydown)
})

const menuItem = 'flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[13px] text-ink-2 transition-colors hover:bg-chip hover:text-ink disabled:opacity-40'

defineExpose({ openCreate })
</script>

<template>
  <section id="semantic-intents" class="panel scroll-mt-24 p-5" aria-labelledby="intents-title">
    <header class="flex items-center justify-between gap-2">
      <div class="flex min-w-0 items-center gap-2">
        <span class="grid size-7 shrink-0 place-items-center rounded-lg bg-brand-soft text-brand-ink" aria-hidden="true">
          <Sparkles :size="15" />
        </span>
        <h2 id="intents-title" class="text-base font-bold text-ink">语义意图</h2>
        <span v-if="!loading.intents && !errors.intents" class="text-xs text-muted">
          <span class="num font-semibold text-ink-2">{{ intents.length }}</span>/{{ intentsMeta.max_intents }}
        </span>
      </div>
      <button
        type="button"
        class="btn-primary inline-flex h-8 shrink-0 items-center gap-1 px-3 text-xs"
        :disabled="full || !intentsMeta.can_create || loading.intents"
        @click="openCreate()"
      >
        <Plus :size="14" /> 新建意图
      </button>
    </header>
    <p class="mt-1.5 text-xs leading-relaxed text-muted">
      用自然语言描述想追踪的事件与排除项，自动按语义筛选并说明命中理由
    </p>

    <UiNotice v-if="!loading.intents && !intentsMeta.can_create" tone="warn" class="mt-3">
      完成邮箱验证后即可创建并试跑语义意图
    </UiNotice>
    <UiNotice v-if="intentError" tone="error" class="mt-3">{{ intentError }}</UiNotice>
    <UiNotice v-if="intentMessage" tone="ok" class="mt-3">{{ intentMessage }}</UiNotice>

    <p v-if="loading.intents" role="status" class="mt-4 text-xs text-faint">正在加载语义意图…</p>
    <UiNotice v-else-if="errors.intents" tone="warn" class="mt-3">
      {{ errors.intents }}<button type="button" class="ml-2 font-semibold underline" @click="center.fetchIntents()">重试</button>
    </UiNotice>
    <template v-else>
      <ul v-if="intents.length" class="mt-3.5 divide-y divide-line-soft border-t border-line-soft">
        <li
          v-for="row in intents"
          :key="row.id"
          class="py-3 first:pt-3"
          :class="row.enabled ? '' : 'opacity-65'"
        >
          <div class="flex items-start gap-2">
            <button
              type="button"
              class="min-w-0 flex-1 text-left"
              @click="center.filterIntentMatches(feedMode === 'intents' && intentFilterId === row.id ? null : row.id)"
            >
              <div class="flex items-center gap-1.5">
                <span class="size-1.5 shrink-0 rounded-full" :class="row.enabled ? 'bg-brand' : 'bg-faint'" aria-hidden="true" />
                <span
                  class="truncate text-sm font-semibold transition-colors"
                  :class="feedMode === 'intents' && intentFilterId === row.id ? 'text-brand-ink' : 'text-ink hover:text-brand-ink'"
                >
                  {{ row.name }}
                </span>
                <span v-if="row.match_count_7d > 0" class="num shrink-0 rounded-full bg-brand-soft px-1.5 py-0.5 text-[11px] font-semibold text-brand-ink">
                  {{ row.match_count_7d }}
                </span>
              </div>
              <p class="mt-1 line-clamp-2 text-xs leading-relaxed text-muted">{{ row.prompt }}</p>
              <div class="mt-1.5 flex flex-wrap items-center gap-1.5 text-[11px] text-faint">
                <span class="rounded bg-chip px-1.5 py-0.5 text-ink-2">{{ INTENT_SENSITIVITY_META[row.sensitivity]?.label ?? '平衡' }}</span>
                <span v-if="row.identity_scope === 'official'" class="rounded bg-chip px-1.5 py-0.5 text-ink-2">仅官方</span>
                <span v-if="row.push_enabled" class="rounded bg-chip px-1.5 py-0.5 text-muted">推送开启</span>
                <span v-if="row.push_enabled && row.bot_target_ids?.length" class="inline-flex items-center gap-0.5 rounded bg-ai-soft px-1.5 py-0.5 text-ai-ink">
                  <Bot :size="11" aria-hidden="true" />QQ 机器人 ×{{ row.bot_target_ids.length }}
                </span>
                <span v-if="row.negative_examples?.length" class="rounded bg-chip px-1.5 py-0.5 text-muted">已校准 {{ row.negative_examples.length }} 条</span>
              </div>
            </button>

            <div class="flex shrink-0 items-center gap-1">
              <UiSwitch
                :on="row.enabled"
                :label="row.enabled ? `暂停 ${row.name}` : `启用 ${row.name}`"
                :disabled="intentBusy"
                @toggle="toggleEnabled(row)"
              />
              <div class="relative" data-intent-menu>
                <button
                  type="button"
                  class="grid size-7 place-items-center rounded-lg text-muted transition-colors hover:bg-chip hover:text-ink"
                  :aria-expanded="openMenuId === row.id"
                  aria-haspopup="menu"
                  :aria-label="`更多操作：${row.name}`"
                  @click="openMenuId = openMenuId === row.id ? null : row.id"
                >
                  <MoreHorizontal :size="15" />
                </button>
                <div
                  v-if="openMenuId === row.id"
                  role="menu"
                  class="popover absolute right-0 top-full z-30 mt-1 w-40 p-1"
                >
                  <button type="button" role="menuitem" :class="menuItem" :disabled="intentBusy" @click="openEdit(row)">
                    <Pencil :size="13" /> 编辑与试跑
                  </button>
                  <button type="button" role="menuitem" :class="menuItem" :disabled="intentBusy" @click="togglePush(row)">
                    <BellOff v-if="row.push_enabled" :size="13" /><Bell v-else :size="13" />
                    {{ row.push_enabled ? '关闭推送' : '开启推送' }}
                  </button>
                  <button
                    v-if="row.negative_examples?.length"
                    type="button"
                    role="menuitem"
                    :class="menuItem"
                    :disabled="intentBusy"
                    @click="clearNegatives(row)"
                  >
                    <RotateCcw :size="13" /> 清空反例校准
                  </button>
                  <div class="my-1 border-t border-line-soft" />
                  <button
                    type="button"
                    role="menuitem"
                    class="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[13px] text-hot transition-colors hover:bg-hot/10 disabled:opacity-40"
                    :disabled="intentBusy"
                    @click="removeRow(row)"
                  >
                    <Trash2 :size="13" /> 删除意图
                  </button>
                </div>
              </div>
            </div>
          </div>
        </li>
      </ul>

      <div v-else class="mt-3.5 rounded-xl border border-dashed border-line p-3.5">
        <p class="text-xs font-medium text-ink-2">从常用场景开始，支持先试跑近 7 天内容再保存</p>
        <div class="mt-2.5 flex flex-col gap-1.5">
          <button
            v-for="preset in INTENT_PRESETS"
            :key="preset.title"
            type="button"
            class="flex items-center justify-between gap-2 rounded-lg border border-line bg-canvas/60 px-3 py-2 text-left text-xs text-ink-2 transition-colors hover:border-brand/50 hover:bg-brand-soft/40 hover:text-ink disabled:opacity-40"
            :disabled="!intentsMeta.can_create"
            @click="openCreate(preset)"
          >
            <span class="truncate font-medium">{{ preset.title }}</span>
            <span class="shrink-0 text-[11px] text-brand-ink">试跑 →</span>
          </button>
        </div>
      </div>
    </template>

    <!-- 新建 / 编辑与试跑弹窗 -->
    <Teleport to="body">
      <div
        v-if="modalOpen"
        class="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-3 backdrop-blur-[2px] sm:p-5"
        role="dialog"
        aria-modal="true"
        aria-labelledby="intent-modal-title"
        @click.self="closeModal"
      >
        <div class="panel flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden shadow-2xl">
          <header class="flex items-center justify-between gap-3 border-b border-line-soft px-5 py-3.5">
            <div class="flex items-center gap-2">
              <span class="grid size-8 place-items-center rounded-lg bg-brand-soft text-brand-ink" aria-hidden="true">
                <Sparkles :size="16" />
              </span>
              <div>
                <h3 id="intent-modal-title" class="text-base font-bold text-ink">
                  {{ editingId === null ? '新建语义意图' : '编辑语义意图' }}
                </h3>
              </div>
            </div>
            <button
              type="button"
              class="grid size-8 place-items-center rounded-lg text-muted transition-colors hover:bg-chip hover:text-ink"
              aria-label="关闭弹窗"
              @click="closeModal"
            >
              <X :size="17" />
            </button>
          </header>

          <form class="flex-1 space-y-4 overflow-y-auto px-5 py-4" @submit.prevent="submit">
            <UiNotice v-if="!intentsMeta.ai_available" tone="info">
              当前站点未启用 AI 模型，将自动以扩展词与排除词规则兜底运行，启用 AI 后自动切入语义精判
            </UiNotice>

            <!-- 预设灵感（仅新建） -->
            <div v-if="editingId === null" class="flex flex-wrap items-center gap-1.5">
              <span class="text-xs text-faint">快速示例：</span>
              <button
                v-for="preset in INTENT_PRESETS"
                :key="preset.title"
                type="button"
                class="h-7 rounded-full border border-line bg-canvas px-2.5 text-xs text-ink-2 transition-colors hover:border-brand/50 hover:text-brand-ink"
                @click="openCreate(preset)"
              >
                {{ preset.title }}
              </button>
            </div>

            <!-- 主输入：自然语言意图 -->
            <div>
              <label for="intent-prompt" class="block text-xs font-semibold text-ink-2">你想追踪什么内容（可同时写明想忽略的类型）</label>
              <textarea
                id="intent-prompt"
                v-model="form.prompt"
                rows="3"
                required
                minlength="4"
                maxlength="500"
                placeholder="例如：关注 AI 大模型降价、新开源权重发布或重要 API 变更，忽略入门教程和常规体验帖"
                class="textarea mt-1.5 w-full text-sm leading-relaxed"
              />
            </div>

            <!-- 名称与灵敏度 -->
            <div class="grid gap-3 sm:grid-cols-2">
              <label class="text-xs font-medium text-ink-2">意图名称
                <input
                  v-model="form.name"
                  maxlength="64"
                  placeholder="留空由系统自动概括"
                  class="input mt-1.5 h-9 w-full font-normal"
                >
              </label>

              <div>
                <span class="block text-xs font-medium text-ink-2">判定灵敏度</span>
                <div class="mt-1.5 grid grid-cols-3 gap-1.5" role="radiogroup" aria-label="判定灵敏度">
                  <button
                    v-for="key in SENSITIVITY_OPTIONS"
                    :key="key"
                    type="button"
                    role="radio"
                    :aria-checked="form.sensitivity === key"
                    class="h-9 rounded-lg border text-xs font-medium transition-colors"
                    :class="form.sensitivity === key
                      ? 'border-brand bg-brand-soft text-brand-ink'
                      : 'border-line bg-card text-ink-2 hover:text-ink'"
                    @click="form.sensitivity = key"
                  >
                    {{ INTENT_SENSITIVITY_META[key].label }}
                  </button>
                </div>
                <p class="mt-1 text-[11px] text-faint">{{ INTENT_SENSITIVITY_META[form.sensitivity].desc }}</p>
              </div>
            </div>

            <!-- 折叠：范围与推送 -->
            <div class="rounded-xl border border-line-soft bg-canvas/50 px-3.5 py-2.5">
              <button
                type="button"
                class="flex w-full items-center justify-between text-xs font-medium text-ink-2"
                :aria-expanded="scopeOpen"
                @click="scopeOpen = !scopeOpen"
              >
                <span class="inline-flex items-center gap-1.5">
                  <SlidersHorizontal :size="13" class="text-muted" />
                  范围与推送选项
                  <span class="text-faint">
                    · {{ form.communities.length ? `${form.communities.length} 个分区` : '全站分区' }} · {{ INTENT_SCOPE_LABELS[form.identity_scope] }} · {{ form.push_enabled ? (form.bot_target_ids.length ? `已选 ${form.bot_target_ids.length} 个 QQ 会话` : `推送上限 ${form.daily_push_limit} 条/日`) : '仅收录不推送' }}
                  </span>
                </span>
                <ChevronDown :size="14" class="shrink-0 text-muted transition-transform" :class="{ 'rotate-180': scopeOpen }" />
              </button>

              <div v-if="scopeOpen" class="mt-3 space-y-3 border-t border-line-soft pt-3">
                <div>
                  <span class="block text-xs font-medium text-ink-2">限定分区 <span class="font-normal text-faint">（不选则覆盖全站分区）</span></span>
                  <div class="mt-2 flex flex-wrap gap-1.5">
                    <button
                      v-for="item in communityOptions"
                      :key="item.key"
                      type="button"
                      class="flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-xs transition-colors"
                      :class="form.communities.includes(item.key)
                        ? 'border-ink/70 bg-card font-semibold text-ink'
                        : 'border-line text-muted hover:text-ink'"
                      :aria-pressed="form.communities.includes(item.key)"
                      @click="toggleCommunity(item.key)"
                    >
                      <span class="size-[6px] rounded-full" :class="form.communities.includes(item.key) ? item.dot : 'bg-line'" aria-hidden="true" />
                      {{ item.label }}
                    </button>
                  </div>
                </div>

                <div class="grid gap-3 sm:grid-cols-2">
                  <div>
                    <span class="block text-xs font-medium text-ink-2">信源范围</span>
                    <div class="mt-1.5 flex gap-1.5">
                      <button
                        v-for="scopeKey in SCOPE_OPTIONS"
                        :key="scopeKey"
                        type="button"
                        class="h-8 flex-1 rounded-lg border text-xs font-medium transition-colors"
                        :class="form.identity_scope === scopeKey
                          ? 'border-brand bg-brand-soft text-brand-ink'
                          : 'border-line bg-card text-ink-2 hover:text-ink'"
                        @click="form.identity_scope = scopeKey"
                      >
                        {{ INTENT_SCOPE_LABELS[scopeKey] }}
                      </button>
                    </div>
                  </div>
                  <label class="text-xs font-medium text-ink-2">每日最多即时推送（条）
                    <input
                      v-model.number="form.daily_push_limit"
                      type="number"
                      min="1"
                      max="20"
                      :disabled="!form.push_enabled"
                      class="input mt-1.5 h-8 w-full font-normal"
                    >
                  </label>
                </div>

                <label class="flex cursor-pointer items-center gap-2 text-xs text-ink-2">
                  <input v-model="form.push_enabled" type="checkbox" class="checkbox">
                  <span>强命中时自动推送（邮件、Webhook 与下方勾选的 QQ 机器人会话）</span>
                </label>

                <div v-if="form.push_enabled" class="rounded-lg border border-line-soft bg-card/70 p-2.5">
                  <div class="flex items-center justify-between gap-2 text-xs">
                    <span class="inline-flex items-center gap-1.5 font-medium text-ink-2">
                      <Bot :size="13" class="text-ai-ink" aria-hidden="true" />
                      同步推送至 QQ 机器人会话
                    </span>
                    <span class="text-[11px] text-faint">按意图单独勾选，防误发群聊</span>
                  </div>
                  <div v-if="intentsMeta.bot_targets.length" class="mt-2 flex flex-wrap gap-1.5">
                    <button
                      v-for="target in intentsMeta.bot_targets"
                      :key="target.id"
                      type="button"
                      class="inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-xs transition-colors"
                      :class="form.bot_target_ids.includes(target.id)
                        ? 'border-brand bg-brand-soft font-semibold text-brand-ink'
                        : 'border-line bg-card text-muted hover:text-ink'"
                      :aria-pressed="form.bot_target_ids.includes(target.id)"
                      :title="`所属接入：${target.client_name}`"
                      @click="toggleBotTarget(target.id)"
                    >
                      <span class="rounded bg-chip px-1 py-0.2 text-[10px] font-medium text-ink-2">{{ target.chat_type === 'group' ? '群聊' : '私聊' }}</span>
                      <span>{{ target.name }}</span>
                    </button>
                  </div>
                  <p v-else class="mt-1.5 text-xs text-muted">
                    当前账号尚未绑定启用的机器人会话，可在
                    <NuxtLink
                      :to="{ path: '/account', query: { tab: 'notify' }, hash: '#bot-access' }"
                      class="link font-medium"
                      @click="modalOpen = false"
                    >
                      消息通知 → 机器人接入
                    </NuxtLink>
                    绑定后直接勾选，无需升级插件
                  </p>
                </div>
              </div>
            </div>

            <!-- 试跑操作条 -->
            <div class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-line bg-brand-soft/30 px-3.5 py-2.5">
              <div class="min-w-0 text-xs text-ink-2">
                先拿近 7 天真实全站内容试跑一遍，看看命中准不准再决定保存
              </div>
              <button
                type="button"
                class="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg border border-brand/40 bg-card px-3 text-xs font-semibold text-brand-ink transition-colors hover:bg-brand-soft disabled:opacity-40"
                :disabled="previewing || form.prompt.trim().length < 4"
                @click="runPreview(false)"
              >
                <FlaskConical :size="13" />
                {{ previewing ? '试跑评估中…' : previewResult ? '重新试跑近 7 天' : '试跑近 7 天' }}
              </button>
            </div>

            <UiNotice v-if="previewError" tone="error">{{ previewError }}</UiNotice>

            <!-- 试跑结果面板 -->
            <div v-if="previewResult" class="space-y-3 rounded-xl border border-line bg-card p-3.5">
              <div class="flex flex-wrap items-center gap-2 text-xs">
                <span class="font-semibold text-ink">近 {{ previewResult.stats.days }} 天试跑漏斗</span>
                <span class="rounded bg-chip px-2 py-0.5 text-ink-2">
                  扫描 <strong class="num">{{ previewResult.stats.scanned }}</strong> 条
                  → 粗筛 <strong class="num">{{ previewResult.stats.prefiltered }}</strong> 条
                  → 命中 <strong class="num text-brand-ink">{{ previewResult.stats.strong }}</strong> 条
                </span>
                <span v-if="!previewResult.ai_used" class="rounded bg-warn/15 px-2 py-0.5 text-[11px] font-medium text-warn">
                  规则兜底模式
                </span>
              </div>

              <!-- 强命中样本 -->
              <ul v-if="previewResult.matches.length" class="divide-y divide-line-soft border-t border-line-soft">
                <li v-for="item in previewResult.matches.slice(0, 6)" :key="item.raw_content_id" class="py-2.5">
                  <div class="flex flex-wrap items-center gap-1.5 text-[11px] text-faint">
                    <span class="rounded bg-chip px-1.5 py-0.5 text-ink-2">{{ item.community_label }}</span>
                    <span>{{ platformLabel(item.platform) }} · {{ item.source_name }}</span>
                    <span class="num ml-auto font-semibold text-brand-ink">{{ item.confidence }} 分</span>
                    <span v-if="item.published_at">{{ relativeTime(toTimestamp(item.published_at), now) }}</span>
                  </div>
                  <div class="mt-1 flex items-start justify-between gap-2">
                    <a
                      v-if="item.url"
                      :href="item.url"
                      target="_blank"
                      rel="noopener noreferrer"
                      class="line-clamp-1 text-xs font-semibold text-ink hover:text-brand-ink"
                    >
                      {{ item.title }}
                    </a>
                    <span v-else class="line-clamp-1 text-xs font-semibold text-ink">{{ item.title }}</span>
                    <ExternalLink v-if="item.url" :size="12" class="mt-0.5 shrink-0 text-faint" aria-hidden="true" />
                  </div>
                  <p class="mt-1 rounded-md bg-brand-soft/45 px-2 py-1 text-[11px] leading-relaxed text-brand-ink">
                    {{ item.reason }}
                    <span v-if="item.evidence_quote" class="text-muted"> · 「{{ item.evidence_quote }}」</span>
                  </p>
                </li>
              </ul>
              <p v-else class="border-t border-line-soft pt-2.5 text-xs text-muted">
                近 {{ previewResult.stats.days }} 天暂无强命中条目，可尝试调为「宽松」灵敏度或放宽分区范围后再试跑
              </p>

              <!-- 边界候选 -->
              <div v-if="previewResult.near_misses.length" class="border-t border-line-soft pt-2">
                <button
                  type="button"
                  class="inline-flex items-center gap-1 text-xs font-medium text-muted hover:text-ink"
                  @click="nearMissesOpen = !nearMissesOpen"
                >
                  <ChevronDown :size="13" class="transition-transform" :class="{ 'rotate-180': nearMissesOpen }" />
                  查看 {{ previewResult.near_misses.length }} 条边界候选（接近但未达当前阈值）
                </button>
                <ul v-if="nearMissesOpen" class="mt-2 space-y-1.5">
                  <li v-for="item in previewResult.near_misses" :key="item.raw_content_id" class="rounded-lg bg-chip/50 px-2.5 py-1.5 text-xs">
                    <div class="flex items-center justify-between gap-2">
                      <span class="truncate font-medium text-ink-2">{{ item.title }}</span>
                      <span class="num shrink-0 text-[11px] text-faint">{{ item.confidence }} 分</span>
                    </div>
                    <p class="mt-0.5 text-[11px] text-muted">{{ item.reason }}</p>
                  </li>
                </ul>
              </div>
            </div>

            <!-- 折叠：透明编译规则微调 -->
            <div v-if="previewResult || editingId !== null" class="rounded-xl border border-line-soft bg-canvas/50 px-3.5 py-2.5">
              <button
                type="button"
                class="flex w-full items-center justify-between text-xs font-medium text-muted hover:text-ink"
                :aria-expanded="rulesOpen"
                @click="rulesOpen = !rulesOpen"
              >
                <span>查看 / 微调编译规则（宽召回词与排除词）</span>
                <ChevronDown :size="14" class="transition-transform" :class="{ 'rotate-180': rulesOpen }" />
              </button>
              <div v-if="rulesOpen" class="mt-3 space-y-2.5 border-t border-line-soft pt-3">
                <div class="flex flex-wrap items-center gap-2 text-xs">
                  <span class="text-ink-2">初筛模式：</span>
                  <button
                    type="button"
                    class="h-7 rounded-lg border px-2.5 text-xs"
                    :class="form.recallMode === 'broad' ? 'border-brand bg-brand-soft font-semibold text-brand-ink' : 'border-line bg-card text-muted'"
                    @click="form.recallMode = 'broad'; compiledDirty = true"
                  >
                    宽召回词初筛（推荐）
                  </button>
                  <button
                    type="button"
                    class="h-7 rounded-lg border px-2.5 text-xs"
                    :class="form.recallMode === 'open' ? 'border-brand bg-brand-soft font-semibold text-brand-ink' : 'border-line bg-card text-muted'"
                    @click="form.recallMode = 'open'; compiledDirty = true"
                  >
                    全量语义评估
                  </button>
                </div>
                <label v-if="form.recallMode === 'broad'" class="block text-xs font-medium text-ink-2">宽召回种子词（逗号分隔）
                  <textarea
                    v-model="form.recallTermsText"
                    rows="2"
                    class="textarea mt-1 w-full text-xs font-normal"
                    @input="compiledDirty = true"
                  />
                </label>
                <label class="block text-xs font-medium text-ink-2">强排除词（逗号分隔）
                  <input
                    v-model="form.excludeTermsText"
                    class="input mt-1 h-8 w-full text-xs font-normal"
                    @input="compiledDirty = true"
                  >
                </label>
                <div class="flex justify-end">
                  <button
                    type="button"
                    class="inline-flex h-7 items-center gap-1 rounded-lg border border-line bg-card px-2.5 text-xs font-medium text-ink-2 hover:bg-chip hover:text-ink disabled:opacity-40"
                    :disabled="previewing"
                    @click="runPreview(true)"
                  >
                    按修改后的规则重跑
                  </button>
                </div>
              </div>
            </div>

            <UiNotice v-if="intentError" tone="error">{{ intentError }}</UiNotice>
          </form>

          <footer class="flex items-center justify-end gap-2 border-t border-line-soft px-5 py-3">
            <button
              type="button"
              class="h-9 rounded-[10px] px-3.5 text-sm text-muted hover:bg-chip hover:text-ink"
              :disabled="intentBusy"
              @click="closeModal"
            >
              取消
            </button>
            <button
              type="button"
              class="btn-primary h-9 px-4"
              :disabled="intentBusy || previewing || form.prompt.trim().length < 4"
              @click="submit"
            >
              {{ intentBusy ? '保存中…' : editingId === null ? '保存语义意图' : '保存更改' }}
            </button>
          </footer>
        </div>
      </div>
    </Teleport>
  </section>
</template>
