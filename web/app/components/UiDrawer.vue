<script setup lang="ts">
import { X } from 'lucide-vue-next'
import {
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogOverlay,
  DialogPortal,
  DialogRoot,
  DialogTitle,
} from 'reka-ui'

/**
 * 全站统一滑出抽屉（基于 Reka UI Dialog）：
 * - left：移动端分组频道切换、来源专栏目录、后台管理菜单
 * - right：活动日历 / 内容库多维筛选抽屉
 * - bottom：移动端日程详情与快捷打卡底抽屉
 * 自动处理聚焦陷阱、Esc 关闭、遮罩点击关闭、背景滚动锁定与壁纸毛玻璃。
 */
const props = withDefaults(defineProps<{
  side?: 'left' | 'right' | 'bottom'
  title: string
  description?: string
}>(), {
  side: 'right',
  description: '',
})

const open = defineModel<boolean>('open', { default: false })

const panelClass = computed(() => {
  if (props.side === 'left') {
    return 'sd-drawer-left inset-y-0 left-0 h-dvh w-[min(20.5rem,86vw)] rounded-r-2xl border-r'
  }
  if (props.side === 'bottom') {
    return 'sd-drawer-bottom inset-x-0 bottom-0 max-h-[84dvh] w-full rounded-t-2xl border-t pb-[env(safe-area-inset-bottom)]'
  }
  return 'sd-drawer-right inset-y-0 right-0 h-dvh w-[min(22rem,88vw)] rounded-l-2xl border-l'
})
</script>

<template>
  <DialogRoot v-model:open="open">
    <DialogPortal>
      <DialogOverlay class="sd-drawer-overlay fixed inset-0 z-50 bg-ink/45 backdrop-blur-[2px]" />
      <DialogContent
        class="sd-drawer-panel fixed z-50 flex flex-col border-line bg-card text-ink shadow-2xl outline-none"
        :class="panelClass"
      >
        <div v-if="side === 'bottom'" class="flex justify-center pt-2.5 pb-1" aria-hidden="true">
          <span class="h-1 w-9 rounded-full bg-line" />
        </div>

        <header class="flex shrink-0 items-center justify-between gap-2 border-b border-line-soft px-4 py-3">
          <div class="min-w-0">
            <DialogTitle class="truncate text-[15px] font-bold text-ink">{{ title }}</DialogTitle>
            <DialogDescription v-if="description" class="mt-0.5 truncate text-xs text-muted">
              {{ description }}
            </DialogDescription>
            <DialogDescription v-else class="sr-only">{{ title }}</DialogDescription>
          </div>
          <div class="flex shrink-0 items-center gap-1">
            <slot name="header-extra" />
            <DialogClose as-child>
              <button
                type="button"
                class="grid size-9 place-items-center rounded-lg text-muted transition-colors hover:bg-chip hover:text-ink"
                aria-label="关闭抽屉"
              >
                <X :size="18" aria-hidden="true" />
              </button>
            </DialogClose>
          </div>
        </header>

        <div class="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 py-3.5">
          <slot />
        </div>

        <footer
          v-if="$slots.footer"
          class="flex shrink-0 items-center gap-2 border-t border-line-soft bg-card/95 px-4 py-3 pb-[max(0.75rem,env(safe-area-inset-bottom))]"
        >
          <slot name="footer" />
        </footer>
      </DialogContent>
    </DialogPortal>
  </DialogRoot>
</template>
