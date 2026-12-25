<script setup lang="ts">
import { PinInputInput, PinInputRoot } from 'reka-ui'

// 6 位邮箱验证码（基于 Reka UI PinInput）：分格独立输入、支持整串粘贴清洗（如 "123 456"）与填满自动触发提交。
const props = withDefaults(defineProps<{ label?: string, autofocus?: boolean }>(), {
  label: '6 位验证码',
  autofocus: false,
})
const model = defineModel<string>({ default: '' })
const emit = defineEmits<{ complete: [] }>()

const rootEl = ref<HTMLElement | null>(null)
const slots = ref<string[]>(toSlots(model.value))

function toSlots(raw: string): string[] {
  return raw.replace(/\D/g, '').slice(0, 6).split('')
}

watch(model, (val) => {
  const normalized = val.replace(/\D/g, '').slice(0, 6)
  if (normalized !== slots.value.join('')) {
    slots.value = toSlots(normalized)
  }
})

function onUpdate(next: string[]) {
  const digits = next.join('').replace(/\D/g, '').slice(0, 6)
  const cleanSlots = digits.split('')
  slots.value = cleanSlots
  const prev = model.value
  model.value = digits
  if (digits.length === 6 && prev !== digits) {
    emit('complete')
  }
}

onMounted(() => {
  if (props.autofocus) {
    nextTick(() => {
      rootEl.value?.querySelector<HTMLInputElement>('input')?.focus()
    })
  }
})
</script>

<template>
  <div ref="rootEl">
    <PinInputRoot
      :model-value="slots"
      type="text"
      otp
      placeholder="·"
      :aria-label="label"
      class="flex items-center justify-between gap-1.5 sm:gap-2"
      @update:model-value="onUpdate"
    >
      <template v-for="idx in 6" :key="idx">
        <PinInputInput
          :index="idx - 1"
          inputmode="numeric"
          :aria-label="`${label} 第 ${idx} 位`"
          class="input num h-13 min-w-0 flex-1 px-0 text-center text-2xl font-bold transition-all placeholder:text-line focus:border-brand focus:ring-2 focus:ring-brand/20 sm:h-14"
        />
        <span v-if="idx === 3" class="h-0.5 w-2 shrink-0 rounded-full bg-line" aria-hidden="true" />
      </template>
    </PinInputRoot>
  </div>
</template>
