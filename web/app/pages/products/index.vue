<script setup lang="ts">
import type { ApiProduct } from '~/composables/usePublicApi'
import { communityClasses, communityMeta } from '~/composables/useGameSection'
import { sortProductsBySignal } from '~/utils/product-utils'
import { fmtTime } from '~/utils/admin-types'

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
const filters = [{ key: 'all', label: '全部' }, { key: 'watching', label: '追踪中' }, { key: 'archived', label: '已归档' }]
const visibleProducts = computed(() => products.value.filter(product => filter.value === 'all' || (product.monitor_status || 'watching') === filter.value))
// 整页都没有商品图时压低占位，不让空白图框占据主要画面
const anyArtwork = computed(() => visibleProducts.value.some(p => p.images?.length))
useVisibleRefresh(() => refresh({ dedupe: 'defer' }), () => status.value !== 'pending')
</script>

<template>
  <div class="min-w-0">
    <SectionNav />
    <PageHead title="商品追踪" :count="products.length">
      <SegTabs v-model="filter" :options="filters" label="商品状态" block />
    </PageHead>

    <UiSkeleton v-if="status === 'pending' && !data" variant="cards" :rows="8" label="正在加载商品追踪…" />
    <section v-else-if="error && !data" role="alert" class="panel px-4 py-10 text-center text-sm text-amber-700 dark:text-amber-300">商品暂时加载失败。<button type="button" class="ml-1 underline" @click="refresh()">重新加载</button></section>
    <div
      v-else-if="visibleProducts.length"
      :key="`${scope}-${filter}`"
      class="sd-stagger grid grid-cols-2 gap-3 transition-opacity duration-200 sm:auto-rows-fr sm:gap-5 lg:grid-cols-3"
      :class="[{ 'opacity-65': status === 'pending' }, visibleProducts.length > 3 ? 'xl:grid-cols-4 3xl:grid-cols-5' : '']"
    >
      <NuxtLink
        v-for="(p, index) in visibleProducts"
        :key="p.slug"
        :style="{ '--i': index }"
        :to="{ path: `/products/${p.slug}`, query: { community: scope } }"
        class="panel sd-tile group flex min-w-0 flex-col overflow-hidden focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-brand [overflow-wrap:anywhere]"
      >
        <ProductArtwork :src="p.images?.[0]" :name="p.name" :kind="p.product_type" cover class="shrink-0 border-b border-line-soft" :class="anyArtwork ? 'aspect-[4/3] sm:aspect-[16/10]' : 'aspect-[2/1] sm:aspect-[5/2]'" />
        <div class="flex flex-1 flex-col p-3 sm:p-4">
        <div class="flex flex-wrap items-start justify-between gap-2 sm:gap-3">
          <div class="min-w-0 flex-1">
            <div class="mb-1.5 flex flex-wrap items-center gap-1.5 text-xs text-muted sm:mb-2 sm:gap-2">
              <span v-if="p.product_type" class="hidden sm:inline">{{ p.product_type }}</span>
              <span
                v-if="isAll && communityChip(p.community)"
                class="shrink-0 rounded-lg px-1.5 py-0.5 text-xs font-semibold"
                :class="communityChip(p.community)!.chip"
              >{{ communityChip(p.community)!.label }}</span>
              <span class="ml-auto inline-flex items-center gap-1"><span class="size-1.5 rounded-full" :class="p.monitor_status === 'archived' ? 'bg-faint' : 'bg-ok'" />{{ p.monitor_status === 'archived' ? '已归档' : '追踪中' }}</span>
            </div>
            <h2 class="line-clamp-2 text-[15px] font-bold leading-snug text-ink group-hover:text-brand-ink sm:min-h-12 sm:text-[17px] sm:leading-6">
              {{ p.name }}
            </h2>
            <p v-if="p.price_note" class="num mt-1.5 line-clamp-2 text-[13px] font-semibold leading-5 text-ink-2 sm:mt-2 sm:text-base sm:leading-6" :title="p.price_note">{{ p.price_note }}</p>
            <p class="mt-1 hidden truncate text-[13px] text-muted sm:block sm:min-h-4">
              {{ [p.publisher, p.skus.join(' / ')].filter(Boolean).join(' · ') }}
            </p>
          </div>
        </div>
        <p class="mb-2 mt-1.5 min-h-4 truncate text-[13px] text-muted sm:mb-3 sm:mt-2">{{ briefLine(p) }}</p>
        <div class="mt-auto flex items-center justify-between gap-1.5 border-t border-line-soft pt-2 text-[13px] sm:gap-2 sm:pt-2.5"><span class="mono truncate text-faint">{{ p.fulfillment.updated_at ? fmtTime(p.fulfillment.updated_at).slice(5) : '' }}</span><span class="shrink-0 font-medium text-brand-ink">进展 →</span></div>
        </div>
      </NuxtLink>
    </div>
    <section v-else class="panel px-4 py-10 text-center text-sm text-muted">
      {{ products.length ? '该状态下暂无商品。' : '暂无商品动态。' }}
    </section>

  </div>
</template>
