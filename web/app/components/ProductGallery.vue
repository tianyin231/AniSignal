<script setup lang="ts">
import type PhotoSwipe from 'photoswipe'

const props = defineProps<{ images: string[]; name: string; kind?: string | null; sourceUrl?: string | null }>()
const selected = ref(0)
const previewTrigger = ref<HTMLButtonElement | null>(null)
let activePswp: PhotoSwipe | null = null

watch(() => props.images, () => { selected.value = 0 })
const current = computed(() => props.images[selected.value])

function readRenderedDimensions(): { width: number; height: number } {
  const img = previewTrigger.value?.querySelector('img')
  if (img && img.naturalWidth > 0 && img.naturalHeight > 0) {
    return { width: img.naturalWidth, height: img.naturalHeight }
  }
  return { width: 1200, height: 1500 }
}

async function openLightbox() {
  if (!props.images.length || !import.meta.client) return
  activePswp?.close()

  const [{ default: PhotoSwipeCtor }] = await Promise.all([
    import('photoswipe'),
    import('photoswipe/style.css'),
  ])

  const fallback = readRenderedDimensions()
  const pswp = new PhotoSwipeCtor({
    dataSource: props.images.map((src, index) => ({
      src,
      alt: `${props.name}官方商品图（第 ${index + 1} 张）`,
      width: index === selected.value ? fallback.width : 1200,
      height: index === selected.value ? fallback.height : 1500,
    })),
    index: selected.value,
    bgOpacity: 0.88,
    padding: { top: 28, bottom: 28, left: 20, right: 20 },
    arrowPrevTitle: '上一张',
    arrowNextTitle: '下一张',
    closeTitle: '关闭预览',
    zoomTitle: '缩放图片',
  })

  // 在 PhotoSwipe 给 <img> 赋 src 前加上 no-referrer，兼容防盗链官方图源
  pswp.on('contentLoadImage', ({ content }) => {
    if (content.element instanceof HTMLImageElement) {
      content.element.referrerPolicy = 'no-referrer'
    }
  })

  // 图片真实尺寸加载后自动校正宽高比，避免默认占位比例导致裁切或留白
  pswp.on('loadComplete', ({ content, slide }) => {
    if (content.element instanceof HTMLImageElement && content.element.naturalWidth > 0) {
      const { naturalWidth, naturalHeight } = content.element
      if (content.data.width !== naturalWidth || content.data.height !== naturalHeight) {
        content.data.width = naturalWidth
        content.data.height = naturalHeight
        slide.updateContentSize(true)
      }
    }
  })

  pswp.on('change', () => {
    selected.value = pswp.currIndex
  })

  pswp.on('destroy', () => {
    if (activePswp === pswp) activePswp = null
  })

  activePswp = pswp
  pswp.init()
}

onBeforeUnmount(() => {
  activePswp?.destroy()
  activePswp = null
})
</script>

<template>
  <div class="min-w-0 space-y-3">
    <button
      v-if="current"
      ref="previewTrigger"
      type="button"
      class="block w-full cursor-zoom-in rounded-xl focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-brand"
      :aria-label="`放大${name}商品图`"
      @click="openLightbox"
    >
      <ProductArtwork :src="current" :name="name" :kind="kind" priority backdrop class="aspect-[5/4] rounded-xl md:aspect-square" />
    </button>
    <ProductArtwork v-else :name="name" :kind="kind" class="aspect-[5/4] rounded-xl md:aspect-square" />
    <div v-if="current && (images.length > 1 || sourceUrl)" class="flex items-center gap-3">
      <div v-if="images.length > 1" class="flex min-w-0 gap-2 overflow-x-auto pb-1" aria-label="商品图片">
        <button
          v-for="(src, index) in images"
          :key="src"
          type="button"
          class="size-14 shrink-0 cursor-pointer rounded-lg border-2 p-0.5 transition-colors focus-visible:outline-2 focus-visible:outline-brand"
          :class="selected === index ? 'border-accent' : 'border-transparent hover:border-line'"
          :aria-label="`查看第 ${index + 1} 张商品图`"
          :aria-pressed="selected === index"
          @click="selected = index"
        >
          <ProductArtwork :src="src" :name="name" thumbnail cover class="size-full rounded" />
        </button>
      </div>
      <a v-if="sourceUrl && current" :href="sourceUrl" target="_blank" rel="noopener noreferrer" class="link ml-auto inline-flex min-h-9 shrink-0 items-center text-[13px]">图片出处 ↗</a>
    </div>
  </div>
</template>
