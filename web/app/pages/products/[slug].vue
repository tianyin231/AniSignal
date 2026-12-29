<script setup lang="ts">
import { ArrowUpRight, PackageOpen, TriangleAlert } from 'lucide-vue-next'
import type { ApiProduct, ApiProductSignalList } from '~/composables/usePublicApi'
import { communityClasses, communityMeta as findCommunityMeta } from '~/composables/useGameSection'
import { fmtTime } from '~/utils/admin-types'
import { productSteps } from '~/utils/product-utils'
import { hangClass } from '~/utils/text'

const route = useRoute()
const { api } = usePublicApi()

const productRequest = useAsyncData(
  () => `product-${route.params.slug}`,
  (_app, { signal }) => api<ApiProduct>(`/api/products/${route.params.slug}`, { signal }),
  { watch: [() => route.params.slug] },
)
const signalsRequest = useAsyncData(
  () => `product-signals-${route.params.slug}`,
  (_app, { signal }) => api<ApiProductSignalList>(`/api/products/${route.params.slug}/signals`, { signal }),
  { watch: [() => route.params.slug] },
)
const [
  { data: productData, error },
  { data: signalData, error: signalsError, refresh: refreshSignals },
] = await Promise.all([productRequest, signalsRequest])
if (error.value) throw createError({ statusCode: error.value.statusCode || 503, message: error.value.statusCode === 404 ? '商品不存在' : '商品暂时加载失败，请稍后重试', fatal: true })
if (!productData.value) throw createError({ statusCode: 404, message: '商品不存在', fatal: true })
const lastProduct = shallowRef(productData.value!)
watch(productData, value => { if (value) lastProduct.value = value })
const product = computed(() => productData.value ?? lastProduct.value)
const productCommunity = computed(() => product.value.community || 'wuwa')
const communityMeta = computed(() => findCommunityMeta(productCommunity.value))
// 分享直达时使用商品自身分区，聚合列表传来的 all 视角则保留。
if (route.query.community !== 'all' && route.query.community !== productCommunity.value) {
  await navigateTo({ path: route.path, query: { ...route.query, community: productCommunity.value } }, { replace: true })
}
const listFallback = computed(() => `/products?community=${route.query.community === 'all' ? 'all' : productCommunity.value}`)
const hasImages = computed(() => (product.value.images?.length ?? 0) > 0)
const signals = computed(() => signalData.value?.items ?? [])
const stepNow = useState('product-step-now', () => Date.now())
const steps = computed(() => productSteps(product.value, stepNow.value))
const brief = computed(() => product.value.brief)
// 登记信息已拆进进度条与价格，只有采到官方原文时才单独成段
const officialText = computed(() => (brief.value && !brief.value.official_registered ? brief.value.official_text : ''))
const day = (value: string | null | undefined) => (value ? fmtTime(value).slice(0, 10) : '')

const SIGNAL_FILTERS = [{ key: 'all', label: '全部' }, { key: 'consumer_received', label: '实物开箱' }, { key: 'quality_issue', label: '质量反馈' }]
const signalFilter = ref('all')
const signalFilters = computed(() => SIGNAL_FILTERS.filter(option => option.key === 'all' || signals.value.some(signal => signal.signal_type === option.key)))
const visibleSignals = computed(() => signals.value.filter(signal => signalFilter.value === 'all' || signal.signal_type === signalFilter.value))
watch(() => route.params.slug, () => { signalFilter.value = 'all' })

// 右栏：其他追踪中的商品，同分区优先
type SiblingProduct = Pick<ApiProduct, 'slug' | 'name' | 'community' | 'images' | 'price_note' | 'product_type' | 'monitor_status'>
const { data: cards } = await useLazyAsyncData('product-siblings', async (_app, { signal }) => {
  const list = await api<{ items: SiblingProduct[] }>('/api/product-cards', { query: { community: 'all' }, signal })
  return list.items.map(({ slug, name, community, images, price_note, product_type, monitor_status }) => ({ slug, name, community, image: images?.[0], price_note, product_type, monitor_status }))
})
const siblings = computed(() => (cards.value ?? [])
  .filter(card => card.slug !== product.value.slug && card.monitor_status !== 'archived')
  .sort((a, b) => Number(b.community === productCommunity.value) - Number(a.community === productCommunity.value))
  .slice(0, 5))
useVisibleRefresh(() => Promise.all([
  productRequest.refresh({ dedupe: 'defer' }),
  signalsRequest.refresh({ dedupe: 'defer' }),
]))

