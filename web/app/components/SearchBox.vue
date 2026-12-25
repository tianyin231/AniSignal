<script setup lang="ts">
import { ArrowUpRight, Copy, Search, X } from 'lucide-vue-next'
import type { RouteLocationRaw } from 'vue-router'
import type { ColumnArchive } from '~/utils/columns'
import type { ApiEventList, ApiProductList, CodesDto } from '~/composables/usePublicApi'
import { communityDisplayLabel, communityHomeTo, communityMeta } from '~/composables/useGameSection'
import { commandIndex, commandMatches, validCode } from '~/utils/workbench'
import { copyText } from '~/utils/clipboard'
import { safeRedirect } from '~/utils/safe-redirect'

interface Result { label: string, to?: RouteLocationRaw, code?: string }
interface News { id: number | string, path?: string, headline: string }
const shortcuts: Result[] = [
  { label: '活动日历', to: '/calendar' }, { label: '版本专栏', to: '/columns' },
  { label: '官方原文修订', to: '/official?community=all&revised=1' },
  { label: '商品追踪', to: '/products' }, { label: '定制监控', to: '/custom' },
  { label: '订阅与通知', to: '/watch' }, { label: '事件库', to: '/events' },
  { label: 'Steam 追踪', to: '/steam' },
]
const { communities } = useGameSection()
const { api } = usePublicApi()
const toast = useAppToast()
const router = useRouter()
const dialog = ref<HTMLDialogElement>()
const input = ref<HTMLInputElement>()
const mac = ref(false)
const q = ref('')
const term = computed(() => q.value.trim())
const index = ref(-1)
const message = ref('')
const opened = ref(false)
const catalog = shallowRef<ColumnArchive>()
const products = shallowRef<ApiProductList>()
const codes = shallowRef<CodesDto>()
const events = shallowRef<ApiEventList>()
const news = shallowRef<News[]>([])
const game = (key?: string) => communityMeta(key)?.label ?? ''
const searchTo = computed(() => ({ path: '/search', query: { q: term.value, community: 'all' } }))

const groups = computed(() => {
  const matches = (text: string) => commandMatches(term.value, text)
  const links: Result[] = communities.value.filter(c => matches([c.label, c.key, c.en].join(' ')))
    .map(c => ({ label: communityDisplayLabel(c), to: communityHomeTo(c.key) }))
  const direct = shortcuts.filter(s => matches(s.label))
  const result: { name: string, items: Result[] }[] = []
  function add(name: string, items: Result[], limit = 4) {
    if (items.length) result.push({ name, items: items.slice(0, limit) })
  }
  add('游戏与功能直达', term.value ? [...links, ...direct] : direct, 8)
  if (!term.value) return result
  add('版本专栏', (catalog.value?.columns ?? [])
    .filter(c => c.kind === 'version' && matches([game(c.community), 'v' + c.name, c.subtitle, '版本'].join(' ')))
    .map(c => ({ label: [game(c.community), c.name, c.subtitle].join(' '),
      to: { path: '/columns', query: { community: c.community, column: c.key } } })))
  add('可用兑换码', (codes.value?.items ?? [])
    .filter(c => validCode(c, Date.now()) && matches([game(c.community), c.code, '兑换码'].join(' ')))
    .map(c => ({ label: game(c.community) + ' · ' + c.code, code: c.code })), 12)
  add('商品档案', (products.value?.items ?? []).filter(p => matches(game(p.community) + ' ' + p.name))
    .map(p => ({ label: p.name, to: '/products/' + encodeURIComponent(p.slug) })))
  add('近期事件', (events.value?.items ?? []).map(e => ({ label: e.title, to: '/events/' + e.id })))
  const origin = import.meta.client ? window.location.origin : 'http://localhost'
  add('AI 快讯', news.value.map(n => ({ label: n.headline,
    to: safeRedirect(n.path, origin, '/contents/' + encodeURIComponent(n.id) + '?community=ai') })))
  return result
})
const results = computed(() => groups.value.flatMap(g => g.items))
let controller: AbortController | undefined
let catalogLoadedAt = 0
let catalogInFlight = false
const CATALOG_TTL_MS = 60_000
function loadCatalog() {
  if (catalogInFlight) return
  if (catalog.value && codes.value && products.value && Date.now() - catalogLoadedAt < CATALOG_TTL_MS) return
  controller = new AbortController()
  const { signal } = controller
  const query = { community: 'all' }
  catalogInFlight = true
  Promise.allSettled([
    api<ColumnArchive>('/api/columns', { query, signal }).then(data => { catalog.value = data }),
    api<CodesDto>('/api/codes', { query, signal }).then(data => { codes.value = data }),
    api<ApiProductList>('/api/products', { query, signal }).then(data => { products.value = data }),
  ]).then((settled) => {
    catalogInFlight = false
    if (signal.aborted) return
    if (settled.every(r => r.status === 'fulfilled')) catalogLoadedAt = Date.now()
    else message.value = '部分直达结果暂不可用'
  })
}
function open() {
  if (!dialog.value || dialog.value.open) return
  q.value = message.value = ''
  index.value = -1
  opened.value = true
  dialog.value.showModal()
  input.value?.focus()
  loadCatalog()
}
function close() {
  opened.value = false
  dialog.value?.close()
}
watch([term, opened], ([value, visible], _, cleanup) => {
  index.value = -1
  message.value = ''
  events.value = undefined
  news.value = []
  if (!visible || !value) return
  const request = new AbortController()
  const signal = request.signal
  const timer = setTimeout(() => {
    const query = { q: value, limit: 4 }
    const failed = () => { if (!signal.aborted) message.value = '部分联想暂不可用' }
    api<ApiEventList>('/api/events', { query: { ...query, community: 'all' }, signal })
      .then(data => { if (!signal.aborted) events.value = data }).catch(failed)
    api<{ items: News[] }>('/api/ai-news/events', { query: { ...query, include_raw: true }, signal })
      .then(data => { if (!signal.aborted) news.value = data.items }).catch(failed)
  }, 250)
  cleanup(() => { clearTimeout(timer); request.abort() })
})
watch(results, (items, old) => {
  const active = old[index.value]
  if (active) index.value = items.findIndex(i => i.label === active.label && (i.code ? i.code === active.code : i.to && active.to && router.resolve(i.to).href === router.resolve(active.to).href))
})
function move(step: 1 | -1) {
  index.value = commandIndex(index.value, step, results.value.length)
  document.getElementById('command-' + index.value)?.scrollIntoView({ block: 'nearest' })
}
async function choose(item?: Result) {
  if (item?.code) {
    const ok = await copyText(item.code)
    message.value = ok ? '已复制 ' + item.code : '复制失败，请手动复制'
    if (ok) toast.ok(`已复制兑换码 ${item.code}`)
    else toast.err('复制失败，请手动复制')
    return
  }
  if (!item && !term.value) return
  close()
  await router.push(item?.to ?? searchTo.value)
}
function shortcut(e: KeyboardEvent) {
  if (e.isComposing || !(e.ctrlKey || e.metaKey) || e.key.toLowerCase() !== 'k') return
  e.preventDefault()
  if (opened.value) close()
  else open()
}
onMounted(() => {
  mac.value = /Mac|iPhone|iPad/.test(navigator.platform)
  window.addEventListener('keydown', shortcut)
})
onBeforeUnmount(() => { window.removeEventListener('keydown', shortcut); controller?.abort(); close() })
</script>

