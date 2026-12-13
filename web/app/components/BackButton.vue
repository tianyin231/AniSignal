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
    class="wall-surface inline-flex items-center gap-1.5 rounded-md px-2 py-1 text-xs text-muted transition-colors hover:bg-chip hover:text-ink"
    @click="goBack"
  >
    <ArrowLeft :size="13" />
    {{ label }}
  </button>
</template>
