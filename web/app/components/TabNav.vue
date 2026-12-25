<script setup lang="ts">
import { LayoutGroup, motion } from 'motion-v'
import { SPRING_PILL } from '~/utils/motion'

interface Tab {
  key: string
  label: string
}
defineProps<{ tabs: Tab[]; modelValue: string }>()
const emit = defineEmits<{ (e: 'update:modelValue', value: string): void }>()
const groupId = useId()
</script>

<template>
  <div class="sticky top-[56px] z-30 mb-3 md:top-16 md:mb-4">
    <div class="panel flex max-w-full items-center justify-between gap-2 rounded-[14px] p-1">
      <LayoutGroup :id="`tabnav-${groupId}`">
        <div class="inline-flex gap-0.5 overflow-x-auto [scrollbar-width:none]" role="tablist">
          <!-- 选中态用频道强调色 + 弹簧滑块：进入游戏频道后随该游戏品牌色变化 -->
          <button
            v-for="t in tabs"
            :key="t.key"
            type="button"
            role="tab"
            :aria-selected="modelValue === t.key"
            class="relative isolate h-9 whitespace-nowrap rounded-[10px] px-3.5 text-sm transition-colors"
            :class="modelValue === t.key ? 'font-semibold text-accent-ink' : 'text-muted hover:bg-chip hover:text-ink'"
            @click="emit('update:modelValue', t.key)"
          >
            <motion.span
              v-if="modelValue === t.key"
              :layout-id="`tabnav-pill-${groupId}`"
              :transition="SPRING_PILL"
              class="pointer-events-none absolute inset-0 rounded-[10px] bg-accent-soft"
              aria-hidden="true"
            />
            <span class="relative z-10">{{ t.label }}</span>
          </button>
        </div>
      </LayoutGroup>
      <!-- 右侧动作区（可选）：随吸顶行常驻 -->
      <slot name="actions" />
    </div>
  </div>
</template>
