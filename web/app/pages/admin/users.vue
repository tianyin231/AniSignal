<script setup lang="ts">
import type { AdminBotCapacity, AdminDelivery, AdminUser, AdminUserDetail, AdminUserList } from '~/utils/admin-types'
import { fmtTime } from '~/utils/admin-types'
import { copyText } from '~/utils/clipboard'
import { Ban, CheckCircle2, Copy, KeyRound, Mail, RotateCw, Search, Send } from 'lucide-vue-next'

definePageMeta({ layout: 'admin', middleware: 'admin-auth' })
useSeoMeta({ title: '用户管理 · AniSignal 管理看板' })

const { api } = useAdminApi()
const { smtpConfigured } = useSiteConfig()
const toast = useAdminToast()

/* ---------- 待用注册验证码（无 SMTP 或发信失败时留存） ---------- */
interface EmailCodeItem {
  id: number
  email: string
  code: string | null
  attempts: number
  expires_at: string
  used: boolean
  sent_via_smtp: boolean
}
const emailCodes = ref<EmailCodeItem[]>([])
const unusedPlainCodes = computed(() => emailCodes.value.filter(c => !c.used && c.code))

async function refreshEmailCodes() {
  try {
    emailCodes.value = await api<EmailCodeItem[]>('/api/admin/email-codes', { query: { limit: 20 } })
  } catch { /* 不阻塞用户列表 */ }
}
onMounted(refreshEmailCodes)

async function copyRegCode(code: string) {
  if (await copyText(code)) toast.ok(`已复制验证码 ${code}`)
}

/* ---------- 用户快查（万级规模：服务端分页 + 显式查询） ---------- */
const items = ref<AdminUser[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = 50
const qInput = ref('')
const q = ref('')
const statusFilter = ref('')
const verifiedFilter = ref('')
const loading = ref(false)
const error = ref<string | null>(null)
const busyId = ref<number | null>(null)

async function refresh() {
  loading.value = true
  error.value = null
  try {
    const query: Record<string, string | number> = { page: page.value, page_size: pageSize }
    if (q.value.trim()) query.q = q.value.trim()
    if (statusFilter.value) query.user_status = statusFilter.value
    if (verifiedFilter.value) query.verified = verifiedFilter.value
    const data = await api<AdminUserList>('/api/admin/users', { query })
    items.value = data.items
    total.value = data.total
  } catch (exc: any) {
    error.value = exc?.message ?? String(exc)
  } finally {
    loading.value = false
  }
}
onMounted(refresh)
watch(page, refresh)

function applyFilters() {
  page.value = 1
  q.value = qInput.value
  refresh()
}
watch([statusFilter, verifiedFilter], () => {
  page.value = 1
  q.value = qInput.value
  refresh()
})

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)))

/* ---------- 详情模态框（关键词订阅 / 邮件记录） ---------- */
const detail = ref<AdminUserDetail | null>(null)
const detailLoading = ref(false)
const showDetail = ref(false)
const capacityBusy = ref(false)
const capacityForm = reactive<{ max_bot_clients: number | '', max_bot_targets: number | '' }>({ max_bot_clients: '', max_bot_targets: '' })

function applyBotCapacity(capacity: AdminBotCapacity) {
  capacityForm.max_bot_clients = capacity.overrides.max_bot_clients ?? ''
  capacityForm.max_bot_targets = capacity.overrides.max_bot_targets ?? ''
}

async function openDetail(user: AdminUser) {
  detailLoading.value = true
  detail.value = null
  showDetail.value = true
  try {
    detail.value = await api<AdminUserDetail>(`/api/admin/users/${user.id}`)
    applyBotCapacity(detail.value.bot_capacity)
  } catch (exc: any) {
    toast.err(`详情加载失败：${exc?.message ?? exc}`)
    showDetail.value = false
  } finally {
    detailLoading.value = false
  }
}

function closeDetail() {
  if (capacityBusy.value) return
  showDetail.value = false
}

