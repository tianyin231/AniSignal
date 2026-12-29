<script setup lang="ts">
import type { ProductStep } from '~/utils/product-utils'

// 商品进度：有商品图时竖排在图旁，没有图时横向铺开；手机一律竖排。
// 「原定发货」只是登记日期，处于该时段也不标「进行中」，避免被读成已在发货。
const props = defineProps<{ steps: ProductStep[], vertical?: boolean }>()
const reached = (step?: ProductStep) => step?.state === 'past' || step?.state === 'now'
const items = computed(() => props.steps.map((step, index) => ({
  ...step,
  linked: reached(step) && reached(props.steps[index + 1]),
  active: step.state === 'now' && step.key !== 'ship',
})))
</script>

<template>
  <ol class="sd-steps" :data-vertical="vertical || undefined" :style="{ '--n': steps.length }">
    <li v-for="step in items" :key="step.key" class="sd-step" :data-state="step.state" :data-linked="step.linked || undefined" :aria-current="step.state === 'now' ? 'step' : undefined">
      <span class="sd-step-dot" aria-hidden="true" />
      <div class="min-w-0">
        <p class="flex items-center gap-2 text-[15px] font-semibold text-ink">{{ step.label }}<span v-if="step.active" class="chip bg-brand-soft font-semibold text-brand-ink">进行中</span></p>
        <p class="mt-0.5 text-[14px] tabular-nums text-muted">{{ step.text }}</p>
        <p v-if="step.note" class="mt-1 text-[13px] leading-relaxed text-ink-2">{{ step.note }}</p>
      </div>
    </li>
  </ol>
</template>
