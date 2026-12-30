<script setup lang="ts">
import { ArrowUpRight, BadgeCheck, Flame, GitCompareArrows, GitFork, ImageIcon, Sparkles, Star } from 'lucide-vue-next'
import { platformMeta, type RawItem } from '~/utils/data'
import { communityClasses, communityMeta } from '~/composables/useGameSection'
import { revisionBadgeLabel } from '~/utils/content-diff'
import { formatCompactStars } from '~/utils/git-trending'
import { imageSrcset, imageUrl } from '~/utils/image'
import { CONTENT_TYPE_LABELS } from '~/utils/lexicon'
import { compactTime } from '~/utils/schedule'
import { hangClass, isRedundantExcerpt } from '~/utils/text'

const props = defineProps<{ item: RawItem; to?: string; showCommunity?: boolean; deltaView?: number | null }>()
const { mediaMode } = useSiteConfig()
const feedNow = useState('feed-now', () => Date.now())
const timeLabel = computed(() => compactTime(props.item.publishedAt, feedNow.value))
const shareUrl = computed(() => !props.to && props.item.platform === 'xiaoheihe' && props.item.previewMode === 'external_only' ? props.item.originalUrl : undefined)
const isGitPlatform = computed(() => props.item.platform === 'github')
const isGitRepo = computed(() => isGitPlatform.value && props.item.contentType === 'repo')
const viewUnit = computed(() => {
  if (props.item.platform === 'xiaoheihe') return '阅读'
  if (isGitRepo.value) return '新增星标'
  return '播放'
})
const typeBadgeLabel = computed(() => {
  if (!isGitPlatform.value || !props.item.contentType) return ''
  return CONTENT_TYPE_LABELS[props.item.contentType] ?? ''
})
const detailTo = computed(() => props.to ?? shareUrl.value ?? `/contents/${props.item.id}`)
const openWithCover = useCoverMorph()
const coverFailed = ref(false)
watch(() => props.item.cover, () => (coverFailed.value = false))

// 图片展示策略：show=封面图 / link=仅图片链接 / hide=不显示
const imageMode = computed(() => mediaMode(props.item.platform, 'image'))
const showCover = computed(() => !!props.item.cover && !coverFailed.value && imageMode.value === 'show')
const account = computed(() => props.item.platform === 'steam'
  ? props.item.account.replace(/(?:\s*·\s*Steam)+$/i, '').replace(/^Steam\s*·\s*/i, '')
  : props.item.account)
const platform = computed(() => platformMeta[props.item.platform] ?? { label: props.item.platform, short: '?', badge: 'bg-slate-500' })

// 分区标记（仅跨分区列表启用，如聚合首页 / 关注流）
const community = computed(() => {
  if (!props.showCommunity) return null
  const meta = communityMeta(props.item.community)
  return meta ? { label: meta.key === 'ai' ? 'AI 快讯' : meta.label, dot: communityClasses(meta.color).dot } : null
})

// 热门标记：播放量达到泛关键词准入门槛（1 万）即视为热门内容
const HOT_VIEWS = 10_000
const viewCount = computed(() => Number(props.item.metrics?.view ?? 0))
const isHot = computed(() => !isGitRepo.value && viewCount.value >= HOT_VIEWS)
const viewLabel = computed(() => {
  const n = viewCount.value
  if (!n) return ''
  if (isGitRepo.value) return `+${n.toLocaleString('zh-CN')}`
  return n >= 10_000 ? `${(n / 10_000).toFixed(1)}万` : n.toLocaleString('zh-CN')
})
const deltaLabel = computed(() => {
  const n = props.deltaView ?? 0
  if (n <= 0) return ''
  return n >= 10_000 ? `+${(n / 10_000).toFixed(1)}万` : `+${n.toLocaleString('zh-CN')}`
})
// 命中关键词：去掉与分区名 / 账号名重复的词，最多两个
const keywords = computed(() => {
  const skip = new Set([communityMeta(props.item.community)?.label, props.item.account])
  return (props.item.keywords ?? []).filter(k => !skip.has(k)).slice(0, 2)
})
const revisionLabel = computed(() => revisionBadgeLabel(props.item.revisionCount, props.item.hasSourceRevision))
// 与标题重复的摘要不再显示
const excerpt = computed(() => {
  const text = props.item.excerpt?.replace(/\s+/g, ' ').trim() ?? ''
  return isRedundantExcerpt(props.item.title, text) ? '' : text
})
</script>

