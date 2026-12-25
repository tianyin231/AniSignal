<script setup lang="ts">
import { LayoutGroup, motion } from 'motion-v'
import type { ApiProduct } from '~/composables/usePublicApi'
import { communityClasses, communityMeta } from '~/composables/useGameSection'
import { sortProductsBySignal } from '~/utils/product-utils'
import { fmtTime } from '~/utils/admin-types'
import { SPRING_PILL } from '~/utils/motion'

type ProductCard = Pick<ApiProduct, 'id' | 'slug' | 'name' | 'product_type' | 'images' | 'publisher' | 'community' | 'skus' | 'price_note' | 'monitor_status'> & {
  brief: Pick<NonNullable<ApiProduct['brief']>, 'unboxing_accounts' | 'unboxing_note' | 'quality_accounts'>
  fulfillment: { official_label: string, updated_at: string | null }
}

function communityChip(community?: string) {
  const meta = communityMeta(community)
  return meta ? { label: meta.label, chip: communityClasses(meta.color).chip } : null
}

/** 列表卡只留一行履约摘要；三块明细进详情页看。 */
function briefLine(product: ProductCard) {
  const brief = product.brief
  if (!brief) return ''
  const parts: string[] = []
  if (brief.unboxing_accounts) parts.push(`${brief.unboxing_accounts} 个账号开箱`)
  else if (brief.unboxing_note) parts.push(brief.unboxing_note)
  if (brief.quality_accounts) parts.push(`${brief.quality_accounts} 条质量反馈`)
  if (!parts.length && product.monitor_status !== 'archived') parts.push(product.fulfillment.official_label || '持续追踪官方动态')
  return parts.join(' · ')
}

useSeoMeta({ title: '商品总览', description: '追踪游戏周边从官方公告、预售、尾款、发货到玩家开箱与质量反馈的全过程。' })

const { api } = usePublicApi()
// community=all（首页聚合进入）时跨分区展示并逐卡标注分区
const { scope, isAll } = useCommunityScope({ gameOnly: true })
const { data: rawData, status, error, refresh } = await useLazyAsyncData(
  () => `products-${scope.value}`,
  (_app, { signal }) => api<{ items: ProductCard[] }>('/api/product-cards', { query: { community: scope.value }, signal }),
  { watch: [scope] },
)
const data = useKeepPrevious(rawData)
const products = computed(() => sortProductsBySignal(data.value?.items ?? []))
const filter = ref('all')
const filters = [{ value: 'all', label: '全部' }, { value: 'watching', label: '追踪中' }, { value: 'archived', label: '已归档' }]
const visibleProducts = computed(() => products.value.filter(product => filter.value === 'all' || (product.monitor_status || 'watching') === filter.value))
useVisibleRefresh(() => refresh({ dedupe: 'defer' }), () => status.value !== 'pending')
</script>

