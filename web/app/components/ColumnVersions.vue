<script setup lang="ts">
import { ChevronLeft, ChevronRight, Library, PanelsTopLeft, Search, X } from 'lucide-vue-next'
import { channelThemeClass } from '~/composables/useGameSection'
import { fmtTime } from '~/utils/admin-types'
import { EDITION_STATUS } from '~/utils/lexicon'
import { defaultEdition, editionDates, releaseGroups, type ColumnEntry } from '~/utils/columns'

const props = defineProps<{ columns: ColumnEntry[], current: ColumnEntry, scope: string }>()
const { allCommunities } = useGameSection()
const labels = computed(() => new Map(allCommunities.value.map(c => [c.key, c.label])))
const editions = computed(() => releaseGroups(props.columns, labels.value))
const sameGame = computed(() => (editions.value.get(props.current.community) || []).filter(c => !c.sparse || c.key === props.current.key))
const source = computed(() => props.columns.find(c => c.kind === 'source'))
const to = (c: ColumnEntry) => ({ path: '/columns', query: { community: props.scope, column: c.key } })
const dialog = ref<HTMLDialogElement>()
const search = ref('')
function resetDirectory() {
  search.value = ''
  dialog.value?.querySelectorAll('details').forEach(group => { group.open = false })
}
const results = computed(() => search.value ? releaseGroups(props.columns, labels.value, search.value) : editions.value)
const strip = ref<HTMLElement>()
const canScroll = ref(false)
const atStart = ref(true)
const atEnd = ref(false)
let observer: ResizeObserver | undefined

function measure() {
  const el = strip.value
  if (!el) return
  canScroll.value = el.scrollWidth > el.clientWidth + 1
  atStart.value = el.scrollLeft < 1
  atEnd.value = el.scrollLeft + el.clientWidth >= el.scrollWidth - 1
}

function revealCurrent() {
  const el = strip.value
  const active = el?.querySelector<HTMLElement>('[aria-current="page"]')
  if (!el || !active) return
  el.scrollLeft = active.offsetLeft + active.offsetWidth <= el.clientWidth ? 0 : active.offsetLeft - (el.clientWidth - active.offsetWidth) / 2
  measure()
}

function scroll(direction: number) {
  const el = strip.value
  if (el) el.scrollBy({ left: direction * el.clientWidth })
}

onMounted(() => {
  observer = new ResizeObserver(revealCurrent)
  if (strip.value) observer.observe(strip.value)
  revealCurrent()
})
onBeforeUnmount(() => observer?.disconnect())
watch(() => props.current.key, revealCurrent, { flush: 'post' })
</script>