<template>
  <article class="sd-feed-row flex border-b border-line-soft last:border-0">
    <NuxtLink :to="detailTo" :external="Boolean(shareUrl)" :target="shareUrl ? '_blank' : undefined" class="group flex min-w-0 flex-1 gap-3.5 px-4 py-4 transition-colors hover:bg-line-soft/70 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-brand sm:gap-6 sm:px-5 sm:py-[18px]" @click.capture="!to && !shareUrl && openWithCover($event, item.id)">
      <div class="min-w-0 flex-1">
        <!-- 来源行：谁、在哪、什么时候 -->
        <p class="flex min-w-0 items-center gap-1.5 text-[13px] leading-5 text-muted">
          <span v-if="community" class="inline-flex shrink-0 items-center gap-1.5 font-semibold text-ink-2">
            <span class="size-[7px] rounded-full" :class="community.dot" aria-hidden="true" /><template v-if="!account.includes(community.label)">{{ community.label }}</template>
          </span>
          <span v-else class="grid size-4 shrink-0 place-items-center rounded-full text-[8px] font-bold text-white" :class="platform.badge" aria-hidden="true">{{ platform.short }}</span>
          <span class="inline-flex min-w-0 items-center gap-1">
            <span class="truncate">{{ account }}</span>
            <BadgeCheck v-if="item.identity === 'official'" :size="14" class="shrink-0 text-brand" aria-label="官方" role="img" />
          </span>
          <span v-if="account !== platform.label" class="shrink-0 text-faint before:mr-1.5 before:content-['·'] max-sm:hidden">{{ platform.label }}</span>
          <time v-if="!shareUrl" class="shrink-0 whitespace-nowrap tabular-nums text-faint before:mr-1.5 before:content-['·']" :title="item.publishedAt">{{ timeLabel }}</time>
        </p>
        <p class="mt-1 line-clamp-2 text-pretty text-[17px] font-semibold leading-[1.4] text-ink transition-colors group-hover:text-brand-ink" :class="hangClass(item.title)">
          {{ item.brief?.headline && isGitRepo ? `${item.title} · ${item.brief.headline}` : item.title }}
        </p>
        <p v-if="item.brief?.tagline" class="mt-1 line-clamp-2 text-sm leading-relaxed text-ink-2">
          <span class="mr-1 inline-flex items-center gap-0.5 rounded bg-brand-soft px-1.5 py-0.5 align-middle text-xs font-semibold text-brand-ink">
            <Sparkles :size="10" aria-hidden="true" />AI
          </span>
          {{ item.brief.tagline }}
        </p>
        <p v-else-if="excerpt" class="mt-1 text-sm leading-relaxed text-muted" :class="showCover ? 'line-clamp-1 max-sm:hidden' : 'line-clamp-2'">{{ excerpt }}</p>
        <p v-else-if="!shareUrl && item.previewMode === 'external_only'" class="mt-1 text-xs text-amber-700 dark:text-amber-300">
          平台公开接口未返回正文或图片，可直接打开原文核对。
        </p>
        <!-- 附加信号：没有就不占行 -->
        <div class="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px] text-muted empty:hidden">
          <span v-if="viewLabel" class="inline-flex items-center gap-1" :class="{ 'text-ok': isGitRepo }">
            <Flame v-if="isHot" :size="13" class="text-hot" aria-hidden="true" /><span class="num font-semibold" :class="{ 'text-ink-2': !isGitRepo }">{{ viewLabel }}</span>{{ viewUnit }}
          </span>
          <span v-if="deltaLabel" class="num rounded-full bg-hot/10 px-1.5 py-0.5 text-xs font-bold text-hot">{{ deltaLabel }} / 24h</span>
          <span
            v-if="revisionLabel"
            class="inline-flex h-5 items-center gap-1 rounded-lg px-1.5 text-xs font-semibold"
            :class="item.hasSourceRevision ? 'bg-amber-500/12 text-amber-700 dark:bg-amber-400/15 dark:text-amber-300' : 'bg-chip text-ink-2'"
          >
            <GitCompareArrows :size="11" aria-hidden="true" />{{ revisionLabel }}
          </span>
          <span v-if="typeBadgeLabel" class="rounded-lg bg-chip px-1.5 py-0.5 text-xs font-medium text-ink-2">{{ typeBadgeLabel }}</span>
          <SubtitleBadge v-if="item.hasSubtitles" />
          <span v-if="isGitRepo && item.metrics?.like" class="num inline-flex items-center gap-1">
            <Star :size="11" class="text-faint" aria-hidden="true" />{{ formatCompactStars(item.metrics.like) }}
          </span>
          <span v-if="isGitRepo && item.metrics?.fork" class="num inline-flex items-center gap-1">
            <GitFork :size="11" class="text-faint" aria-hidden="true" />{{ formatCompactStars(item.metrics.fork) }}
          </span>
          <span v-if="item.platform === 'xiaoheihe' && item.metrics?.like != null" class="num">{{ item.metrics.like.toLocaleString('zh-CN') }} 赞</span>
          <span v-if="item.platform === 'xiaoheihe' && item.metrics?.reply != null" class="num">{{ item.metrics.reply.toLocaleString('zh-CN') }} 评论</span>
          <span v-if="isGitPlatform && !isGitRepo && item.metrics?.reply" class="num">{{ item.metrics.reply.toLocaleString('zh-CN') }} 评论</span>
          <span v-if="shareUrl" class="inline-flex items-center gap-0.5 text-brand-ink">
            查看原帖 <ArrowUpRight :size="12" aria-hidden="true" />
          </span>
          <span v-if="item.translated" class="font-medium text-sky-600 dark:text-sky-400">机翻已译</span>
          <span v-if="item.mergedInto" class="text-brand-ink">已并入事件</span>
          <span v-for="k in keywords" :key="k" class="rounded-lg bg-chip px-1.5 py-0.5 text-xs text-ink-2 max-sm:hidden">{{ k }}</span>
        </div>
      </div>
      <div v-if="showCover" class="aspect-[4/3] w-[108px] shrink-0 self-start overflow-hidden rounded-xl bg-chip sm:aspect-[16/10] sm:w-[160px]">
        <img
          referrerpolicy="no-referrer"
          loading="lazy"
          sizes="(min-width: 640px) 160px, 108px"
          :srcset="imageSrcset(item.cover, [160, 320])"
          :src="imageUrl(item.cover, 320)"
          alt=""
          decoding="async"
          data-cover
          class="sd-tile-img size-full object-cover"
          @error="coverFailed = true"
        >
      </div>
    </NuxtLink>
    <!-- 行内操作放在整行链接之外，避免嵌套 <a> -->
    <a
      v-if="item.cover && imageMode === 'link'"
      :href="item.cover"
      target="_blank"
      rel="noopener noreferrer"
      class="mr-3 inline-flex shrink-0 self-center items-center gap-1 rounded-lg border border-line px-2.5 py-1.5 text-xs text-ink-2 transition-colors hover:bg-chip"
    >
      <ImageIcon :size="13" aria-hidden="true" />图片
    </a>
    <a
      v-if="!shareUrl && item.previewMode === 'external_only' && item.originalUrl"
      :href="item.originalUrl"
      target="_blank"
      rel="noopener"
      class="mr-3 inline-flex shrink-0 self-center items-center gap-1 rounded-lg border border-amber-500/25 px-2.5 py-1.5 text-xs text-amber-700 transition-colors hover:bg-amber-500/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-amber-500 dark:text-amber-300"
    >
      原文 <ArrowUpRight :size="13" />
    </a>
  </article>
</template>
