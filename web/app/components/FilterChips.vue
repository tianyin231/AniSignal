<script setup lang="ts" generic="T extends string">
import { LayoutGroup, motion } from 'motion-v'
import { SPRING_PILL } from '~/utils/motion'

/** 选项较多的筛选（平台、游戏、话题）：始终一行，横向滑动，选中项自动滚到可见处。 */
defineOptions({ inheritAttrs: false })
const props = defineProps<{ options: { key: T, label: string, dot?: string, color?: string, count?: number }[], label: string }>()
const model = defineModel<T>({ required: true })
const id = useId()
const rail = ref<HTMLElement>()
function reveal(behavior: ScrollBehavior) {
  const el = rail.value
  const active = el?.querySelector<HTMLElement>('[aria-pressed="true"]')
  if (el && active) el.scrollTo({ left: active.offsetLeft - (el.clientWidth - active.offsetWidth) / 2, behavior })
}
onMounted(() => reveal('instant'))
watch([model, () => props.options.length], () => reveal('smooth'), { flush: 'post' })
</script>

<template>
  <LayoutGroup :id="`chips-${id}`">
    <div ref="rail" v-bind="$attrs" class="scroll-hint rail-scroll relative flex min-w-0 items-center gap-1 overflow-x-auto" role="group" :aria-label="label">
      <button
        v-for="option in options"
        :key="option.key"
        type="button"
        class="sd-press relative isolate inline-flex h-10 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full px-3.5 text-[13px] transition-colors md:h-8 md:px-3"
        :class="model === option.key ? 'font-semibold text-accent-ink' : 'text-muted hover:bg-chip hover:text-ink'"
        :aria-pressed="model === option.key"
        @click="model = option.key"
      >
        <motion.span
          v-if="model === option.key"
          :layout-id="`chips-pill-${id}`"
          :transition="SPRING_PILL"
          class="pointer-events-none absolute inset-0 -z-10 rounded-full bg-accent-soft"
          aria-hidden="true"
        />
        <span v-if="option.dot || option.color" class="size-[7px] shrink-0 rounded-full" :class="option.dot" :style="option.color ? { backgroundColor: option.color } : undefined" aria-hidden="true" />
        {{ option.label }}
        <span v-if="option.count" class="num text-xs opacity-70">{{ option.count }}</span>
      </button>
    </div>
  </LayoutGroup>
</template>
