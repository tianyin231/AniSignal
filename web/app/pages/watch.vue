<script setup lang="ts">
import { Bot, Check, ChevronRight, GitCompareArrows, Mail, Radar, ScanSearch } from 'lucide-vue-next'
import type { AccountOverview, CustomQuota, NotificationStatus } from '~/composables/useAccountCenter'
import { MAX_KEYWORDS } from '~/composables/useAccountCenter'
import { loginRoute } from '~/utils/safe-redirect'

useSeoMeta({ title: '订阅与通知 · AniSignal', description: '关键词关注、邮件早报、QQ 机器人、定制监控与 RSS 订阅：按需组合接收更新的方式。' })

// 订阅与通知：按接收方式组织。未登录时说明各方式，登录后展示当前状态并直达设置。
const { user, loaded } = useAuth()
interface BotClient { enabled: boolean, online: boolean, target_count: number }
interface Status { overview?: AccountOverview, notifications?: NotificationStatus, quota?: CustomQuota, bots?: BotClient[] }
const status = ref<Status | null>(null)

async function loadStatus() {
  const pick = <T,>(result: PromiseSettledResult<T>) => (result.status === 'fulfilled' ? result.value : undefined)
  const [overview, notifications, quota, bots] = await Promise.allSettled([
    $fetch<AccountOverview>('/api/account/overview'),
    $fetch<NotificationStatus>('/api/account/notifications'),
    $fetch<CustomQuota>('/api/account/custom-quota'),
    $fetch<BotClient[]>('/api/account/bot-clients'),
  ])
  status.value = { overview: pick(overview), notifications: pick(notifications), quota: pick(quota), bots: pick(bots) }
}
watch(user, (value) => {
  if (value) loadStatus()
  else status.value = null
}, { immediate: import.meta.client })

type Tone = 'on' | 'off' | 'idle'
interface Channel {
  key: string
  icon: typeof Mail
  tile: string
  title: string
  text: string
  points: string[]
  to: string
  action: string
  extra?: { label: string, to: string }
  state: () => { tone: Tone, text: string } | null
}
const channels: Channel[] = [
  {
    key: 'keywords',
    icon: ScanSearch,
    tile: 'bg-brand-soft text-brand-ink',
    title: '关键词关注流',
    text: '把你关心的角色、版本和商品名设为关键词，站内新内容命中即收进你的关注流。',
    points: ['标题命中任一关键词即收录', '可限定游戏、排除噪音词', `最多 ${MAX_KEYWORDS} 个关键词`],
    to: '/account',
    action: '管理关键词',
    state: () => {
      const o = status.value?.overview
      if (!o) return null
      return o.keywords_enabled
        ? { tone: 'on', text: `${o.keywords_enabled} 个关键词启用 · ${o.feed_total.toLocaleString('zh-CN')} 条命中` }
        : { tone: 'idle', text: '还没有启用的关键词' }
    },
  },
  {
    key: 'email',
    icon: Mail,
    tile: 'bg-hsr-soft text-hsr-ink',
    title: '邮件通知',
    text: '每日早报按偏好汇总站内动态；重要变化与官方原文修订支持即时提醒。',
    points: ['每天 08:00 每日早报，08:30 周期日报 / 周报', '重要变化与官方原文修订即时提醒', '支持手动生成 AI 摘要邮件与 Webhook 推送'],
    to: '/account?tab=notify',
    action: '通知设置',
    extra: { label: '浏览周期报告', to: '/reports' },
    state: () => {
      const n = status.value?.notifications
      if (!n) return null
      if (!n.enabled) return { tone: 'off', text: '未开启' }
      const extras = [n.instant_enabled ? '重要变化' : '', n.revision_enabled ? '官方原文修订' : ''].filter(Boolean)
      return { tone: 'on', text: extras.length ? `已开启 · 含 ${extras.join(' / ')}` : '已开启 · 仅每日早报' }
    },
  },
  {
    key: 'bot',
    icon: Bot,
    tile: 'bg-ai-soft text-ai-ink',
    title: 'QQ 机器人',
    text: '给自己的 AstrBot 装上 AniSignal 插件，在群里查活动、兑换码和商品，并按会话推送。',
    points: ['用账号中心签发的专用 Token 接入', '按会话选择推送的游戏与内容', '群聊、私聊都可用'],
    to: '/account?tab=notify#bot-access',
    action: '管理接入',
    extra: { label: '接入守则', to: '/bot-rules' },
    state: () => {
      const bots = status.value?.bots?.filter(bot => bot.enabled)
      if (!bots) return null
      if (!bots.length) return { tone: 'idle', text: '还没有接入' }
      const online = bots.filter(bot => bot.online).length
      const sessions = bots.reduce((sum, bot) => sum + bot.target_count, 0)
      return { tone: online ? 'on' : 'idle', text: `${bots.length} 个接入${online ? ` · ${online} 个在线` : ' · 等待连接'} · ${sessions} 个会话` }
    },
  },
  {
    key: 'custom',
    icon: Radar,
    tile: 'bg-arknights-soft text-arknights-ink',
    title: '定制监控',
    text: '针对站内未收录的网页、RSS 源或社区账号自建监控；公开后可在定制监控频道共享。',
    points: ['支持 RSS 订阅、单页变更与列表更新', '支持 B 站、YouTube、Steam 与小黑盒', '支持关键词筛选与新内容邮件推送'],
    to: '/account?tab=custom',
    action: '管理监控',
    extra: { label: '浏览公开监控', to: '/custom' },
    state: () => {
      const q = status.value?.quota
      if (!q) return null
      if (!q.admitted) return { tone: 'off', text: '尚未开通使用权限' }
      return { tone: q.used ? 'on' : 'idle', text: `已用 ${q.used} / ${q.max_feeds} 项监控` }
    },
  },
]
const DOT: Record<Tone, string> = { on: 'bg-ok', off: 'bg-faint', idle: 'bg-warn' }
const signedIn = computed(() => loaded.value && !!user.value)
</script>

