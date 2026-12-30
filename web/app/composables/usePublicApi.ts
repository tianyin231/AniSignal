/**
 * 公开 API 客户端（无需鉴权）：内容流、来源健康、统计。
 */

import type { ContentBrief } from '~/utils/git-trending'

export interface PublicContentItem {
  id: number
  has_subtitles?: boolean
  platform: string
  content_type: string
  external_id: string
  url: string | null
  title: string | null
  text_excerpt: string | null
  published_at: string | null
  collected_at: string
  source_name: string | null
  identity: string
  category: string | null
  metrics: Record<string, number> | null
  cover: string | null
  media_list?: string[]
  media_count?: number
  topics?: string[]
  brief?: ContentBrief | null
  preview_mode: 'full' | 'partial' | 'external_only'
  matched_keywords: string[]
  community?: string
  delta_view?: number | null
  revision_count?: number
  has_source_revision?: boolean
}

export interface FeedOverviewItem {
  id: number
  platform: string
  content_type: string
  title: string
  excerpt: string | null
  brief?: ContentBrief | null
  cover: string | null
  media_count: number
  source_name: string | null
  published_at: string | null
  collected_at: string
  metrics: Record<string, number> | null
  topics: string[]
  url: string | null
}

export interface FeedOverview {
  community: string
  has_source_columns: boolean
  total_count: number
  recent_24h_count: number
  brief_count: number
  ai_summary: boolean
  updated_at: string | null
  checked_at?: string | null
  stale: boolean
  lead: FeedOverviewItem | null
  hot_items: FeedOverviewItem[]
  topics: { name: string; count: number }[]
  sources: {
    name: string
    platform: string
    target_type: string
    last_success_at: string | null
    last_change_at?: string | null
    consecutive_failures: number
  }[]
}

export interface RepoTrendingHistoryItem {
  period: 'daily' | 'weekly' | 'monthly'
  period_label: string
  appearances: number
  best_rank: number
  first_seen_key: string
  latest_key: string
  latest_rank: number
}

export interface RepoMeta {
  repo: string | null
  kind: string | null
  language: string | null
  stars: number | null
  forks: number | null
  period_stars: number | null
  tag_name: string | null
  prerelease: boolean
  labels: string[]
  readme: string | null
  trending_history: RepoTrendingHistoryItem[]
}

export interface PublicContentList {
  items: PublicContentItem[]
  total: number
  /** 账号中心关注流附加：近 24 小时新采集的命中条数 */
  new_today?: number | null
  feed_status?: { automatic: boolean, updated_at: string | null, checked_at?: string | null, stale: boolean } | null
}

export interface HomeChanges {
  revisions: { content_id: number, title: string, community: string, parsed_at: string, change_label: string }[]
  products: { slug: string, name: string, community: string, updated_at: string, label: string }[]
}

export interface CalendarEntry {
  id: number
  content_id: number
  title: string
  kind: string
  start_at: string | null
  end_at: string | null
  all_day: boolean
  delayed: boolean
  community?: string
  url: string | null
}

export interface CalendarDto {
  ongoing: CalendarEntry[]
  upcoming: CalendarEntry[]
  recent: CalendarEntry[]
  ended: CalendarEntry[]
}

export interface RedeemCodeDto {
  code: string
  community?: string
  expires_at: string | null
  created_at: string
  published_at?: string | null
  source_kind?: 'official' | 'community' | string
  source_count?: number
  server?: 'cn' | 'global' | 'all' | string | null
  reward?: string | null
  expiry_estimated?: boolean
  url: string | null
}

export interface CodesDto {
  items: RedeemCodeDto[]
  total: number
}

export interface PublicSourceHealth {
  enabled_total: number
  total: number
  failed: number
  pending: number
}

export interface PublicSource {
  name: string
  platform: string
  target_type: string
  enabled: boolean
  last_success_at: string | null
  last_change_at?: string | null
  consecutive_failures: number
  community?: string
}

export interface PublicStats {
  total_contents: number
  by_platform: Record<string, number>
  official_contents: number
  latest_collected_at: string | null
}

