<script setup lang="ts">
import { imageSrcset, imageUrl } from '~/utils/image'

/**
 * 详情页题图：横图铺满画框；竖图（长海报、手机截图）完整显示，两侧用同图虚化补满，不裁掉主体。
 * 图片失效时整块收起，不留空框。
 */
const props = defineProps<{ src: string, wide?: boolean }>()

const img = useTemplateRef<HTMLImageElement>('img')
const portrait = ref(false)
const failed = ref(false)
function measure() {
  const el = img.value
  if (!el?.complete) return
  if (!el.naturalWidth) failed.value = true
  else portrait.value = el.naturalHeight > el.naturalWidth * 1.05
}
onMounted(measure)
watch(() => props.src, () => { failed.value = portrait.value = false })
</script>

<template>
  <span v-if="!failed" class="relative block w-full overflow-hidden bg-chip" :class="wide ? 'aspect-video sm:aspect-[21/9]' : 'aspect-video'">
    <img v-if="portrait" :src="imageUrl(src, 320)" alt="" aria-hidden="true" referrerpolicy="no-referrer" class="absolute inset-0 size-full scale-110 object-cover opacity-60 blur-2xl">
    <img
      ref="img"
      data-cover
      referrerpolicy="no-referrer"
      fetchpriority="high"
      sizes="(min-width: 1024px) 900px, 100vw"
      :srcset="imageSrcset(src, [640, 1280])"
      :src="imageUrl(src, 1280)"
      decoding="async"
      alt=""
      class="sd-tile-img relative size-full"
      :class="portrait ? 'object-contain' : 'object-cover'"
      @load="measure"
      @error="failed = true"
    >
  </span>
</template>
