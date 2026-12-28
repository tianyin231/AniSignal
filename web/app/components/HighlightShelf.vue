<script setup lang="ts">
import { BadgeCheck, Flame, ImageIcon } from 'lucide-vue-next'
import type { RawItem } from '~/utils/data'
import { communityClasses, communityMeta } from '~/composables/useGameSection'
import { imageSrcset, imageUrl } from '~/utils/image'
import { hangClass } from '~/utils/text'

/**
 * 首页精选：一次铺开全部精选，不再自动轮播。
 * bento = 一大四小（聚合首页）；row = 等宽一排（分区首页，头图已占据视觉重心）。
 * 手机端统一为横向滑动卡带：露出下一张的边缘，下方圆点随滑动移动。点开后封面直接展开为详情大图。
 */
const props = withDefaults(defineProps<{ items: RawItem[]; showCommunity?: boolean; layout?: 'bento' | 'row' }>(), { layout: 'bento' })
const failed = ref<string[]>([])
const openWithCover = useCoverMorph()

// 手机端圆点：当前停在第几张
const rail = ref<HTMLElement>()
const current = ref(0)
function onSlide() {
  const el = rail.value
  const step = (el?.children[1] as HTMLElement | undefined)?.offsetLeft
  if (!el || !step) return
  const atEnd = el.scrollLeft + el.clientWidth >= el.scrollWidth - 8
  current.value = atEnd ? cards.value.length - 1 : Math.round(el.scrollLeft / (step - (el.children[0] as HTMLElement).offsetLeft))
}
function slideTo(index: number) {
  const el = rail.value
  if (el) el.scrollTo({ left: (el.children[index] as HTMLElement).offsetLeft - (el.children[0] as HTMLElement).offsetLeft, behavior: 'smooth' })
}

const BENTO: Record<number, string[]> = {
  1: ['sm:col-span-4 sm:row-span-2'],
  2: ['sm:col-span-2 sm:row-span-2', 'sm:col-span-2 sm:row-span-2'],
  3: ['sm:col-span-2 sm:row-span-2', 'sm:col-span-2', 'sm:col-span-2'],
  4: ['sm:col-span-2 sm:row-span-2', 'sm:col-span-2', '', ''],
  5: ['sm:col-span-2 sm:row-span-2', '', '', '', ''],
}
const cards = computed(() => {
  const list = props.items.slice(0, props.layout === 'row' ? 4 : 5)
  return list.map((item, index) => {
    const meta = props.showCommunity ? communityMeta(item.community) : undefined
    const lead = props.layout === 'bento' && index === 0
    const views = Number(item.metrics?.view ?? 0)
    return {
      item,
      lead,
      span: props.layout === 'bento' ? BENTO[list.length]?.[index] ?? '' : '',
      game: meta?.label,
      dot: meta ? communityClasses(meta.color).dot : '',
      views: views >= 10_000 ? `${(views / 10_000).toFixed(views >= 100_000 ? 0 : 1)} 万播放` : '',
    }
  })
})
const rowCols = computed(() => ({ 1: 'sm:grid-cols-1', 2: 'sm:grid-cols-2', 3: 'sm:grid-cols-3' })[cards.value.length] ?? 'sm:grid-cols-2 lg:grid-cols-4')
</script>