export interface StatisticsOverview {
  ai: {
    days: Array<{ date: string, calls: number, input_tokens: number, output_tokens: number, total_tokens: number }>
    lifetime_calls: number
    success_rate: number | null
    review_total: number
    reviewed: number
    by_task: Record<string, number>
  }
  range_days: number
  generated_at: string
  details_since: string | null
  totals: {
    total_contents: number
    official_contents: number
    community_contents: number
    period_new: number
    collection_runs: number
    failed_runs: number
    success_rate: number
    items_found: number
    items_new: number
    yield_rate: number
    latest_collection_at: string | null
  }
  trend: Array<{ date: string; total: number; official: number; community: number }>
  platforms: Array<{ platform: string; total: number; official: number; community: number; share: number }>
  identities: Array<{ identity: string; total: number; share: number }>
  keywords: Array<{ keyword: string; contents: number }>
  collection: Array<{
    date: string
    runs: number
    failed: number
    items_found: number
    items_new: number
    detailed_runs: number
    items_fetched: number
    items_filtered: number
    items_updated: number
  }>
  targets: Array<{
    target_id: number
    label: string
    platform: string
    target_type: string
    runs: number
    items_found: number
    items_new: number
    yield_rate: number
  }>
  recent_runs: Array<{
    id: number
    target: string
    platform: string
    status: string
    started_at: string
    finished_at: string | null
    duration_ms: number | null
    items_fetched: number | null
    items_filtered: number | null
    items_found: number
    items_new: number
    items_updated: number | null
  }>
}

export interface ApiEventSource {
  platform: string
  account: string | null
  title: string | null
  region: string
  published_at: string | null
  url: string | null
  content_id: number | null
  identity?: string
  revision_count?: number
  has_source_revision?: boolean
}

export interface ApiEventCorrection {
  at: string
  actor: string
  note: string
}

export interface ApiEvent {
  id: number
  title: string
  summary: string | null
  summary_status: string | null
  summary_updated_at: string | null
  category: string
  product_id: number | null
  product_slug: string | null
  identity: string
  importance: boolean
  manual_locked: boolean
  confidence: string
  confidence_reason: string | null
  conclusion: string | null
  status_label: string | null
  facts: { label: string; value: string }[]
  matched_keywords: string[]
  regions: string[]
  evidence_count: number
  community?: string
  sources: ApiEventSource[]
  conflicts: ApiEventSource[]
  corrections: ApiEventCorrection[]
  first_seen_at: string | null
  latest_evidence_at: string | null
  updated_at: string | null
}

export interface ApiEventList {
  items: ApiEvent[]
  total: number
}

/** 列表卡片用的精简事件：只含标题、时间与来源平台。 */
export type ApiEventBrief = Pick<ApiEvent, 'id' | 'title' | 'community' | 'latest_evidence_at' | 'first_seen_at'> & {
  sources: Pick<ApiEventSource, 'platform'>[]
}

export interface ApiProductStage {
  label: string
  state: 'done' | 'current' | 'pending'
  tone: string | null
  date: string | null
  evidence: number | null
  note: string | null
}

export interface FulfillmentAxis {
  key: 'official' | 'consumer' | 'quality'
  label: string
  state: string
  state_label: string
  summary: string
  verified_count: number
  automated_count?: number
  manual_count?: number
  candidate_count: number
  updated_at: string | null
  signal_ids: number[]
  ai_preview: string
}

export interface FulfillmentSnapshot {
  official: FulfillmentAxis
  consumer: FulfillmentAxis
  quality: FulfillmentAxis
  sample_count: number
  candidate_total: number
  automated_count?: number
  manual_count?: number
  observation_count?: number
  automation_mode?: 'automatic'
  last_verified_at: string | null
  updated_at?: string | null
}

export interface ApiProductSignal {
  id: number
  product_id: number
  community?: string
  signal_type: string
  signal_label: string
  actor_type: string
  review_status: 'candidate' | 'verified' | 'rejected' | 'conflict'
  review_method?: 'ai' | 'rule' | 'manual' | 'pending'
  review_reason?: string
  ai_hint?: { kind: string; confidence: number; reason: string } | null
  occurred_at: string | null
  summary: string
  confidence: number
  source_method: string
  acquisition_type: 'unknown' | 'self_purchase' | 'seeded'
  claim_quote: string | null
  content_id: number
  content_title: string | null
  platform: string
  account: string | null
  url: string | null
  review_note: string | null
  updated_at: string | null
}

export interface ApiProductSignalList {
  items: ApiProductSignal[]
  total: number
}

export interface ProductBrief {
  archived: boolean
  unboxing_accounts: number
  unboxing_from: string | null
  unboxing_to: string | null
  unboxing_note: string
  quality_accounts: number
  quality_latest: string | null
  official_text: string
  official_registered: boolean
}

