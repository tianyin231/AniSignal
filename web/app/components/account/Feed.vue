<script setup lang="ts">
import { ChevronLeft, ChevronRight, ExternalLink, Sparkles, ThumbsDown, Undo2 } from 'lucide-vue-next'
import { FEED_PAGE_SIZE, type IntentMatchRow } from '~/composables/useAccountCenter'
import { platformLabel } from '~/utils/lexicon'
import { toRawItem } from '~/utils/public-utils'
import { relativeTime, toTimestamp } from '~/utils/schedule'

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
const pillClass = (active: boolean) => active ? 'bg-ink font-semibold text-card' : 'bg-chip text-ink-2 hover:text-ink'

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
  <section class="panel min-w-0 overflow-hidden" aria-labelledby="feed-title">
    <header class="flex flex-wrap items-center justify-between gap-2 px-5 pt-4">
      <div class="flex flex-wrap items-center gap-2.5">
        <h2 id="feed-title" class="text-base font-bold text-ink">我的关注流</h2>
        <div class="inline-flex rounded-full bg-chip p-0.5 text-xs" role="tablist" aria-label="关注流视图">
          <button
            type="button"
            role="tab"
            :aria-selected="feedMode === 'intents'"
            class="inline-flex h-7 items-center gap-1 rounded-full px-3 transition-colors"
            :class="feedMode === 'intents' ? 'bg-card font-semibold text-ink shadow-xs' : 'text-muted hover:text-ink'"
            @click="center.selectFeedMode('intents')"
          >
            <Sparkles :size="12" aria-hidden="true" />
            <span>语义意图</span>
            <span v-if="intentMatchesTotal > 0" class="num text-[11px] opacity-75">{{ intentMatchesTotal }}</span>
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="feedMode === 'keywords'"
            class="inline-flex h-7 items-center gap-1 rounded-full px-3 transition-colors"
            :class="feedMode === 'keywords' ? 'bg-card font-semibold text-ink shadow-xs' : 'text-muted hover:text-ink'"
            @click="center.selectFeedMode('keywords')"
          >
            <span>关键词</span>
            <span v-if="(feed?.total ?? 0) > 0" class="num text-[11px] opacity-75">{{ feed?.total }}</span>
          </button>
        </div>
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
          <span>含边界候选</span>
        </label>
      </div>
    </header>

    <!-- 语义意图筛选流 -->
    <template v-if="feedMode === 'intents'">
      <nav v-if="enabledIntents.length > 1" class="mt-3 flex gap-1.5 overflow-x-auto px-5 [scrollbar-width:none]" aria-label="按语义意图筛选">
        <button
          type="button"
          class="h-8 shrink-0 rounded-full px-3 text-[13px] transition-colors"
          :class="pillClass(!intentFilterId)"
          :aria-pressed="!intentFilterId"
          @click="center.filterIntentMatches(null)"
        >
          全部意图
        </button>
        <button
          v-for="item in enabledIntents"
          :key="item.id"
          type="button"
          class="h-8 shrink-0 rounded-full px-3 text-[13px] transition-colors"
          :class="pillClass(intentFilterId === item.id)"
          :aria-pressed="intentFilterId === item.id"
          @click="center.filterIntentMatches(intentFilterId === item.id ? null : item.id)"
        >
          {{ item.name }}
          <span v-if="item.match_count_7d > 0" class="num ml-0.5 text-[11px] opacity-70">{{ item.match_count_7d }}</span>
        </button>
      </nav>

      <div class="mt-3 border-t border-line-soft">
        <p v-if="loading.intentMatches && !intentMatches.length" role="status" class="px-5 py-12 text-center text-sm text-faint">正在加载语义命中…</p>
        <div v-else-if="errors.intentMatches" class="px-5 py-8">
          <UiNotice tone="warn">{{ errors.intentMatches }}<button type="button" class="ml-2 font-semibold underline" @click="center.fetchIntentMatches()">重试</button></UiNotice>
        </div>
        <ul v-else-if="intentMatches.length" class="divide-y divide-line-soft" :class="loading.intentMatches ? 'opacity-60 transition-opacity' : ''">
          <li v-for="row in intentMatches" :key="row.id" class="px-5 py-3.5 transition-colors hover:bg-canvas/40">
            <div v-if="dismissedLocal[row.id]" class="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-chip/60 px-3.5 py-2.5 text-xs text-muted">
              <span>已标记为不相关，后续将参考此条自动降低同类误报</span>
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
                <span v-if="row.verdict === 'weak'" class="rounded bg-warn/15 px-1.5 py-0.5 text-[11px] font-medium text-warn">边界候选</span>
                <span v-if="row.matched_by === 'rule_fallback'" class="rounded bg-chip px-1.5 py-0.5 text-[11px] text-faint">规则兜底</span>
                <span class="mono ml-auto text-[11px]">{{ relativeTime(toTimestamp(row.published_at ?? row.collected_at), now) }}</span>
              </div>

              <div class="mt-1.5 flex items-start justify-between gap-3">
                <a
                  v-if="row.url"
                  :href="row.url"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="text-[15px] font-semibold leading-snug text-ink hover:text-brand-ink"
                >
                  {{ row.title }}
                </a>
                <span v-else class="text-[15px] font-semibold leading-snug text-ink">{{ row.title }}</span>
                <ExternalLink v-if="row.url" :size="14" class="mt-1 shrink-0 text-faint" aria-hidden="true" />
              </div>

              <p class="mt-2 rounded-lg bg-brand-soft/45 px-2.5 py-1.5 text-xs leading-relaxed text-brand-ink">
                <span class="font-semibold">命中理由：</span>{{ row.reason }}
                <span v-if="row.evidence_quote" class="text-muted"> · 「{{ row.evidence_quote }}」</span>
              </p>

              <p v-if="row.summary" class="mt-1.5 line-clamp-2 text-xs leading-relaxed text-muted">{{ row.summary }}</p>

              <div class="mt-2 flex items-center justify-between gap-2 text-xs text-faint">
                <span class="num text-[11px]">置信度 {{ row.confidence }} 分</span>
                <button
                  type="button"
                  class="inline-flex h-7 items-center gap-1 rounded-lg px-2 text-xs text-muted transition-colors hover:bg-chip hover:text-ink disabled:opacity-40"
                  :disabled="actionBusyId === row.id"
                  title="隐藏本条并将其作为负样本，减少后续误报"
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
            <template v-if="selectedIntent">「{{ selectedIntent.name }}」暂时没有命中内容，后台会持续按语义评估新入库内容</template>
            <template v-else-if="enabledIntents.length">暂时没有命中语义意图的内容，系统每 5 分钟评估一次新入库内容</template>
            <template v-else-if="intents.length">语义意图均已暂停，恢复启用后这里会出现命中的内容</template>
            <template v-else>用一句话描述你想追踪的主题与排除条件，系统会按语义筛选并解释命中理由</template>
          </p>
          <button v-if="!intents.length" type="button" class="link mt-2 text-sm font-medium" @click="emit('addIntent')">创建第一个语义意图</button>
        </div>
      </div>

      <footer v-if="!errors.intentMatches && intentMatchesTotal > FEED_PAGE_SIZE" class="flex items-center justify-between gap-3 border-t border-line-soft px-5 py-3 text-xs text-muted">
        <span>每页 {{ FEED_PAGE_SIZE }} 条</span>
        <div class="flex items-center gap-1">
          <button type="button" class="grid size-8 place-items-center rounded-full hover:bg-chip" :disabled="intentMatchesPage <= 1 || loading.intentMatches" aria-label="上一页" @click="center.intentMatchesGoPage(intentMatchesPage - 1)">
            <ChevronLeft :size="16" />
          </button>
          <span class="mono min-w-16 text-center">{{ intentMatchesPage }} / {{ intentMatchesTotalPages }}</span>
          <button type="button" class="grid size-8 place-items-center rounded-full hover:bg-chip" :disabled="intentMatchesPage >= intentMatchesTotalPages || loading.intentMatches" aria-label="下一页" @click="center.intentMatchesGoPage(intentMatchesPage + 1)">
            <ChevronRight :size="16" />
          </button>
        </div>
      </footer>
    </template>

    <!-- 关键词筛选流 -->
    <template v-else>
      <nav v-if="enabledKeywords.length > 1" class="mt-3 flex gap-1.5 overflow-x-auto px-5 [scrollbar-width:none]" aria-label="按关键词筛选">
        <button type="button" class="h-8 shrink-0 rounded-full px-3 text-[13px] transition-colors" :class="pillClass(!feedKeywordId)" :aria-pressed="!feedKeywordId" @click="center.filterFeed(null)">
          全部
        </button>
        <button
          v-for="k in enabledKeywords"
          :key="k.id"
          type="button"
          class="h-8 shrink-0 rounded-full px-3 text-[13px] transition-colors"
          :class="pillClass(feedKeywordId === k.id)"
          :aria-pressed="feedKeywordId === k.id"
          @click="center.filterFeed(feedKeywordId === k.id ? null : k.id)"
        >
          {{ k.keyword }} <span class="num ml-0.5 text-[11px] opacity-70">{{ k.matches }}</span>
        </button>
      </nav>

      <div class="mt-3 border-t border-line-soft">
        <p v-if="loading.feed && !feed" role="status" class="px-5 py-12 text-center text-sm text-faint">正在加载关注流…</p>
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

      <footer v-if="!errors.feed && (feed?.total ?? 0) > FEED_PAGE_SIZE" class="flex items-center justify-between gap-3 border-t border-line-soft px-5 py-3 text-xs text-muted">
        <span>每页 {{ FEED_PAGE_SIZE }} 条</span>
        <div class="flex items-center gap-1">
          <button type="button" class="grid size-8 place-items-center rounded-full hover:bg-chip" :disabled="feedPage <= 1 || loading.feed" aria-label="上一页" @click="center.feedGoPage(feedPage - 1)">
            <ChevronLeft :size="16" />
          </button>
          <span class="mono min-w-16 text-center">{{ feedPage }} / {{ feedTotalPages }}</span>
          <button type="button" class="grid size-8 place-items-center rounded-full hover:bg-chip" :disabled="feedPage >= feedTotalPages || loading.feed" aria-label="下一页" @click="center.feedGoPage(feedPage + 1)">
            <ChevronRight :size="16" />
          </button>
        </div>
      </footer>
    </template>
  </section>
</template>
