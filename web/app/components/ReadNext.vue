<script setup lang="ts">
import type { PublicContentItem, PublicContentList } from '~/composables/usePublicApi'
import { communityMeta } from '~/composables/useGameSection'
import { toRawItem } from '~/utils/public-utils'
import { compactTime } from '~/utils/schedule'
import { imageUrl } from '~/utils/image'
import { hangClass } from '~/utils/text'

// 读完当前内容后的去处：同分区最近的内容，点开时封面同样展开成大图
const props = withDefaults(defineProps<{ community: string, exclude?: number[], limit?: number }>(), { exclude: () => [], limit: 5 })

const { api } = usePublicApi()
const openWithCover = useCoverMorph()
const { mediaMode } = useSiteConfig()
const feedNow = useState('feed-now', () => Date.now())
const { data } = await useLazyAsyncData(
  () => `read-next-${props.community}`,
  async (_app, { signal }) => {
    const list = await api<PublicContentList>('/api/contents', { query: { community: props.community, limit: 12 }, signal })
    // 只留展示要用的字段，避免整份正文摘要进入页面数据
    return list.items.map((item: PublicContentItem) => {
      const { id, title, account, cover, publishedAt, platform } = toRawItem(item)
      return { id, title, account, cover: mediaMode(platform, 'image') === 'show' ? cover : undefined, publishedAt }
    })
  },
)
const rows = computed(() => (data.value ?? []).filter(item => !props.exclude.includes(Number(item.id))).slice(0, props.limit))
const label = computed(() => communityMeta(props.community)?.label)
const failed = ref<string[]>([])
</script>

<template>
  <section v-if="rows.length" class="panel px-4 pb-2 pt-3 md:px-5 md:pt-4" aria-labelledby="read-next-title">
    <header class="flex items-center justify-between gap-3">
      <h2 id="read-next-title" class="text-[17px] font-bold text-ink">接着看</h2>
      <NuxtLink :to="{ path: '/contents', query: { community } }" class="link text-[13px]">{{ label ? `更多${label}` : '更多内容' }}</NuxtLink>
    </header>
    <ul class="mt-2 md:max-lg:grid md:max-lg:grid-cols-2 md:max-lg:gap-x-8">
      <li v-for="item in rows" :key="item.id" class="border-t border-line-soft">
        <NuxtLink :to="`/contents/${item.id}`" class="group flex items-center gap-3 py-3" @click.capture="openWithCover($event, item.id)">
          <span class="min-w-0 flex-1">
            <span class="line-clamp-2 text-[15px] font-semibold leading-snug text-ink transition-colors group-hover:text-brand-ink" :class="hangClass(item.title)">{{ item.title }}</span>
            <span class="mt-1 flex items-center gap-1 text-[13px] text-muted">
              <span class="min-w-0 truncate">{{ item.account }}</span>
              <span class="shrink-0 tabular-nums before:mr-1 before:content-['·']">{{ compactTime(item.publishedAt, feedNow) }}</span>
            </span>
          </span>
          <span v-if="item.cover && !failed.includes(item.id)" class="block w-24 shrink-0 overflow-hidden rounded-lg bg-chip">
            <img data-cover :src="imageUrl(item.cover, 240)" alt="" referrerpolicy="no-referrer" loading="lazy" decoding="async" class="sd-tile-img aspect-[16/10] w-full object-cover" @error="failed.push(item.id)">
          </span>
        </NuxtLink>
      </li>
    </ul>
  </section>
</template>
