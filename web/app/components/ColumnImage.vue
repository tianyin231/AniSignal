<script setup lang="ts">
import { imageSrcset, imageUrl } from '~/utils/image'

const props = defineProps<{ src: string | null, platform: string, hero?: boolean }>()
const emit = defineEmits<{ failed: [] }>()
const { mediaMode } = useSiteConfig()
const failed = ref(false)
watch(() => props.src, () => { failed.value = false })
</script>

<template>
  <img
    v-if="src && !failed && mediaMode(platform, 'image') === 'show'"
    :src="imageUrl(src, hero ? 1280 : 320)" :srcset="imageSrcset(src, hero ? [640, 960, 1280] : [160, 320])"
    :sizes="hero ? '(min-width: 640px) 48vw, 100vw' : '144px'" :loading="hero ? 'eager' : 'lazy'"
    alt="" referrerpolicy="no-referrer" class="aspect-video shrink-0 rounded-xl bg-chip object-contain"
    @error="failed = true; emit('failed')"
  >
</template>