// 分享到群聊 / 社媒时的卡片：商品自身的分区、官方说明与开箱进展，有商品图就用商品图。
const seoDescription = computed(() => {
  const p = product.value
  const brief = p.brief
  const parts = [
    `${communityMeta.value?.label ?? ''}周边${p.monitor_status === 'archived' ? '（已归档）' : ''}`,
    brief?.official_text || p.price_note,
    brief?.unboxing_accounts ? `${brief.unboxing_accounts} 个账号晒出实物` : null,
    brief?.quality_accounts ? `${brief.quality_accounts} 个账号反馈质量问题` : null,
  ]
  return parts.filter(Boolean).join(' · ').replace(/\s+/g, ' ').slice(0, 120)
})
useSeoMeta({
  title: () => `${product.value.name} · 商品`,
  description: seoDescription,
  ogDescription: seoDescription,
  ogImage: () => product.value.images?.[0] || undefined,
})
</script>

<template>
  <div class="min-w-0 space-y-3 [overflow-wrap:anywhere] md:space-y-4">
    <BackButton :fallback="listFallback" label="返回商品" />
    <p v-if="error" role="alert" class="panel border-warn/35 px-4 py-3 text-sm text-warn">商品状态暂时更新失败，当前显示上次结果。<button type="button" class="ml-1 underline" @click="productRequest.refresh()">重试</button></p>

    <div class="sd-detail">
      <div class="space-y-4 lg:space-y-6">
        <article class="panel overflow-hidden">
          <div class="sd-detail-body">
            <div class="grid items-start gap-6 lg:gap-9" :class="hasImages ? 'md:grid-cols-[minmax(0,0.8fr)_minmax(0,1fr)]' : ''">
              <ProductGallery v-if="hasImages" :images="product.images || []" :name="product.name" :kind="product.product_type" :source-url="product.images_source_url" />
              <header class="min-w-0">
                <div class="flex flex-wrap items-center gap-2 text-[13px] text-muted">
                  <span v-if="communityMeta" class="chip font-semibold" :class="communityClasses(communityMeta.color).chip">{{ communityMeta.label }}</span>
                  <span v-if="product.product_type">{{ product.product_type }}</span>
                  <span class="inline-flex items-center gap-1.5"><span class="size-1.5 rounded-full" :class="product.monitor_status === 'archived' ? 'bg-faint' : 'bg-ok'" aria-hidden="true" />{{ product.monitor_status === 'archived' ? '已归档' : '追踪中' }}</span>
                </div>
                <div class="mt-3" :class="hasImages ? '' : 'sm:flex sm:items-end sm:justify-between sm:gap-8'">
                  <div class="min-w-0">
                    <h1 class="sd-detail-title" :class="hangClass(product.name)">{{ product.name }}</h1>
                    <p v-if="product.publisher || product.skus.length" class="mt-2 text-[14px] text-muted">{{ [product.publisher, product.skus.join(' / ')].filter(Boolean).join(' · ') }}</p>
                  </div>
                  <p v-if="product.price_note" class="num shrink-0 text-[28px] font-bold leading-tight text-ink" :class="hasImages ? 'mt-4' : 'mt-4 sm:mt-0 sm:text-[34px]'">{{ product.price_note }}</p>
                </div>
                <a v-if="product.source_url" :href="product.source_url" target="_blank" rel="noopener noreferrer" class="sd-press mt-5 inline-flex h-11 items-center gap-1.5 rounded-xl bg-brand-soft px-5 text-sm font-semibold text-brand-ink hover:bg-brand/20">
                  公告来源<ArrowUpRight :size="15" aria-hidden="true" />
                </a>
                <section v-if="steps.length > 1 && hasImages" class="mt-6 border-t border-line-soft pt-5" aria-labelledby="steps-title">
                  <div class="flex items-baseline justify-between gap-3">
                    <h2 id="steps-title" class="sd-detail-h2">进度</h2>
                    <span v-if="brief?.official_registered" class="text-[13px] text-muted">登记信息</span>
                  </div>
                  <ProductSteps class="mt-4" :steps="steps" vertical />
                </section>
              </header>
            </div>

            <section v-if="steps.length > 1 && !hasImages" class="mt-8" aria-labelledby="steps-title">
              <div class="flex items-baseline justify-between gap-3">
                <h2 id="steps-title" class="sd-detail-h2">进度</h2>
                <span v-if="brief?.official_registered" class="text-[13px] text-muted">登记信息</span>
              </div>
              <ProductSteps class="mt-4" :steps="steps" />
            </section>

            <section v-if="brief && (brief.unboxing_accounts || brief.quality_accounts)" class="mt-8 grid grid-cols-2 gap-6 border-t border-line-soft pt-6" aria-label="玩家反馈">
              <div class="min-w-0">
                <p class="flex items-center gap-1.5 text-[13px] text-muted"><PackageOpen :size="15" aria-hidden="true" />实物开箱</p>
                <p v-if="brief.unboxing_accounts" class="mt-1 text-[14px] text-muted"><span class="num mr-1.5 text-[34px] font-bold leading-none text-ink">{{ brief.unboxing_accounts }}</span>个账号</p>
                <p v-else class="mt-2 text-[15px] font-semibold text-ink-2">{{ brief.unboxing_note || '尚无开箱分享' }}</p>
                <p v-if="brief.unboxing_to" class="mt-1 text-[13px] tabular-nums text-muted">最新 {{ day(brief.unboxing_to) }}</p>
                <p v-if="brief.unboxing_accounts && brief.unboxing_note" class="mt-1 text-[13px] leading-relaxed text-muted">{{ brief.unboxing_note }}</p>
              </div>
              <div class="min-w-0">
                <p class="flex items-center gap-1.5 text-[13px] text-muted"><TriangleAlert :size="15" aria-hidden="true" />质量反馈</p>
                <p v-if="brief.quality_accounts" class="mt-1 text-[14px] text-muted"><span class="num mr-1.5 text-[34px] font-bold leading-none text-ink">{{ brief.quality_accounts }}</span>个账号</p>
                <p v-else class="mt-2 text-[15px] font-semibold text-ink-2">暂无质量反馈</p>
                <p v-if="brief.quality_latest" class="mt-1 text-[13px] tabular-nums text-muted">最新 {{ day(brief.quality_latest) }}</p>
              </div>
            </section>

            <section v-if="officialText" class="mt-8 border-t border-line-soft pt-6">
              <h2 class="sd-detail-h2">官方说明</h2>
              <p class="mt-2 max-w-[46rem] text-[15px] leading-relaxed text-ink-2">{{ officialText }}</p>
            </section>
          </div>
        </article>

        <!-- 还没有信号时不留空卡片，上方「实物开箱」已写明现状 -->
        <section v-if="signals.length || signalsError" class="panel" aria-labelledby="signals-title">
          <div class="sd-detail-body !py-5 sm:!py-7">
            <div class="mb-5 flex flex-wrap items-center justify-between gap-3">
              <h2 id="signals-title" class="sd-detail-h2">追踪动态 <span class="num ml-0.5 text-[15px] font-semibold text-muted">{{ signals.length }}</span></h2>
              <SegTabs v-if="signalFilters.length > 2" v-model="signalFilter" :options="signalFilters" label="动态类型" />
            </div>
            <p v-if="signalsError" role="alert" class="text-sm text-warn">信号暂时加载失败。<button type="button" class="ml-1 underline" @click="refreshSignals()">重试</button></p>
            <ProductSignalList v-else :key="signalFilter" class="sd-reveal" :items="visibleSignals" :community="productCommunity" />
          </div>
        </section>
      </div>

      <aside class="space-y-4 lg:sticky lg:top-[88px]">
        <section v-if="siblings.length" class="panel px-4 pb-2 pt-3 md:px-5 md:pt-4" aria-labelledby="siblings-title">
          <header class="flex items-center justify-between gap-3">
            <h2 id="siblings-title" class="text-[17px] font-bold text-ink">其他商品</h2>
            <NuxtLink :to="{ path: '/products', query: { community: 'all' } }" class="link text-[13px]">全部商品</NuxtLink>
          </header>
          <ul class="mt-2 md:max-lg:grid md:max-lg:grid-cols-2 md:max-lg:gap-x-8">
            <li v-for="card in siblings" :key="card.slug" class="border-t border-line-soft">
              <NuxtLink :to="{ path: `/products/${card.slug}`, query: route.query.community === 'all' ? { community: 'all' } : { community: card.community } }" class="group flex items-center gap-3 py-3">
                <ProductArtwork :src="card.image" :name="card.name" :kind="card.product_type" thumbnail cover class="size-14 shrink-0 rounded-lg [&_svg]:size-7" />
                <span class="min-w-0 flex-1">
                  <span class="line-clamp-2 text-[15px] font-semibold leading-snug text-ink transition-colors group-hover:text-brand-ink" :class="hangClass(card.name)">{{ card.name }}</span>
                  <span class="mt-0.5 block truncate text-[13px] text-muted">{{ [findCommunityMeta(card.community)?.label, card.price_note].filter(Boolean).join(' · ') }}</span>
                </span>
              </NuxtLink>
            </li>
          </ul>
        </section>
        <SubscribeCta />
      </aside>
    </div>
  </div>
</template>