<template>
  <div class="min-w-0 flex-1">
    <nav v-if="scope === 'all' && editions.size > 1" aria-label="切换游戏" class="scroll-hint rail-scroll flex gap-1 overflow-x-auto border-b border-line-soft py-1.5">
      <NuxtLink v-for="[game, entries] in editions" :key="game" :to="to(defaultEdition(entries))"
        class="sd-press inline-flex h-10 shrink-0 items-center whitespace-nowrap rounded-full px-3.5 text-[14px] font-semibold transition-colors md:h-8"
        :class="game === current.community ? 'bg-accent-soft text-accent-ink' : 'text-muted hover:bg-chip'">
        {{ labels.get(game) || game }}
      </NuxtLink>
    </nav>
    <div class="flex items-center gap-1 sm:gap-3">
      <button
        type="button" class="inline-flex h-10 shrink-0 items-center gap-2 rounded-lg px-2 text-[13px] font-semibold text-ink-2 hover:bg-chip sm:px-3 sm:text-sm"
        aria-label="版本目录" aria-haspopup="dialog" aria-controls="edition-dialog" @click="dialog?.showModal()"
      >
        <PanelsTopLeft :size="16" aria-hidden="true" /><span><span class="hidden sm:inline">版本</span>目录</span>
      </button>
      <span class="h-5 w-px shrink-0 bg-line" aria-hidden="true" />
      <div class="flex min-w-0 flex-1 items-center sm:gap-1">
        <button v-if="canScroll" type="button" aria-label="向左翻阅版本" :disabled="atStart" class="hidden h-10 w-6 shrink-0 sm:grid place-items-center rounded-lg text-muted hover:bg-chip sm:w-8" @click="scroll(-1)">
          <ChevronLeft :size="17" aria-hidden="true" />
        </button>
        <nav ref="strip" aria-label="同游戏版本" class="relative flex min-w-0 flex-1 snap-x snap-mandatory gap-1.5 overflow-x-auto overscroll-x-contain [scrollbar-width:none] [&::-webkit-scrollbar]:hidden" @scroll.passive="measure">
          <NuxtLink
            v-for="c in sameGame" :key="c.key" :to="to(c)"
            class="num relative flex h-11 min-w-max shrink-0 snap-start items-center justify-center px-2 text-base outline-offset-[-3px] sm:h-12 sm:px-3 sm:text-lg"
            :class="c.key === current.key ? 'font-bold text-accent-ink after:absolute after:inset-x-[20%] after:bottom-0 after:h-[3px] after:rounded-t-full after:bg-accent' : 'text-muted hover:bg-chip/60 hover:text-ink'"
            :aria-current="c.key === current.key ? 'page' : undefined"
            :aria-label="c.name + ' 版本 ' + (c.subtitle || '')" :title="c.subtitle || fmtTime(c.last_at).slice(0, 10)"
          >
            {{ c.name }}
            <span v-if="c.status && c.status !== 'archived'" class="ml-1.5 whitespace-nowrap text-xs">{{ EDITION_STATUS[c.status] }}</span>
            <span v-else-if="c.subtitle" class="ml-1.5 max-w-24 truncate text-xs">{{ c.subtitle }}</span>
          </NuxtLink>
        </nav>
        <button v-if="canScroll" type="button" aria-label="向右翻阅版本" :disabled="atEnd" class="hidden size-7 shrink-0 sm:grid place-items-center rounded-lg text-muted hover:bg-chip sm:size-8" @click="scroll(1)">
          <ChevronRight :size="17" aria-hidden="true" />
        </button>
      </div>
      <NuxtLink v-if="source" :to="to(source)" class="hidden h-9 shrink-0 items-center gap-2 rounded-lg px-3 text-[13px] text-muted hover:bg-chip hover:text-brand-ink sm:inline-flex">
        <Library :size="16" aria-hidden="true" />来源专栏
      </NuxtLink>
      <dialog
        id="edition-dialog" ref="dialog" aria-labelledby="edition-heading"
        class="popover m-auto w-[min(42rem,92vw)] max-w-none overflow-hidden text-ink backdrop:bg-ink/25 backdrop:backdrop-blur-sm"
        @click.self="dialog?.close()" @close="resetDirectory"
      >
        <div class="flex max-h-[76dvh] flex-col">
          <div class="flex items-center justify-between gap-2 px-5 pt-4">
            <h2 id="edition-heading" class="text-lg font-bold">版本目录</h2>
            <NuxtLink v-if="source" :to="to(source)" class="link ml-auto text-[13px]" @click="dialog?.close()">来源专栏</NuxtLink>
            <button type="button" aria-label="关闭目录" class="grid size-9 place-items-center rounded-lg text-muted hover:bg-chip" @click="dialog?.close()">
              <X :size="18" aria-hidden="true" />
            </button>
          </div>
          <div class="relative mx-5 mt-3 mb-1">
            <Search :size="16" class="absolute top-1/2 left-3 -translate-y-1/2 text-muted" aria-hidden="true" />
            <input v-model="search" autofocus type="search" class="input h-10 w-full pl-9" placeholder="搜索游戏、版本号或版本名" aria-label="搜索版本">
          </div>
          <div class="min-h-0 overflow-y-auto overscroll-contain px-5 pb-5">
            <section v-for="[game, entries] in results" :key="game" class="mt-5" :class="channelThemeClass(game)">
              <h3 class="mb-2 flex items-center gap-2 text-sm font-bold">
                <span class="size-2 rounded-full bg-accent" aria-hidden="true" />{{ labels.get(game) || game }}
              </h3>
              <component
                :is="sparse ? 'details' : 'div'" v-for="sparse in [false, true]" :key="String(sparse)"
                :open="sparse && !!search.trim() || undefined" :class="{ hidden: !entries.some(c => !!c.sparse === sparse) }"
              >
                <summary v-if="sparse" class="my-2 cursor-pointer py-1 text-xs font-semibold text-muted hover:text-ink">
                  早期归档 · 零散记录（{{ entries.filter(c => c.sparse).length }} 个）
                </summary>
                <div class="grid gap-1.5 sm:grid-cols-2">
                  <NuxtLink
                    v-for="c in entries.filter(c => !!c.sparse === sparse)" :key="c.key" :to="to(c)" class="min-w-0 rounded-[10px] px-3 py-2 text-left"
                    :aria-current="current.key === c.key ? 'page' : undefined"
                    :class="current.key === c.key ? 'bg-accent-soft text-accent-ink' : 'bg-chip/50 text-ink hover:bg-chip'"
                    @click="dialog?.close()"
                  >
                    <span class="flex flex-wrap items-baseline justify-between gap-1">
                      <strong class="num text-base">{{ c.name }}</strong><span class="text-xs text-muted">{{ c.sparse ? "零散记录" : "主要版本" }} · {{ c.count }} 条</span>
                    </span>
                    <span v-if="c.subtitle" class="mt-1 block truncate text-xs" :title="c.subtitle">{{ c.subtitle }}</span>
                    <span class="mt-1 block text-xs tabular-nums text-muted">{{ editionDates(c) }}</span>
                  </NuxtLink>
                </div>
              </component>
            </section>
            <p v-if="!results.size" class="py-8 text-center text-sm text-muted" role="status">没有匹配的版本</p>
          </div>
        </div>
      </dialog>
    </div>
  </div>
</template>