<template>
  <button type="button" class="flex size-10 items-center justify-center gap-2 rounded-xl text-muted hover:text-ink md:mr-1 md:w-48 md:border md:border-line md:bg-canvas md:px-3 lg:w-60"
    aria-label="搜索与直达" aria-haspopup="dialog" aria-keyshortcuts="Control+k Meta+k" @click="open">
    <Search :size="17" />
    <span class="hidden flex-1 text-left text-[13px] md:block">搜索与直达</span>
    <kbd class="hidden rounded border border-line bg-card px-1.5 text-xs md:inline">{{ mac ? '⌘ K' : 'Ctrl K' }}</kbd>
  </button>
  <dialog ref="dialog" class="popover sd-command-dialog fixed inset-x-0 top-[10dvh] mx-auto my-0 w-[min(36rem,94vw)] max-w-none overflow-hidden text-ink backdrop:bg-ink/30"
    aria-label="搜索与直达" @cancel.prevent="close" @click.self="close">
    <div class="flex items-center gap-3 border-b border-line-soft px-4 py-3">
      <Search :size="18" class="text-muted" />
      <input ref="input" v-model="q" autofocus maxlength="100" role="combobox" aria-label="全站搜索" aria-autocomplete="list"
        :aria-expanded="opened" aria-controls="command-options" :aria-activedescendant="index >= 0 ? 'command-' + index : undefined"
        class="h-10 min-w-0 flex-1 bg-transparent text-base outline-none" placeholder="搜索游戏、版本、兑换码或事件"
        @keydown.down.prevent="move(1)" @keydown.up.prevent="move(-1)" @keydown.enter.prevent="!$event.isComposing && choose(results[index])">
      <button type="button" aria-label="关闭搜索" class="p-2 text-muted hover:text-ink" @click="close"><X :size="17" /></button>
    </div>
    <div id="command-options" role="listbox" aria-label="直达结果" class="max-h-[55dvh] overflow-y-auto overscroll-contain px-2 pb-2">
      <div v-for="group in groups" :key="group.name" role="group" :aria-label="group.name">
        <p class="px-3 pt-3 pb-1.5 text-xs font-semibold text-muted">{{ group.name }}</p>
        <button v-for="(item, n) in group.items" :id="'command-' + results.indexOf(item)" :key="n" type="button" role="option"
          tabindex="-1" :aria-selected="results[index] === item" class="flex w-full items-center gap-3 rounded-lg px-3 py-2.5 text-left text-sm hover:bg-chip"
          :class="{ 'bg-brand-soft text-brand-ink': results[index] === item }" @mousedown.prevent @click="choose(item)">
          <span class="min-w-0 flex-1 truncate">{{ item.label }}</span>
          <span v-if="item.code" class="inline-flex items-center gap-1 text-xs text-brand-ink"><Copy :size="13" />复制</span>
          <ArrowUpRight v-else :size="14" class="text-muted" />
        </button>
      </div>
      <p v-if="term && !results.length" class="px-3 py-6 text-center text-sm text-muted">
        暂无直达结果，按回车在全站事件与正文中搜索「{{ term }}」
      </p>
    </div>
    <footer class="flex items-center justify-between gap-2 border-t border-line-soft px-4 py-3 text-xs text-muted">
      <span role="status">{{ message || '↑ ↓ 选择 · Esc 关闭' }}</span>
      <button v-if="term" type="button" class="shrink-0 font-semibold text-brand-ink" @click="choose()">回车搜索全站 ↵</button>
      <NuxtLink v-else to="/search" class="shrink-0 font-medium text-muted hover:text-brand-ink" @click="close">前往搜索页 →</NuxtLink>
    </footer>
  </dialog>
</template>