async function saveBotCapacity(reset = false) {
  if (!detail.value || capacityBusy.value) return
  const userId = detail.value.id
  capacityBusy.value = true
  try {
    const capacity = await api<AdminBotCapacity>(`/api/admin/users/${userId}/bot-capacity`, {
      method: 'PATCH',
      body: {
        max_bot_clients: reset || capacityForm.max_bot_clients === '' ? null : capacityForm.max_bot_clients,
        max_bot_targets: reset || capacityForm.max_bot_targets === '' ? null : capacityForm.max_bot_targets,
      },
    })
    detail.value.bot_capacity = capacity
    applyBotCapacity(capacity)
    toast.ok(reset ? '机器人推送容量已恢复默认' : '机器人推送容量已保存')
  } catch (exc: any) {
    toast.err(`容量保存失败：${exc?.data?.detail ?? exc?.message ?? exc}`)
  } finally {
    capacityBusy.value = false
  }
}

/* ---------- 单发邮件模态框 ---------- */
const showMail = ref(false)
const mailTarget = ref<AdminUser | null>(null)
const mailSubject = ref('')
const mailBody = ref('')
const mailBusy = ref(false)

function openMail(user: AdminUser) {
  mailTarget.value = user
  mailSubject.value = ''
  mailBody.value = ''
  showMail.value = true
}

function closeMail() {
  showMail.value = false
}

async function sendMail() {
  if (!mailTarget.value || mailBusy.value) return
  if (!mailSubject.value.trim() || !mailBody.value.trim()) {
    toast.err('主题与正文不能为空')
    return
  }
  if (!confirm(`向 ${mailTarget.value.email} 发送「${mailSubject.value}」？`)) return
  mailBusy.value = true
  try {
    await api(`/api/admin/users/${mailTarget.value.id}/email`, {
      method: 'POST',
      body: { subject: mailSubject.value, body: mailBody.value },
    })
    toast.ok(`已进入发送队列：${mailTarget.value.email}`)
    showMail.value = false
    await refreshDeliveries()
    if (showDetail.value && detail.value?.id === mailTarget.value.id) await openDetail(mailTarget.value)
  } catch (exc: any) {
    toast.err(`发送失败：${exc?.data?.detail ?? exc?.message ?? exc}`)
  } finally {
    mailBusy.value = false
  }
}

function onModalKeydown(ev: KeyboardEvent) {
  if (ev.key === 'Escape') {
    if (showReset.value) closeReset()
    else if (showMail.value) closeMail()
    else if (showDetail.value) closeDetail()
  }
}

onMounted(() => window.addEventListener('keydown', onModalKeydown))
onBeforeUnmount(() => window.removeEventListener('keydown', onModalKeydown))

/* ---------- 封禁 / 解封 / 订阅开关 ---------- */
async function setBanned(user: AdminUser, banned: boolean) {
  if (busyId.value) return
  let reason = ''
  if (banned) {
    reason = prompt(`封禁 ${user.email}：填写封禁原因（用户可见于管理端，可留空）`) ?? ''
    if (reason === null) return
    if (!confirm(`确认封禁 ${user.email}？将立即踢出其全部登录会话。`)) return
  } else if (!confirm(`确认解除 ${user.email} 的封禁？`)) {
    return
  }
  busyId.value = user.id
  try {
    const body: Record<string, unknown> = { banned }
    if (banned) body.ban_reason = reason
    const updated = await api<AdminUser>(`/api/admin/users/${user.id}`, { method: 'PATCH', body })
    Object.assign(user, updated)
    toast.ok(banned ? `已封禁 ${user.email}` : `已解封 ${user.email}`)
  } catch (exc: any) {
    toast.err(`操作失败：${exc?.data?.detail ?? exc?.message ?? exc}`)
  } finally {
    busyId.value = null
  }
}

async function verifyUser(user: AdminUser) {
  if (busyId.value) return
  if (!confirm(`直接激活验证 ${user.email}？适用于未配置 SMTP 时的管理员代核验。`)) return
  busyId.value = user.id
  try {
    const updated = await api<AdminUser>(`/api/admin/users/${user.id}/verify`, { method: 'POST' })
    Object.assign(user, updated)
    toast.ok(`已激活 ${user.email}`)
    await refreshEmailCodes()
  } catch (exc: any) {
    toast.err(`激活失败：${exc?.data?.detail ?? exc?.message ?? exc}`)
  } finally {
    busyId.value = null
  }
}

