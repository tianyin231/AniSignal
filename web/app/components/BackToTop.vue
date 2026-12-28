<script setup lang="ts">
import { ArrowUp } from 'lucide-vue-next'

/** 翻过约两屏后出现；向下阅读时让开，往回滑时再现身，不挡正文。 */
const route = useRoute()
const shown = ref(false)
let last = 0
function onScroll() {
  const y = window.scrollY
  if (Math.abs(y - last) < 6) return
  shown.value = y > window.innerHeight * 1.6 && y < last
  last = y
}
watch(() => route.fullPath, () => {
  shown.value = false
  last = 0
})
onMounted(() => window.addEventListener('scroll', onScroll, { passive: true }))
onBeforeUnmount(() => window.removeEventListener('scroll', onScroll))
function toTop() {
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches
  window.scrollTo({ top: 0, behavior: reduced ? 'instant' : 'smooth' })
}
</script>

<template>
  <Transition name="sd-pop">
    <button
      v-if="shown"
      type="button"
      class="popover sd-press fixed bottom-[calc(80px+env(safe-area-inset-bottom))] right-4 z-30 grid size-11 place-items-center !rounded-full text-ink-2 hover:text-ink lg:bottom-8 lg:right-8"
      aria-label="回到顶部"
      @click="toTop"
    >
      <ArrowUp :size="19" aria-hidden="true" />
    </button>
  </Transition>
</template>
