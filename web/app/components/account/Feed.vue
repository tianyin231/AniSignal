<script setup lang="ts">
import { ExternalLink, Sparkles, ThumbsDown, Undo2 } from 'lucide-vue-next'
import { type IntentMatchRow } from '~/composables/useAccountCenter'
import { platformLabel } from '~/utils/lexicon'
import { toRawItem } from '~/utils/public-utils'
import { relativeTime, toTimestamp } from '~/utils/schedule'
import { hangClass } from '~/utils/text'

// 我的关注流：支持在「语义意图」与「关键词」两种筛选流之间无缝切换。
const emit = defineEmits<{ addKeyword: [], addIntent: [] }>()
const center = useAccountCenter()
const {
  feed,
  feedPage,
  feedKeywordId,
  feedTotalPages,
  feedMode,
  enabledKeywords,
  keywords,
  intents,
  enabledIntents,
  intentMatches,
  intentMatchesTotal,
  intentFilterId,
  intentIncludeWeak,
  intentMatchesPage,
  intentMatchesTotalPages,
  loading,
  errors,
} = center

const now = ref(Date.now())
const dismissedLocal = ref<Record<number, boolean>>({})
const actionBusyId = ref<number | null>(null)

const selectedKeyword = computed(() => enabledKeywords.value.find(k => k.id === feedKeywordId.value) ?? null)
const selectedIntent = computed(() => intents.value.find(item => item.id === intentFilterId.value) ?? null)

const feedModeOptions = computed(() => [
  { key: 'intents' as const, label: intentMatchesTotal.value > 0 ? `语义意图 ${intentMatchesTotal.value}` : '语义意图', icon: Sparkles },
  { key: 'keywords' as const, label: (feed.value?.total ?? 0) > 0 ? `关键词 ${feed.value?.total}` : '关键词' },
])
const feedModeModel = computed<'intents' | 'keywords'>({
  get: () => feedMode.value,
  set: mode => center.selectFeedMode(mode),
})
const intentFilterOptions = computed(() => [
  { key: '', label: '全部意图' },
  ...enabledIntents.value.map(item => ({ key: String(item.id), label: item.name, count: item.match_count_7d || undefined })),
])
const intentFilterModel = computed({
  get: () => (intentFilterId.value ? String(intentFilterId.value) : ''),
  set: val => center.filterIntentMatches(val ? Number(val) : null),
})
const keywordFilterOptions = computed(() => [
  { key: '', label: '全部' },
  ...enabledKeywords.value.map(k => ({ key: String(k.id), label: k.keyword, count: k.matches || undefined })),
])
const keywordFilterModel = computed({
  get: () => (feedKeywordId.value ? String(feedKeywordId.value) : ''),
  set: val => center.filterFeed(val ? Number(val) : null),
})

async function dismissRow(row: IntentMatchRow) {
  if (actionBusyId.value !== null) return
  actionBusyId.value = row.id
  try {
    if (await center.dismissIntentMatch(row.id)) {
      dismissedLocal.value = { ...dismissedLocal.value, [row.id]: true }
    }
  } finally {
    actionBusyId.value = null
  }
}

async function restoreRow(row: IntentMatchRow) {
  if (actionBusyId.value !== null) return
  actionBusyId.value = row.id
  try {
    if (await center.restoreIntentMatch(row.id)) {
      const next = { ...dismissedLocal.value }
      delete next[row.id]
      dismissedLocal.value = next
    }
  } finally {
    actionBusyId.value = null
  }
}

watch(intentMatches, () => {
  now.value = Date.now()
  dismissedLocal.value = {}
})
</script>