<template>
  <div class="min-w-0">
    <SectionNav />
    <div class="mb-6 mt-2 flex flex-wrap items-end justify-between gap-4">
      <h1 class="wall-surface text-2xl sm:text-3xl font-bold tracking-tight text-ink">商品追踪<span v-if="products.length" class="num ml-2 text-lg font-medium text-muted"><span class="sr-only">，共 </span>{{ products.length }}<span class="sr-only"> 件</span></span></h1>
      <LayoutGroup id="products-status-filter">
        <div class="flex gap-1 rounded-xl border border-line bg-card p-1" aria-label="商品状态筛选">
          <button
            v-for="item in filters"
            :key="item.value"
            type="button"
            class="relative isolate min-h-11 cursor-pointer rounded-lg px-3 text-sm transition-colors focus-visible:outline-2 focus-visible:outline-brand"
            :aria-pressed="filter === item.value"
            :class="filter === item.value ? 'font-semibold text-brand-ink' : 'text-muted hover:bg-chip hover:text-ink'"
            @click="filter = item.value"
          >
            <motion.span
              v-if="filter === item.value"
              layout-id="products-status-pill"
              :transition="SPRING_PILL"
              class="pointer-events-none absolute inset-0 rounded-lg bg-brand-soft"
              aria-hidden="true"
            />
            <span class="relative z-10">{{ item.label }}</span>
          </button>
        </div>
      </LayoutGroup>
    </div>

    <UiSkeleton v-if="status === 'pending' && !data" variant="cards" :rows="8" label="正在加载商品追踪…" />
    <section v-else-if="error && !data" role="alert" class="panel px-4 py-10 text-center text-sm text-amber-700 dark:text-amber-300">商品暂时加载失败。<button type="button" class="ml-1 underline" @click="refresh()">重新加载</button></section>
    <div
      v-else-if="visibleProducts.length"
      :key="`${scope}-${filter}`"
      class="sd-reveal grid grid-cols-2 gap-2.5 transition-opacity duration-200 sm:auto-rows-fr sm:gap-5 lg:grid-cols-3 xl:grid-cols-4"
      :class="{ 'opacity-65': status === 'pending' }"
    >
      <NuxtLink
        v-for="p in visibleProducts"
        :key="p.slug"
        :to="{ path: `/products/${p.slug}`, query: { community: scope } }"
        class="panel group flex min-w-0 flex-col overflow-hidden transition-shadow hover:shadow-lg focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-brand [overflow-wrap:anywhere]"
      >
        <ProductArtwork :src="p.images?.[0]" :name="p.name" :kind="p.product_type" cover class="aspect-[4/3] shrink-0 border-b border-line-soft sm:aspect-[16/10]" />
        <div class="flex flex-1 flex-col p-2.5 sm:p-4">
        <div class="flex flex-wrap items-start justify-between gap-2 sm:gap-3">
          <div class="min-w-0 flex-1">
            <div class="mb-1.5 flex flex-wrap items-center gap-1.5 text-[10px] text-muted sm:mb-2 sm:gap-2 sm:text-[11px]">
              <span v-if="p.product_type" class="hidden sm:inline">{{ p.product_type }}</span>
              <span
                v-if="isAll && communityChip(p.community)"
                class="shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium"
                :class="communityChip(p.community)!.chip"
              >{{ communityChip(p.community)!.label }}</span>
              <span class="ml-auto inline-flex items-center gap-1"><span class="size-1.5 rounded-full" :class="p.monitor_status === 'archived' ? 'bg-faint' : 'bg-ok'" />{{ p.monitor_status === 'archived' ? '已归档' : '追踪中' }}</span>
            </div>
            <h2 class="line-clamp-2 text-sm font-bold leading-5 text-ink group-hover:text-brand-ink sm:min-h-12 sm:text-lg sm:leading-6">
              {{ p.name }}
            </h2>
            <p v-if="p.price_note" class="num mt-1.5 line-clamp-2 text-[13px] font-semibold leading-5 text-ink-2 sm:mt-2 sm:min-h-12 sm:text-base sm:leading-6" :title="p.price_note">{{ p.price_note }}</p>
            <p v-else class="mt-2 hidden min-h-12 sm:block" aria-hidden="true" />
            <p class="mt-1 hidden truncate text-xs text-muted sm:block sm:min-h-4">
              {{ [p.publisher, p.skus.join(' / ')].filter(Boolean).join(' · ') }}
            </p>
          </div>
        </div>
        <p class="mb-2 mt-1.5 min-h-4 truncate text-[11px] text-muted sm:mb-3 sm:mt-2 sm:text-xs">{{ briefLine(p) }}</p>
        <div class="mt-auto flex items-center justify-between gap-1.5 border-t border-line-soft pt-2 text-[11px] sm:gap-2 sm:pt-2.5 sm:text-xs"><span class="mono truncate text-faint">{{ p.fulfillment.updated_at ? fmtTime(p.fulfillment.updated_at).slice(5) : '' }}</span><span class="shrink-0 font-medium text-brand-ink">进展 →</span></div>
        </div>
      </NuxtLink>
    </div>
    <section v-else class="panel px-4 py-10 text-center text-sm text-muted">
      {{ products.length ? '该状态下暂无商品。' : '暂无商品动态。' }}
    </section>

  </div>
</template>
