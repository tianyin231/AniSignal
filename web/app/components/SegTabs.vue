<script setup lang="ts" generic="T extends string | number">
import type { Component } from 'vue'
import { LayoutGroup, motion } from 'motion-v'
import { RadioGroupItem, RadioGroupRoot } from 'reka-ui'
import { SPRING_PILL } from '~/utils/motion'

/**
 * 全站唯一的分段筛选：2~6 个互斥选项共用一条底槽，白色滑块以弹簧跟随选中项。
 * 支持方向键切换；选项更多或会换行时改用 FilterChips。
 */
defineOptions({ inheritAttrs: false })
const props = defineProps<{
  options: readonly { key: T, label: string, icon?: Component, class?: string }[]
  label: string
  /** 手机端撑满整行，每项等宽 */
  block?: boolean
}>()
const model = defineModel<T>({ required: true })
const id = useId()
const value = computed({
  get: () => String(model.value),
  set: (next) => {
    const hit = props.options.find(option => String(option.key) === next)
    if (hit && hit.key !== model.value) model.value = hit.key
  },
})

// 选项放不下时可横向滑动，选中项始终滚到中间
const root = useTemplateRef<{ $el: HTMLElement }>('root')
function reveal(behavior: ScrollBehavior) {
  const el = root.value?.$el
  const active = el?.querySelector<HTMLElement>('[aria-checked="true"]')
  if (el && active && el.scrollWidth > el.clientWidth) el.scrollTo({ left: active.offsetLeft - (el.clientWidth - active.offsetWidth) / 2, behavior })
}
onMounted(() => reveal('instant'))
watch(value, () => reveal('smooth'), { flush: 'post' })
</script>

<template>
  <LayoutGroup :id="`seg-${id}`">
    <RadioGroupRoot
      ref="root"
      v-bind="$attrs"
      v-model="value"
      orientation="horizontal"
      :aria-label="label"
      class="sd-seg scroll-hint rail-scroll relative flex max-w-full gap-0.5 overflow-x-auto rounded-xl bg-chip p-[3px]"
      :class="block ? 'max-md:w-full' : 'w-fit'"
    >
      <RadioGroupItem
        v-for="option in options"
        :key="option.key"
        :value="String(option.key)"
        class="sd-press relative isolate inline-flex h-[38px] shrink-0 items-center justify-center gap-1.5 whitespace-nowrap rounded-[9px] px-3.5 text-[13px] transition-colors md:h-8"
        :class="[value === String(option.key) ? 'font-semibold text-ink' : 'text-muted hover:text-ink', { 'max-md:flex-1': block }, option.class]"
      >
        <motion.span
          v-if="value === String(option.key)"
          :layout-id="`seg-pill-${id}`"
          :transition="SPRING_PILL"
          class="sd-seg-pill pointer-events-none absolute inset-0 -z-10 rounded-[9px]"
          aria-hidden="true"
        />
        <component :is="option.icon" v-if="option.icon" :size="14" aria-hidden="true" />
        {{ option.label }}
      </RadioGroupItem>
    </RadioGroupRoot>
  </LayoutGroup>
</template>