<template>
  <div>
    <PageHead title="订阅与通知" inline>
      <NuxtLink v-if="!signedIn" :to="loginRoute('/watch')" class="btn-primary sd-press inline-flex h-10 items-center !rounded-xl px-5">登录 / 注册</NuxtLink>
      <NuxtLink v-else to="/account" class="panel sd-press inline-flex h-10 items-center gap-1 !rounded-xl px-4 text-sm font-semibold text-ink-2 hover:text-ink">账号中心<ChevronRight :size="16" aria-hidden="true" /></NuxtLink>
    </PageHead>

    <section aria-labelledby="account-channels">
      <h2 id="account-channels" class="wall-surface mb-3 w-fit text-[17px] font-bold text-ink">{{ signedIn ? '我的接收方式' : '登录后开启' }}</h2>
      <div class="grid gap-3 md:grid-cols-2 md:gap-4 3xl:grid-cols-4">
        <!-- 整张卡片都可点，页面里只留登录一个主按钮 -->
        <article v-for="channel in channels" :key="channel.key" class="panel sd-press group relative flex flex-col p-4 sm:p-5">
          <header class="flex items-center gap-3">
            <span class="grid size-10 shrink-0 place-items-center rounded-xl sm:size-11" :class="channel.tile" aria-hidden="true">
              <component :is="channel.icon" :size="20" />
            </span>
            <h3 class="min-w-0 flex-1 text-[17px] font-bold text-ink">
              <NuxtLink :to="signedIn ? channel.to : loginRoute(channel.to)" class="transition-colors after:absolute after:inset-0 after:rounded-[inherit] group-hover:text-brand-ink">{{ channel.title }}</NuxtLink>
            </h3>
            <ChevronRight :size="18" class="shrink-0 text-faint transition-transform group-hover:translate-x-0.5" aria-hidden="true" />
          </header>
          <p class="mt-2.5 text-[14px] leading-relaxed text-muted">{{ channel.text }}</p>
          <ul class="mt-3 space-y-1.5 max-md:hidden">
            <li v-for="point in channel.points" :key="point" class="flex items-start gap-2 text-[13px] text-ink-2">
              <Check :size="15" class="mt-0.5 shrink-0 text-ok" aria-hidden="true" />{{ point }}
            </li>
          </ul>
          <footer v-if="signedIn || channel.extra" class="mt-auto flex min-h-9 flex-wrap items-center gap-x-4 gap-y-1 pt-3 text-[13px]">
            <span v-if="signedIn" class="flex min-w-0 items-center gap-2 text-ink-2">
              <template v-if="channel.state()">
                <span class="size-2 shrink-0 rounded-full" :class="DOT[channel.state()!.tone]" aria-hidden="true" />
                {{ channel.state()!.text }}
              </template>
              <template v-else>
                <span class="size-2 shrink-0 rounded-full bg-line" aria-hidden="true" />
                <span class="sd-skeleton h-3.5 w-36 rounded" aria-hidden="true" />
                <span class="sr-only">正在读取当前状态…</span>
              </template>
            </span>
            <NuxtLink v-if="channel.extra" :to="channel.extra.to" class="link relative z-10 inline-flex min-h-9 items-center" :class="{ 'ml-auto': signedIn }">{{ channel.extra.label }}</NuxtLink>
          </footer>
        </article>
      </div>
    </section>

    <section class="mt-7 md:mt-9" aria-labelledby="open-channels">
      <h2 id="open-channels" class="wall-surface mb-3 w-fit text-[17px] font-bold text-ink">免登录直接用</h2>
      <div class="grid items-start gap-3 md:grid-cols-2 md:gap-4">
        <div class="space-y-3 md:space-y-4">
          <RssSubscribe />
          <article class="panel sd-press group relative flex items-center gap-3 p-4 sm:p-5">
            <span class="grid size-10 shrink-0 place-items-center rounded-xl bg-brand-soft text-brand-ink" aria-hidden="true"><GitCompareArrows :size="19" /></span>
            <h3 class="min-w-0 flex-1 text-[16px] font-bold text-ink">
              <NuxtLink to="/official?community=all&revised=1" class="transition-colors after:absolute after:inset-0 after:rounded-[inherit] group-hover:text-brand-ink">官方原文修订对比</NuxtLink>
            </h3>
            <a href="/rss.xml?community=all&amp;revised_only=true" class="link relative z-10 inline-flex min-h-10 items-center text-[13px]">RSS</a>
            <ChevronRight :size="18" class="shrink-0 text-faint transition-transform group-hover:translate-x-0.5" aria-hidden="true" />
          </article>
        </div>
        <McpConnect />
      </div>
    </section>
  </div>
</template>