/* ---------- 管理员重置密码模态框 ---------- */
const showReset = ref(false)
const resetTarget = ref<AdminUser | null>(null)
const resetPassword = ref('')
const resetBusy = ref(false)

function openReset(user: AdminUser) {
  resetTarget.value = user
  resetPassword.value = ''
  showReset.value = true
}

function closeReset() {
  showReset.value = false
}

async function submitResetPassword() {
  if (!resetTarget.value || resetBusy.value) return
  if (resetPassword.value.length < 8) {
    toast.err('新密码至少 8 位')
    return
  }
  resetBusy.value = true
  try {
    const updated = await api<AdminUser>(`/api/admin/users/${resetTarget.value.id}/reset-password`, {
      method: 'POST',
      body: { password: resetPassword.value, verify: true },
    })
    Object.assign(resetTarget.value, updated)
    toast.ok(`已重置 ${resetTarget.value.email} 的密码并踢出旧会话`)
    showReset.value = false
    resetPassword.value = ''
  } catch (exc: any) {
    toast.err(`重置失败：${exc?.data?.detail ?? exc?.message ?? exc}`)
  } finally {
    resetBusy.value = false
  }
}

async function toggleNotification(user: AdminUser) {
  if (busyId.value) return
  busyId.value = user.id
  try {
    const updated = await api<AdminUser>(`/api/admin/users/${user.id}`, {
      method: 'PATCH',
      body: { notification_enabled: !user.notification_enabled },
    })
    Object.assign(user, updated)
    toast.ok(`${user.email} 通知订阅已${updated.notification_enabled ? '开启' : '关闭'}`)
  } catch (exc: any) {
    toast.err(`操作失败：${exc?.data?.detail ?? exc?.message ?? exc}`)
  } finally {
    busyId.value = null
  }
}

async function toggleAdmin(user: AdminUser) {
  if (busyId.value) return
  const next = !user.is_admin
  const msg = next
    ? `确认将 ${user.email} 设为站点管理员？该账号登录后可直接进入管理后台。`
    : `确认撤销 ${user.email} 的管理员权限？`
  if (!confirm(msg)) return
  busyId.value = user.id
  try {
    const updated = await api<AdminUser>(`/api/admin/users/${user.id}`, {
      method: 'PATCH',
      body: { is_admin: next },
    })
    Object.assign(user, updated)
    toast.ok(next ? `已将 ${user.email} 设为管理员` : `已撤销 ${user.email} 的管理员权限`)
  } catch (exc: any) {
    toast.err(`操作失败：${exc?.data?.detail ?? exc?.message ?? exc}`)
  } finally {
    busyId.value = null
  }
}

/* ---------- 广播邮件 ---------- */
const broadcast = reactive({ subject: '', body: '', verified_only: true })
const broadcastBusy = ref(false)

async function sendBroadcast() {
  if (broadcastBusy.value) return
  if (!broadcast.subject.trim() || !broadcast.body.trim()) {
    toast.err('主题与正文不能为空')
    return
  }
  if (!confirm(`向全部目标用户广播「${broadcast.subject}」？每位目标用户各发一封，批量入队后由后台分批投递。`)) return
  broadcastBusy.value = true
  try {
    const res = await api<{ targets: number, queued: number }>('/api/admin/users/broadcast', {
      method: 'POST',
      body: {
        subject: broadcast.subject,
        body: broadcast.body,
        verified_only: broadcast.verified_only,
        confirm: true,
      },
    })
    toast.ok(`广播已入队：${res.queued}/${res.targets} 封，后台分批投递`)
    broadcast.subject = ''
    broadcast.body = ''
    await refreshDeliveries()
  } catch (exc: any) {
    toast.err(`广播失败：${exc?.data?.detail ?? exc?.message ?? exc}`)
  } finally {
    broadcastBusy.value = false
  }
}

