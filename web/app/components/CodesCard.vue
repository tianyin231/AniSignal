<script setup lang="ts">
import { ArrowUpRight, Check, CheckCircle2, Circle, Copy, Gift } from 'lucide-vue-next'
import type { RedeemCodeDto } from '~/composables/usePublicApi'
import { communityClasses, communityMeta } from '~/composables/useGameSection'
import { codeServerLabel, codeSourceBadge, formatCodeExpiry } from '~/utils/calendar-state'
import { copyText } from '~/utils/clipboard'

// 兑换码：官方 + 社区 UP 主双轨抽取，点击复制，支持「已领」个人打卡（访客本地 + 账号同步）
const props = defineProps<{ codes: RedeemCodeDto[], showCommunity?: boolean }>()
const { isCodeClaimed, toggleCodeClaimed, timezone } = useCalendarState()
const toast = useAppToast()
const copied = ref('')
const hideClaimed = ref(false)
const LIMIT = 3
const expanded = ref(false)
const nowMs = useState('codes-now-ms', () => Date.now())
onMounted(() => { nowMs.value = Date.now() })

async function copy(code: string) {
  if (await copyText(code)) {
    copied.value = code
    toast.ok(`已复制兑换码 ${code}`)
    setTimeout(() => { if (copied.value === code) copied.value = '' }, 1500)
  } else {
    toast.err('复制失败，请手动复制')
  }
}

const rows = computed(() => props.codes
  .map((c) => {
    const meta = props.showCommunity ? communityMeta(c.community) : undefined
    const claimed = isCodeClaimed(c.code, c.community)
    const source = codeSourceBadge(c)
    const server = codeServerLabel(c.server)
    const expiry = formatCodeExpiry(c, timezone.value, nowMs.value)
    return {
      ...c,
      game: meta?.label,
      chip: meta ? communityClasses(meta.color).chip : '',
      claimed,
      source,
      server,
      expiry,
    }
  })
  .sort((a, b) => Number(a.claimed) - Number(b.claimed)))

const claimedCount = computed(() => rows.value.filter(r => r.claimed).length)
const visibleRows = computed(() => hideClaimed.value ? rows.value.filter(r => !r.claimed) : rows.value)

function sourceBadgeClass(tone: 'official' | 'verified' | 'community') {
  if (tone === 'official') return 'bg-brand-soft text-brand-ink'
  if (tone === 'verified') return 'bg-ok/12 text-ok'
  return 'bg-chip text-muted'
}
</script>

<template>
  <section v-if="rows.length" id="codes" class="panel px-4 pb-2 pt-3 md:px-5 md:pt-4" aria-labelledby="codes-title">
    <div class="flex items-center justify-between gap-2">
      <div class="flex items-baseline gap-2">
        <h2 id="codes-title" class="flex items-center gap-2 text-[17px] font-bold text-ink">
          <Gift :size="17" aria-hidden="true" class="text-accent-ink" />兑换码
        </h2>
        <span class="text-xs tabular-nums text-muted">
          {{ claimedCount > 0 ? `已领 ${claimedCount} / ${rows.length}` : `${rows.length} 个可用` }}
        </span>
      </div>
      <button
        v-if="claimedCount > 0"
        type="button"
        class="rounded-lg px-2 py-1 text-xs font-medium text-muted transition-colors hover:bg-chip hover:text-ink"
        :aria-pressed="hideClaimed"
        @click="hideClaimed = !hideClaimed"
      >
        {{ hideClaimed ? `显示已领 (${claimedCount})` : '隐藏已领' }}
      </button>
    </div>
    <p v-if="!visibleRows.length" class="border-t border-line-soft py-4 text-center text-[13px] text-muted">
      当前展示的兑换码已全部标记领取。
    </p>
    <ul v-else v-auto-animate class="mt-2">
      <li
        v-for="(c, idx) in visibleRows"
        v-show="expanded || idx < LIMIT"
        :key="`${c.community}-${c.code}`"
        class="flex items-center gap-3 border-t border-line-soft py-2.5 transition-opacity"
        :class="{ 'opacity-55': c.claimed }"
      >
        <div class="min-w-0 flex-1">
          <button
            type="button"
            class="mono group inline-flex max-w-full items-center gap-1.5 rounded text-[15px] font-semibold transition-colors"
            :title="c.code"
            :class="c.claimed ? 'text-muted line-through' : 'text-ink hover:text-brand-ink'"
            :aria-label="copied === c.code ? '已复制' : `复制兑换码 ${c.code}`"
            @click="copy(c.code)"
          >
            <span class="truncate">{{ c.code }}</span>
            <Transition name="sd-pop" mode="out-in">
              <Check v-if="copied === c.code" :size="16" class="shrink-0 text-ok" aria-hidden="true" />
              <Copy v-else :size="14" class="shrink-0 text-faint group-hover:text-brand-ink" aria-hidden="true" />
            </Transition>
          </button>
          <p class="mt-0.5 flex min-w-0 items-center gap-1.5 text-[13px] text-muted">
            <span v-if="c.game" class="shrink-0 font-medium text-ink-2">{{ c.game }}</span>
            <span v-if="c.source.tone !== 'official'" class="shrink-0 rounded px-1 text-xs font-semibold" :class="sourceBadgeClass(c.source.tone)">{{ c.source.label }}</span>
            <span v-if="c.server" class="shrink-0">{{ c.server }}</span>
            <span v-if="c.reward" class="truncate">{{ c.reward }}</span>
            <span class="shrink-0 tabular-nums" :class="{ 'font-semibold text-hot': c.expiry.urgent && !c.claimed }">{{ c.expiry.text }}</span>
          </p>
        </div>
        <a
          v-if="c.url"
          :href="c.url"
          target="_blank"
          rel="noopener noreferrer"
          class="grid size-10 shrink-0 place-items-center rounded-full text-muted transition-colors hover:bg-chip hover:text-ink"
          :aria-label="`查看兑换码 ${c.code} 的来源`"
          title="来源"
        >
          <ArrowUpRight :size="16" aria-hidden="true" />
        </a>
        <button
          type="button"
          class="-ml-2 grid size-10 shrink-0 place-items-center rounded-full transition-colors"
          :class="c.claimed ? 'text-ok hover:bg-ok/10' : 'text-faint hover:bg-chip hover:text-ink'"
          :aria-pressed="c.claimed"
          :aria-label="c.claimed ? `取消兑换码 ${c.code} 的已领标记` : `标记兑换码 ${c.code} 为已领`"
          :title="c.claimed ? '已领' : '标记已领'"
          @click="toggleCodeClaimed(c.code, c.community)"
        >
          <Transition name="sd-pop" mode="out-in">
            <CheckCircle2 v-if="c.claimed" :size="22" aria-hidden="true" />
            <Circle v-else :size="22" aria-hidden="true" />
          </Transition>
        </button>
      </li>
    </ul>
    <button
      v-if="visibleRows.length > LIMIT"
      type="button"
      class="w-full border-t border-line-soft py-2.5 text-center text-[13px] font-medium text-muted hover:text-ink"
      @click="expanded = !expanded"
    >
      {{ expanded ? '收起' : `展开全部 ${visibleRows.length} 个` }}
    </button>
  </section>
</template>