<template>
  <section class="panel min-w-0 overflow-clip" aria-labelledby="feed-title">
    <header class="flex flex-wrap items-center justify-between gap-2 px-4 pt-4 sm:px-5">
      <div class="flex flex-wrap items-center gap-2.5">
        <h2 id="feed-title" class="text-[17px] font-bold text-ink">我的关注流</h2>
        <SegTabs v-model="feedModeModel" :options="feedModeOptions" label="关注流视图" />
      </div>

      <span v-if="feedMode === 'keywords' && !loading.feed && !errors.feed" class="flex items-center gap-2 text-xs text-muted">
        <span v-if="(feed?.new_today ?? 0) > 0" class="rounded-full bg-ok/10 px-2 py-0.5 font-semibold text-ok">近 24h +{{ feed?.new_today }}</span>
        <span><span class="num font-semibold text-ink-2">{{ (feed?.total ?? 0).toLocaleString('zh-CN') }}</span> 条命中</span>
      </span>
      <div v-else-if="feedMode === 'intents'" class="flex items-center gap-2 text-xs text-muted">
        <label class="inline-flex cursor-pointer items-center gap-1.5 text-xs text-muted hover:text-ink">
          <input
            type="checkbox"
            class="checkbox"
            :checked="intentIncludeWeak"
            @change="center.toggleIntentIncludeWeak()"
          >
          <span>含相近内容</span>
        </label>
      </div>
    </header>

    <!-- 语义意图筛选流 -->
    <template v-if="feedMode === 'intents'">
      <FilterChips v-if="enabledIntents.length > 1" v-model="intentFilterModel" :options="intentFilterOptions" label="按语义意图筛选" class="mt-3 px-4 sm:px-5" />

      <div class="mt-3 border-t border-line-soft">
        <UiSkeleton v-if="loading.intentMatches && !intentMatches.length" variant="agenda" :rows="4" label="正在加载语义命中…" />
        <div v-else-if="errors.intentMatches" class="px-5 py-8">
          <UiNotice tone="warn">{{ errors.intentMatches }}<button type="button" class="ml-2 font-semibold underline" @click="center.fetchIntentMatches()">重试</button></UiNotice>
        </div>
        <ul v-else-if="intentMatches.length" class="divide-y divide-line-soft" :class="loading.intentMatches ? 'opacity-60 transition-opacity' : ''">
          <li v-for="row in intentMatches" :key="row.id" class="px-4 py-3.5 transition-colors hover:bg-canvas/40 sm:px-5">
            <div v-if="dismissedLocal[row.id]" class="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-chip/60 px-3.5 py-2.5 text-xs text-muted">
              <span>已标记为不相关，后续将减少此类相似内容</span>
              <button
                type="button"
                class="inline-flex items-center gap-1 font-semibold text-brand-ink hover:underline"
                :disabled="actionBusyId === row.id"
                @click="restoreRow(row)"
              >
                <Undo2 :size="12" /> 撤销
              </button>
            </div>
            <template v-else>
              <div class="flex flex-wrap items-center gap-1.5 text-xs text-faint">
                <span class="inline-flex items-center gap-1 rounded-full bg-brand-soft px-2 py-0.5 text-[11px] font-semibold text-brand-ink">
                  <Sparkles :size="11" aria-hidden="true" />{{ row.intent_name }}
                </span>
                <span class="rounded bg-chip px-1.5 py-0.5 text-[11px] text-ink-2">{{ row.community_label }}</span>
                <span>{{ platformLabel(row.platform) }} · {{ row.source_name }}</span>
                <span v-if="row.verdict === 'weak'" class="rounded bg-warn/15 px-1.5 py-0.5 text-[11px] font-medium text-warn">相近内容</span>
                <span class="mono ml-auto text-[11px]">{{ relativeTime(toTimestamp(row.published_at ?? row.collected_at), now) }}</span>
              </div>

              <div class="mt-1.5 flex items-start justify-between gap-3">
                <a
                  v-if="row.url"
                  :href="row.url"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="text-[16px] font-semibold leading-snug text-ink hover:text-brand-ink"
                  :class="hangClass(row.title)"
                >
                  {{ row.title }}
                </a>
                <span v-else class="text-[16px] font-semibold leading-snug text-ink" :class="hangClass(row.title)">{{ row.title }}</span>
                <ExternalLink v-if="row.url" :size="14" class="mt-1 shrink-0 text-faint" aria-hidden="true" />
              </div>

              <p class="mt-2 rounded-lg bg-brand-soft/45 px-2.5 py-1.5 text-xs leading-relaxed text-brand-ink">
                <span class="font-semibold">匹配理由：</span>{{ row.reason }}
                <span v-if="row.evidence_quote" class="text-muted"> · 「{{ row.evidence_quote }}」</span>
              </p>

              <p v-if="row.summary" class="mt-1.5 line-clamp-2 text-xs leading-relaxed text-muted">{{ row.summary }}</p>

              <div class="mt-2 flex items-center justify-end gap-2 text-xs text-faint">
                <button
                  type="button"
                  class="sd-press inline-flex h-7 items-center gap-1 rounded-lg px-2 text-xs text-muted transition-colors hover:bg-chip hover:text-ink disabled:opacity-40"
                  :disabled="actionBusyId === row.id"
                  title="隐藏本条并减少后续相似内容"
                  @click="dismissRow(row)"
                >
                  <ThumbsDown :size="12" aria-hidden="true" /> 不相关
                </button>
              </div>
            </template>
          </li>
        </ul>
        <div v-else class="px-5 py-12 text-center">
          <p class="text-sm text-muted">
            <template v-if="selectedIntent">「{{ selectedIntent.name }}」暂时没有匹配内容，有新内容时会自动收录</template>
            <template v-else-if="enabledIntents.length">暂时没有匹配语义意图的内容，有新内容时会自动收录</template>
            <template v-else-if="intents.length">语义意图均已暂停，恢复启用后这里会出现匹配内容</template>
            <template v-else>用一句话描述你想关注的主题与排除条件，系统会自动按语义筛选并说明理由</template>
          </p>
          <button v-if="!intents.length" type="button" class="link mt-2 text-sm font-medium" @click="emit('addIntent')">创建第一个语义意图</button>
        </div>
      </div>

      <PagerBar v-if="!errors.intentMatches && intentMatchesTotal > 0" :page="intentMatchesPage" :pages="intentMatchesTotalPages" :total="intentMatchesTotal" @go="center.intentMatchesGoPage" />
    </template>

    <!-- 关键词筛选流 -->
    <template v-else>
      <FilterChips v-if="enabledKeywords.length > 1" v-model="keywordFilterModel" :options="keywordFilterOptions" label="按关键词筛选" class="mt-3 px-4 sm:px-5" />

      <div class="mt-3 border-t border-line-soft">
        <UiSkeleton v-if="loading.feed && !feed" variant="agenda" :rows="5" label="正在加载关注流…" />
        <div v-else-if="errors.feed" class="px-5 py-8">
          <UiNotice tone="warn">{{ errors.feed }}<button type="button" class="ml-2 font-semibold underline" @click="center.fetchFeed()">重试</button></UiNotice>
        </div>
        <div v-else-if="feed?.items?.length" :class="loading.feed ? 'opacity-60 transition-opacity' : ''">
          <RawFeedRow v-for="item in feed.items" :key="item.id" :item="toRawItem(item)" show-community />
        </div>
        <div v-else class="px-5 py-12 text-center">
          <p class="text-sm text-muted">
            <template v-if="selectedKeyword">「{{ selectedKeyword.keyword }}」暂时没有命中内容，系统会持续采集</template>
            <template v-else-if="enabledKeywords.length">暂时没有命中关键词的内容，系统会持续采集</template>
            <template v-else-if="keywords.length">关键词都已暂停，启用后这里会出现命中的内容</template>
            <template v-else>添加关键词后，这里会出现命中的最新内容</template>
          </p>
          <button v-if="!keywords.length" type="button" class="link mt-2 text-sm font-medium" @click="emit('addKeyword')">添加第一个关键词</button>
        </div>
      </div>

      <PagerBar v-if="!errors.feed && (feed?.total ?? 0) > 0" :page="feedPage" :pages="feedTotalPages" :total="feed?.total ?? 0" @go="center.feedGoPage" />
    </template>
  </section>
</template>