/* ---------- 触达记录 ---------- */
type MailDelivery = AdminDelivery & { email: string }
const deliveries = ref<MailDelivery[]>([])
const deliveriesLoading = ref(false)

async function refreshDeliveries() {
  deliveriesLoading.value = true
  try {
    const data = await api<{ items: MailDelivery[] }>('/api/admin/users/deliveries/recent', {
      query: { limit: 30 },
    })
    deliveries.value = data.items
  } catch { /* 记录拉取失败不打断页面 */ } finally {
    deliveriesLoading.value = false
  }
}
onMounted(refreshDeliveries)

const kindLabels: Record<string, string> = { admin: '单发', broadcast: '广播', morning: '早报', ai: 'AI' }
const deliveryStatusLabel: Record<string, string> = {
  pending: '待发送',
  sent: '已发送',
  failed: '失败',
  skipped: '跳过',
}
</script>

<template>
  <div class="space-y-4">
    <div class="wall-heading">
      <h1 class="text-2xl font-bold text-ink">用户管理</h1>
      <p class="mt-0.5 text-sm text-muted">快查、封禁、订阅管理与邮件触达。</p>
    </div>

    <!-- 待用注册验证码（未配置 SMTP 或发信失败时展示） -->
    <section v-if="unusedPlainCodes.length || !smtpConfigured" class="panel p-4">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <h2 class="text-sm font-semibold text-ink">待核验注册验证码</h2>
        <button type="button" class="text-xs text-brand-ink hover:underline" @click="refreshEmailCodes">刷新验证码</button>
      </div>
      <p class="mt-1 text-xs text-muted">
        未配置 SMTP 或发信失败时，新注册账号的 6 位注册码会暂存于此；也可直接在下方用户列表点击「激活」免码开通。
      </p>
      <ul v-if="unusedPlainCodes.length" class="mt-3 divide-y divide-line-soft text-xs">
        <li v-for="item in unusedPlainCodes" :key="item.id" class="flex flex-wrap items-center gap-3 py-2">
          <span class="font-medium text-ink">{{ item.email }}</span>
          <button
            type="button"
            class="mono inline-flex items-center gap-1 rounded bg-brand-soft px-2 py-0.5 font-semibold text-brand-ink hover:bg-brand/20"
            @click="copyRegCode(item.code!)"
          >
            {{ item.code }} <Copy :size="11" />
          </button>
          <span class="mono text-faint">有效至 {{ fmtTime(item.expires_at) }}</span>
        </li>
      </ul>
      <p v-else class="mt-2 text-xs text-faint">当前没有待用的未发信注册码。</p>
    </section>

    <!-- 广播邮件 -->
    <section class="panel p-4">
      <h2 class="flex items-center gap-2 text-sm font-semibold text-ink">
        <Send :size="14" /> 广播邮件
      </h2>
      <div class="mt-3 grid gap-3">
        <input
          v-model="broadcast.subject"
          placeholder="邮件主题（不超过 200 字）"
          class="input px-3 py-2 text-sm"
        />
        <textarea
          v-model="broadcast.body"
          rows="4"
          placeholder="邮件正文（纯文本，将自动套用邮件模板）"
          class="textarea px-3 py-2 text-sm"
        ></textarea>
        <div class="flex flex-wrap items-center gap-4">
          <label class="inline-flex cursor-pointer items-center gap-1.5 text-sm text-ink-2">
            <input v-model="broadcast.verified_only" type="checkbox" class="checkbox" />
            仅发给已验证用户
          </label>
          <span class="text-xs text-faint">封禁用户始终排除；按 50 人/批后台分批投递</span>
          <button
            class="btn-primary ml-auto px-4 py-2 text-sm"
            :disabled="broadcastBusy"
            @click="sendBroadcast"
          >
            {{ broadcastBusy ? '入队中…' : '发送广播' }}
          </button>
        </div>
      </div>
    </section>

    <!-- 用户快查 -->
    <section class="panel p-4">
      <div class="flex flex-wrap items-center gap-2">
        <form class="flex items-center gap-2" @submit.prevent="applyFilters">
          <input
            v-model="qInput"
            placeholder="邮箱 / 昵称"
            class="input w-56 px-3 py-2 text-sm"
          />
          <button type="submit" class="btn-primary px-4 py-2 text-sm" :disabled="loading">
            <Search :size="14" class="mr-1 inline" /> 搜索
          </button>
        </form>
        <select
          v-model="statusFilter"
          class="select px-3 py-2 text-sm"
        >
          <option value="">全部状态</option>
          <option value="active">正常</option>
          <option value="banned">已封禁</option>
        </select>
        <select
          v-model="verifiedFilter"
          class="select px-3 py-2 text-sm"
        >
          <option value="">全部验证状态</option>
          <option value="yes">已验证</option>
          <option value="no">未验证</option>
        </select>
        <span class="ml-auto text-xs text-faint">共 {{ total }} 位用户</span>
      </div>

      <p v-if="error" class="mt-3 rounded-md bg-red-500/10 px-3 py-2 text-sm text-red-600 dark:text-red-400">{{ error }}</p>

      <div class="mt-3 overflow-x-auto">
        <table class="w-full min-w-3xl text-sm">
          <thead>
            <tr class="border-b border-line-soft text-left text-xs text-muted dark:border-line">
              <th class="px-3 py-2.5 font-medium">用户</th>
              <th class="px-3 py-2.5 font-medium">状态</th>
              <th class="px-3 py-2.5 font-medium">验证</th>
              <th class="px-3 py-2.5 font-medium">通知订阅</th>
              <th class="px-3 py-2.5 font-medium">关键词</th>
              <th class="px-3 py-2.5 font-medium">注册</th>
              <th class="px-3 py-2.5 font-medium">最近登录</th>
              <th class="px-3 py-2.5 text-right font-medium">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="u in items"
              :key="u.id"
              class="border-b border-line-soft last:border-0"
              :class="u.status === 'banned' ? 'opacity-60' : ''"
            >
              <td class="px-3 py-2.5">
                <span class="font-medium">{{ u.email }}</span>
                <span v-if="u.display_name" class="ml-1.5 text-xs text-faint">{{ u.display_name }}</span>
                <span v-if="u.is_admin" class="ml-1.5 rounded bg-blue-500/10 px-1.5 py-0.5 text-[10px] font-medium text-blue-600 dark:text-blue-300">管理员</span>
              </td>
              <td class="px-3 py-2.5">
                <span
                  class="chip whitespace-nowrap"
                  :class="u.status === 'banned'
                    ? 'bg-red-500/10 text-red-600 dark:text-red-400'
                    : 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'"
                >{{ u.status === 'banned' ? '已封禁' : '正常' }}</span>
              </td>
              <td class="px-3 py-2.5 text-muted">{{ u.is_verified ? '已验证' : '未验证' }}</td>
              <td class="px-3 py-2.5">
                <button
                  class="min-h-9 cursor-pointer rounded px-2 text-xs underline-offset-2 hover:underline disabled:cursor-wait"
                  :class="u.notification_enabled ? 'text-emerald-700 dark:text-emerald-300' : 'text-faint'"
                  :disabled="busyId === u.id"
                  @click="toggleNotification(u)"
                >
                  {{ u.notification_enabled ? '已订阅' : '未订阅' }}
                </button>
              </td>
              <td class="mono px-3 py-2.5 text-muted">{{ u.keyword_count ?? 0 }}</td>
              <td class="mono px-3 py-2.5 text-xs text-faint">{{ fmtTime(u.created_at) }}</td>
              <td class="mono px-3 py-2.5 text-xs text-faint">{{ u.last_login_at ? fmtTime(u.last_login_at) : '—' }}</td>
              <td class="whitespace-nowrap px-3 py-2.5 text-right">
                <button
                  v-if="!u.is_verified"
                  class="min-h-9 rounded px-2 text-xs text-emerald-700 hover:underline disabled:cursor-wait dark:text-emerald-300"
                  :disabled="busyId === u.id"
                  @click="verifyUser(u)"
                >
                  <CheckCircle2 :size="12" class="mr-0.5 inline" />激活
                </button>
                <button class="min-h-9 rounded px-2 text-xs text-blue-600 hover:underline dark:text-blue-300" @click="openDetail(u)">详情 / 容量</button>
                <button
                  v-if="u.status === 'active'"
                  class="min-h-9 rounded px-2 text-xs hover:underline disabled:cursor-wait"
                  :class="u.is_admin ? 'text-amber-600 dark:text-amber-400' : 'text-ink-2'"
                  :disabled="busyId === u.id"
                  @click="toggleAdmin(u)"
                >
                  {{ u.is_admin ? '撤管理' : '设管理' }}
                </button>
                <button class="min-h-9 rounded px-2 text-xs text-ink-2 hover:underline" @click="openReset(u)">
                  <KeyRound :size="12" class="mr-0.5 inline" />改密
                </button>
                <button class="min-h-9 rounded px-2 text-xs text-ink-2 hover:underline" @click="openMail(u)">
                  <Mail :size="12" class="mr-0.5 inline" />邮件
                </button>
                <button
                  class="min-h-9 rounded px-2 text-xs hover:underline disabled:cursor-wait"
                  :class="u.status === 'banned' ? 'text-emerald-700 dark:text-emerald-300' : 'text-red-500 dark:text-red-400'"
                  :disabled="busyId === u.id"
                  @click="setBanned(u, u.status !== 'banned')"
                >
                  <Ban :size="12" class="mr-0.5 inline" />{{ u.status === 'banned' ? '解封' : '封禁' }}
                </button>
              </td>
            </tr>
            <tr v-if="!items.length && !loading">
              <td colspan="8" class="px-3 py-10 text-center text-sm text-faint">没有匹配的用户</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="totalPages > 1" class="flex items-center justify-between border-t border-line-soft px-3 py-2.5 text-xs text-faint dark:border-line">
        <span>共 {{ total }} 位用户</span>
        <div class="flex items-center gap-3">
          <button :disabled="page <= 1" class="disabled:opacity-40 hover:text-ink-2" @click="page--">« 上一页</button>
          <span class="mono">{{ page }} / {{ totalPages }}</span>
          <button :disabled="page >= totalPages" class="disabled:opacity-40 hover:text-ink-2" @click="page++">下一页 »</button>
        </div>
      </div>
    </section>

    <!-- 触达记录 -->
    <section class="panel p-4">
      <h2 class="flex items-center gap-2 text-sm font-semibold text-ink">
        <RotateCw v-if="deliveriesLoading" :size="14" class="animate-spin" /> 触达记录（单发 / 广播）
      </h2>
      <ul class="mt-3 space-y-1 text-xs">
        <li v-for="d in deliveries" :key="d.id" class="flex flex-wrap items-center gap-2">
          <span class="mono text-faint">{{ fmtTime(d.created_at) }}</span>
          <span class="rounded bg-chip px-1.5 py-0.5 text-[10px] text-muted">{{ kindLabels[d.kind] ?? d.kind }}</span>
          <span class="text-ink-2">{{ d.email }}</span>
          <span class="min-w-0 flex-1 truncate">{{ d.subject || '—' }}</span>
          <span :class="d.status === 'sent' ? 'text-emerald-600 dark:text-emerald-400' : d.status === 'failed' ? 'text-red-500' : 'text-faint'">{{ deliveryStatusLabel[d.status] ?? d.status }}</span>
        </li>
        <li v-if="!deliveries.length && !deliveriesLoading" class="text-faint">暂无管理端邮件记录</li>
      </ul>
    </section>

    <!-- 用户详情模态框 -->
    <Teleport to="body">
      <div v-if="showDetail" class="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto p-4 pt-[10vh]">
        <div class="absolute inset-0 bg-slate-950/45 backdrop-blur-[2px]" @click="closeDetail" />
        <div class="popover relative w-full max-w-xl p-5" role="dialog" aria-label="用户详情与推送容量" aria-modal="true">
          <div class="flex flex-wrap items-start justify-between gap-2">
            <div class="min-w-0">
              <h2 class="truncate text-sm font-semibold text-ink">{{ detail?.email }}</h2>
              <p v-if="detail?.display_name" class="mt-0.5 text-xs text-faint">{{ detail?.display_name }}</p>
            </div>
            <div class="flex shrink-0 items-center gap-2">
              <button
                v-if="detail && detail.status === 'active'"
                class="rounded-md border border-line px-2.5 py-1.5 text-xs text-ink-2 transition-colors hover:bg-chip"
                @click="openMail(detail)"
              >发邮件</button>
              <button class="text-xs text-faint hover:text-ink-2 disabled:opacity-50" :disabled="capacityBusy" @click="closeDetail">关闭</button>
            </div>
          </div>
          <p v-if="detail?.status === 'banned'" class="mt-3 rounded-md bg-red-500/10 px-3 py-2 text-xs text-red-600 dark:text-red-400">
            已封禁{{ detail?.banned_at ? `（${fmtTime(detail.banned_at)}）` : '' }}{{ detail?.banned_reason ? `：${detail.banned_reason}` : '' }}
          </p>
          <UiSkeleton v-if="detailLoading" variant="lines" :rows="4" label="正在加载用户详情…" class="mt-4" />
          <form v-if="detail && !detailLoading" class="mt-4 rounded-lg border border-line p-3.5" aria-label="机器人推送容量" @submit.prevent="saveBotCapacity()">
            <h3 class="text-sm font-medium text-ink">机器人推送容量</h3>
            <p class="mt-1 text-xs text-muted">留空使用默认配额；会话数为该用户所有接入合计。</p>
            <div class="mt-3 grid gap-3 sm:grid-cols-2">
              <label class="text-xs text-ink-2">
                机器人接入上限（Token）
                <input v-model.number="capacityForm.max_bot_clients" type="number" min="1" max="100" step="1" :disabled="capacityBusy" :placeholder="`默认 ${detail.bot_capacity.default_max_bot_clients}`" class="input mt-1 block w-full px-3 py-2 text-sm">
                <span class="mt-1 block text-faint">已用 {{ detail.bot_capacity.bot_clients_used }} / {{ detail.bot_capacity.max_bot_clients }} · 默认 {{ detail.bot_capacity.default_max_bot_clients }}</span>
              </label>
              <label class="text-xs text-ink-2">
                启用会话上限
                <input v-model.number="capacityForm.max_bot_targets" type="number" min="1" max="1000" step="1" :disabled="capacityBusy" :placeholder="`默认 ${detail.bot_capacity.default_max_bot_targets}`" class="input mt-1 block w-full px-3 py-2 text-sm">
                <span class="mt-1 block text-faint">已用 {{ detail.bot_capacity.bot_targets_used }} / {{ detail.bot_capacity.max_bot_targets }} · 默认 {{ detail.bot_capacity.default_max_bot_targets }}</span>
              </label>
            </div>
            <div class="mt-3 flex flex-wrap justify-end gap-2">
              <button type="button" class="btn-ghost px-3 py-2 text-xs" :disabled="capacityBusy || (detail.bot_capacity.overrides.max_bot_clients === null && detail.bot_capacity.overrides.max_bot_targets === null)" @click="saveBotCapacity(true)">恢复默认</button>
              <button type="submit" class="btn-primary px-3 py-2 text-xs" :disabled="capacityBusy">{{ capacityBusy ? '保存中…' : '保存容量' }}</button>
            </div>
          </form>
          <div class="mt-4 grid gap-4 sm:grid-cols-2">
            <div>
              <h3 class="text-xs font-medium text-faint">关键词订阅（{{ detail?.keywords.length ?? 0 }}）</h3>
              <div class="mt-2 flex flex-wrap gap-1.5">
                <span
                  v-for="k in detail?.keywords ?? []"
                  :key="k.id"
                  class="rounded px-2 py-0.5 text-[11px]"
                  :class="k.enabled
                    ? 'bg-blue-500/10 text-blue-700 dark:bg-blue-400/15 dark:text-blue-300'
                    : 'bg-chip text-faint line-through'"
                >{{ k.keyword }}</span>
                <span v-if="!detail?.keywords.length" class="text-xs text-faint">未设置关键词</span>
              </div>
              <p class="mt-3 text-xs text-faint">累计送达邮件 {{ detail?.sent_total ?? 0 }} 封</p>
            </div>
            <div>
              <h3 class="text-xs font-medium text-faint">最近投递记录</h3>
              <ul class="mt-2 space-y-1 text-xs">
                <li v-for="d in detail?.recent_deliveries ?? []" :key="d.id" class="flex items-center gap-2">
                  <span class="mono shrink-0 text-faint">{{ fmtTime(d.created_at) }}</span>
                  <span class="rounded bg-chip px-1.5 py-0.5 text-[10px] text-muted">{{ kindLabels[d.kind] ?? d.kind }}</span>
                  <span class="min-w-0 flex-1 truncate">{{ d.subject || '—' }}</span>
                  <span :class="d.status === 'sent' ? 'text-emerald-600 dark:text-emerald-400' : d.status === 'failed' ? 'text-red-500' : 'text-faint'">{{ deliveryStatusLabel[d.status] ?? d.status }}</span>
                </li>
                <li v-if="!detail?.recent_deliveries.length" class="text-faint">暂无投递记录</li>
              </ul>
            </div>
          </div>
        </div>
      </div>
    </Teleport>

    <!-- 单发邮件模态框 -->
    <Teleport to="body">
      <div v-if="showMail && mailTarget" class="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto p-4 pt-[14vh]">
        <div class="absolute inset-0 bg-slate-950/45 backdrop-blur-[2px]" @click="closeMail" />
        <div class="popover relative w-full max-w-lg p-5">
          <h2 class="text-sm font-semibold text-ink">发送邮件 → {{ mailTarget.email }}</h2>
          <div class="mt-3 grid gap-3">
            <input v-model="mailSubject" placeholder="邮件主题（如：违规提醒 / 专属优惠）" class="input" />
            <textarea v-model="mailBody" rows="5" placeholder="邮件正文（纯文本，将自动套用邮件模板）" class="textarea"></textarea>
            <div class="flex items-center justify-end gap-2">
              <button class="rounded-md border border-line px-4 py-2 text-sm text-ink-2 transition-colors hover:bg-chip" @click="closeMail">取消</button>
              <button class="btn-primary px-4 py-2 text-sm" :disabled="mailBusy" @click="sendMail">
                <Send :size="13" class="mr-1 inline" />{{ mailBusy ? '入队中…' : '发送' }}
              </button>
            </div>
          </div>
        </div>
      </div>
    </Teleport>
    <!-- 管理员重置密码模态框 -->
    <Teleport to="body">
      <div v-if="showReset && resetTarget" class="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto p-4 pt-[16vh]">
        <div class="absolute inset-0 bg-slate-950/45 backdrop-blur-[2px]" @click="closeReset" />
        <form class="popover relative w-full max-w-md p-5" @submit.prevent="submitResetPassword">
          <h2 class="text-sm font-semibold text-ink">重置密码 → {{ resetTarget.email }}</h2>
          <p class="mt-1 text-xs text-muted">保存后将立即踢出该账号所有已登录设备，并自动标记邮箱已验证。</p>
          <input
            v-model="resetPassword"
            type="password"
            minlength="8"
            maxlength="128"
            required
            autocomplete="new-password"
            placeholder="输入新密码（至少 8 位）"
            class="input mt-3 w-full px-3 py-2 text-sm"
          >
          <div class="mt-4 flex items-center justify-end gap-2">
            <button type="button" class="rounded-md border border-line px-4 py-2 text-sm text-ink-2 transition-colors hover:bg-chip" @click="closeReset">取消</button>
            <button type="submit" class="btn-primary px-4 py-2 text-sm" :disabled="resetBusy || resetPassword.length < 8">
              {{ resetBusy ? '重置中…' : '确认重置' }}
            </button>
          </div>
        </form>
      </div>
    </Teleport>
  </div>
</template>
