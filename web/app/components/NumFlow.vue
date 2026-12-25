<script setup lang="ts">
import NumberFlow, { type Format } from '@number-flow/vue'

/**
 * 遥测数字滚动读数（基于 @number-flow/vue）：
 * - SSR 首帧输出静态格式化文本，避免自定义元素水合告警；
 * - 客户端挂载后启用平滑数字翻滚，并自动遵循 prefers-reduced-motion。
 */
const props = withDefaults(defineProps<{
  value: number | null | undefined
  format?: Format
  locales?: Intl.LocalesArgument
  prefix?: string
  suffix?: string
  fallback?: string
}>(), {
  locales: 'zh-CN',
  prefix: '',
  suffix: '',
  fallback: '—',
})

const valid = computed(() => typeof props.value === 'number' && Number.isFinite(props.value))

const formatted = computed(() => {
  if (!valid.value) return props.fallback
  const num = new Intl.NumberFormat(props.locales, props.format).format(props.value as number)
  return `${props.prefix}${num}${props.suffix}`
})
</script>

<template>
  <span v-if="!valid">{{ fallback }}</span>
  <ClientOnly v-else>
    <NumberFlow
      :value="value as number"
      :format="format"
      :locales="locales"
      :prefix="prefix"
      :suffix="suffix"
      respect-motion-preference
    />
    <template #fallback>{{ formatted }}</template>
  </ClientOnly>
</template>
