<script setup lang="ts">
import { ArrowLeft } from 'lucide-vue-next'

const props = withDefaults(defineProps<{ label?: string; fallback?: string }>(), {
  label: '返回',
  fallback: '/',
})

const router = useRouter()
function goBack() {
  // 站内有历史则回退；直达链接（分享进入）落到 fallback 页
  if (window.history.state?.back) router.back()
  else router.push(props.fallback)
}
</script>

<template>
  <button
    type="button"
    class="wall-surface group inline-flex items-center sd-press -ml-2 h-10 gap-1.5 rounded-xl px-2 text-[13px] text-muted md:h-8 hover:bg-chip hover:text-ink"
    @click="goBack"
  >
    <ArrowLeft :size="16" class="transition-transform group-hover:-translate-x-0.5" aria-hidden="true" />
    {{ label }}
  </button>
</template>