export interface ApiProduct {
  id: number
  slug: string
  name: string
  product_type?: string | null
  images?: string[]
  images_source_url?: string | null
  community?: string
  publisher: string | null
  skus: string[]
  price_note: string | null
  presale_at: string | null
  balance_window: string | null
  original_ship_at: string | null
  ship_note: string | null
  watch_terms: string[]
  monitor_status?: 'watching' | 'archived'
  source_url?: string | null
  brief?: ProductBrief
  monitor?: {
    auto: boolean
    reason?: string | null
    ship_date?: string | null
    expected_date?: string | null
    next_run_at?: string | null
    target_id: number
    keyword: string
    enabled: boolean
    interval_minutes: number
    min_views: number
    tier: string
  } | null
  stage_hint: number
  current_stage: number
  stage_label: string
  stage_source: 'signals' | 'unverified' | 'automatic' | 'ai' | 'manual'
  stage_reason: string
  stage_updated_at: string | null
  stage_evidence_ids: number[]
  official_status: string
  official_evidence_count: number
  consumer_status: string
  consumer_evidence_count: number
  evidences: ApiProductEvidence[]
  stages: ApiProductStage[]
  fulfillment: FulfillmentSnapshot
  latest_candidate?: {
    summary: string
    signal_label: string
    occurred_at: string | null
    content_id: number
  } | null
  updated_at: string | null
}

export interface ApiProductEvidence {
  content_id: number
  title: string | null
  platform: string
  account: string | null
  identity: string
  category: string | null
  published_at: string | null
  url: string | null
}

export interface ApiProductList {
  items: ApiProduct[]
}

export interface ContentMetricPoint {
  captured_at: string
  metrics: Record<string, number>
}

export interface SubtitleTrack {
  language: string
  cues: { start: number, end: number, text: string }[]
}

export interface ContentDetail {
  id: number
  subtitle_pages?: number[]
  column_key?: string | null
  community: string
  news: { headline: string; summary: string; kind: 'report' | 'rumor' } | null
  platform: string
  content_type: string
  external_id: string
  url: string | null
  title: string | null
  text: string | null
  text_html: string | null
  text_truncated: boolean
  published_at: string | null
  collected_at: string
  last_seen_at: string | null
  source_name: string | null
  source_identity: string | null
  identity: string
  media: string[]
  metrics: Record<string, number> | null
  metrics_history: ContentMetricPoint[]
  event: { id: number; title: string; category: string; confidence: string } | null
  translation: { lang: string; text: string; model: string | null } | null
  brief?: ContentBrief | null
  topics?: string[]
  repo_meta?: RepoMeta | null
  matched_keywords: string[]
  version: number | null
  revision_count?: number
  has_source_revision?: boolean
  preview_mode: 'full' | 'partial' | 'external_only'
}

export interface ContentDiffSegment {
  op: 'equal' | 'delete' | 'insert'
  text: string
}

export interface ContentDiffLine {
  op: 'equal' | 'delete' | 'insert'
  old_no: number | null
  new_no: number | null
  text: string
  segments: ContentDiffSegment[] | null
}

export interface ContentDiffHunk {
  old_start: number
  new_start: number
  lines: ContentDiffLine[]
}

export interface ContentDiffStats {
  added_lines: number
  removed_lines: number
  title_changed: boolean
  media_added: number
  media_removed: number
}

export interface ContentVersionItem {
  version: number
  parsed_at: string
  origin: 'source' | 'admin'
  title: string
  text_length: number
  media_count: number
}

export interface ContentVersionDiff {
  from_version: number
  to_version: number
  from_parsed_at: string
  to_parsed_at: string
  to_origin: 'source' | 'admin'
  title_changed: boolean
  title_segments: ContentDiffSegment[]
  hunks: ContentDiffHunk[]
  media_added: string[]
  media_removed: string[]
  stats: ContentDiffStats
  truncated: boolean
}

export interface ContentVersionHistory {
  content_id: number
  latest_version: number
  revision_count: number
  has_source_revision: boolean
  versions: ContentVersionItem[]
  diff: ContentVersionDiff | null
}

export interface SteamPulsePoint {
  ts: string
  player_count: number
}

export interface SteamPulseApp {
  app_id: number
  community?: string | null
  name: string
  store_url: string
  player_count: number | null
  peak_24h: number | null
  peak_window: number | null
  global_positive: number | null
  global_negative: number | null
  global_rate: number | null
  global_score_desc: string | null
  global_score_label: string | null
  cn_positive: number | null
  cn_negative: number | null
  cn_rate: number | null
  price_formatted: string | null
  discount_percent: number
  captured_at: string
  series: SteamPulsePoint[]
}

export interface SteamPulseResponse {
  community: string
  hours: number
  apps: SteamPulseApp[]
}

export function usePublicApi() {
  const config = useRuntimeConfig()
  // SSR 直连 FastAPI；浏览器走同源（Nitro routeRules 代理）
  const baseURL = import.meta.server ? config.apiSsrBase : config.public.apiBase
  // 服务端渲染直连后端时带上访客的 Cookie，账号屏蔽的分区在首屏就被过滤；浏览器请求自动携带。
  const headers = import.meta.server ? useRequestHeaders(['cookie']) : undefined
  const api = $fetch.create({ baseURL, timeout: 15_000, retry: 0, headers })
  return { api }
}