<template>
  <section v-if="cards.length" aria-label="精选动态">
    <ul
      ref="rail"
      class="sd-stagger rail-scroll relative -mx-4 flex snap-x snap-mandatory scroll-px-4 gap-3 overflow-x-auto px-4 sm:mx-0 sm:grid sm:overflow-visible sm:p-0 lg:gap-4"
      :class="layout === 'bento' ? 'sm:h-[340px] sm:grid-cols-4 sm:grid-rows-2 lg:h-[388px] 2xl:h-[420px] 3xl:h-[468px] 4xl:h-[540px]' : rowCols"
      @scroll.passive="onSlide"
    >
      <li
        v-for="(card, index) in cards"
        :key="card.item.id"
        :style="{ '--i': index }"
        class="h-[200px] shrink-0 snap-start sm:min-h-0 sm:w-auto"
        :class="[card.span, cards.length > 1 ? 'w-[84vw] max-w-[360px] sm:max-w-none' : 'w-full', layout === 'row' ? 'sm:h-[188px] 2xl:h-[208px] 3xl:h-[232px] 4xl:h-[272px]' : 'sm:h-auto']"
      >
        <NuxtLink
          :to="`/contents/${card.item.id}`"
          class="sd-tile group relative isolate flex size-full flex-col justify-end overflow-hidden rounded-[20px] bg-[#0b0f17] text-white shadow-card focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand focus-visible:ring-offset-2 focus-visible:ring-offset-canvas"
          @click.capture="openWithCover($event, card.item.id)"
        >
          <img
            v-if="card.item.cover && !failed.includes(card.item.id)"
            :src="imageUrl(card.item.cover, card.lead ? 1600 : 640)"
            :srcset="imageSrcset(card.item.cover, card.lead ? [640, 960, 1600] : [320, 640])"
            :sizes="card.lead ? '(min-width: 1792px) 820px, (min-width: 1280px) 680px, (min-width: 640px) 50vw, 84vw' : '(min-width: 1280px) 400px, (min-width: 640px) 25vw, 84vw'"
            alt=""
            data-cover
            decoding="async"
            referrerpolicy="no-referrer"
            :loading="index === 0 ? 'eager' : 'lazy'"
            :fetchpriority="index === 0 ? 'high' : 'auto'"
            class="sd-tile-img absolute inset-0 -z-10 size-full object-cover"
            @error="failed.push(card.item.id)"
          >
          <div v-else class="absolute inset-0 -z-10 grid place-items-center bg-gradient-to-br from-slate-700 via-slate-800 to-slate-950 text-white/20">
            <ImageIcon :size="card.lead ? 56 : 32" aria-hidden="true" />
          </div>
          <!-- 只处理文字所在的下半部，让画面保持通透 -->
          <div
            class="sd-tile-veil absolute inset-x-0 bottom-0 -z-10"
            :class="card.lead ? 'h-[46%]' : 'h-[62%]'"
            aria-hidden="true"
          />
          <div class="p-4 [text-shadow:0_1px_2px_rgb(0_0_0/0.45)]" :class="card.lead ? 'lg:p-6' : 'sm:p-3.5 lg:p-4'">
            <p class="flex min-w-0 items-center gap-1.5 text-[13px] font-medium text-white/90">
              <template v-if="card.game">
                <span class="size-[7px] shrink-0 rounded-full" :class="card.dot" aria-hidden="true" />
                <span class="truncate">{{ card.game }}</span>
              </template>
              <span class="inline-flex shrink-0 items-center gap-1" :class="{ 'before:mr-0.5 before:text-white/45 before:content-[\'·\']': card.game }">
                <BadgeCheck v-if="card.item.identity === 'official'" :size="13" aria-hidden="true" />
                <Flame v-else :size="13" aria-hidden="true" />
                {{ card.item.identity === 'official' ? '官方' : '社区热门' }}
              </span>
              <span v-if="card.lead && card.views" class="hidden shrink-0 text-white/70 before:mr-1.5 before:text-white/45 before:content-['·'] sm:inline">{{ card.views }}</span>
            </p>
            <h2
              class="mt-1.5 line-clamp-2 text-pretty font-bold"
              :class="[hangClass(card.item.title), card.lead ? 'text-xl leading-snug lg:text-[28px] lg:leading-[1.25]' : 'text-xl leading-snug sm:text-[15px] 2xl:text-[17px]']"
            >
              {{ card.item.title }}
            </h2>
          </div>
        </NuxtLink>
      </li>
    </ul>
    <div v-if="cards.length > 1" class="-mb-2 flex justify-center sm:hidden" role="group" aria-label="切换精选">
      <button v-for="(card, index) in cards" :key="card.item.id" type="button" class="grid h-9 min-w-7 place-items-center px-1" :aria-label="`第 ${index + 1} 条`" :aria-current="current === index" @click="slideTo(index)">
        <span class="h-1.5 rounded-full transition-all duration-300" :class="current === index ? 'w-5 bg-ink' : 'w-1.5 bg-faint/40'" />
      </button>
    </div>
  </section>
</template>
