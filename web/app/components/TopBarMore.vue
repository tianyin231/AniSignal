<script setup lang="ts">
import { motion } from 'motion-v'
import { BarChart3, BellRing, ChevronDown, HeartPulse } from 'lucide-vue-next'
import {
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuPortal,
  DropdownMenuRoot,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from 'reka-ui'
import GitHubMark from '~/components/GitHubMark.vue'
import type { RouteLocationRaw } from 'vue-router'
import { SPRING_PILL } from '~/utils/motion'

// 顶栏"更多"：放不下的频道（按宽度自动收纳）+ 全站工具页入口。
// 使用 Reka UI DropdownMenu 自动处理视口边界碰撞、键盘导航与点击外部关闭。
export interface MoreChannel { key: string, label: string, to: RouteLocationRaw, dot: string }
const props = defineProps<{ channels: MoreChannel[] }>()

const TOOLS = [
  { to: '/stats', label: '数据统计', hint: '每日入库量与采集趋势', icon: BarChart3 },
  { to: '/sources', label: '来源健康', hint: '各来源的抓取状态', icon: HeartPulse },
  { to: '/watch', label: '订阅与通知', hint: '关注流、邮件与机器人', icon: BellRing },
  { to: '/project', label: '开源与更新', hint: '项目代码、贡献者与提交记录', icon: GitHubMark },
] as const

const route = useRoute()
const open = ref(false)
const toolActive = computed(() => TOOLS.some(tool => tool.to === route.path))

watch(() => route.fullPath, () => { open.value = false })
</script>

<template>
  <!-- 保持单根 HTMLElement，供 AppTopBar ResizeObserver 读取 offsetWidth -->
  <div class="relative flex shrink-0 items-stretch">
    <DropdownMenuRoot v-model:open="open" :modal="false">
      <DropdownMenuTrigger as-child>
        <button
          type="button"
          class="relative flex items-center gap-0.5 whitespace-nowrap border-b-2 border-transparent px-3 text-sm transition-colors"
          :class="toolActive ? 'font-semibold text-ink' : 'text-muted hover:text-ink'"
        >
          <span>更多</span><ChevronDown :size="14" class="transition-transform duration-150" :class="{ 'rotate-180': open }" aria-hidden="true" />
          <motion.span
            v-if="toolActive"
            layout-id="topbar-channel-bar"
            :transition="SPRING_PILL"
            class="pointer-events-none absolute inset-x-2 -bottom-0.5 h-[2.5px] rounded-full bg-brand"
            aria-hidden="true"
          />
        </button>
      </DropdownMenuTrigger>

      <DropdownMenuPortal>
        <DropdownMenuContent
          align="end"
          :side-offset="6"
          :collision-padding="12"
          aria-label="更多"
          class="popover sd-menu-content z-50 max-h-[calc(100dvh-7rem)] max-w-[92vw] overflow-y-auto p-1.5"
          :class="props.channels.length > 6 ? 'w-96' : 'w-64'"
        >
          <template v-if="props.channels.length">
            <DropdownMenuLabel class="px-3 pb-1 pt-1.5 text-[11px] font-semibold tracking-wide text-faint">
              频道
            </DropdownMenuLabel>
            <div :class="{ 'grid grid-cols-2': props.channels.length > 6 }">
              <DropdownMenuItem v-for="ch in props.channels" :key="ch.key" as-child>
                <NuxtLink
                  :to="ch.to"
                  class="flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm text-ink-2 outline-none transition-colors data-[highlighted]:bg-chip data-[highlighted]:text-ink"
                >
                  <span class="size-2 shrink-0 rounded-full" :class="ch.dot" aria-hidden="true" />{{ ch.label }}
                </NuxtLink>
              </DropdownMenuItem>
            </div>
            <DropdownMenuSeparator class="mx-2 my-1.5 h-px bg-line-soft" />
          </template>

          <DropdownMenuLabel class="px-3 pb-1 pt-1.5 text-[11px] font-semibold tracking-wide text-faint">
            全站
          </DropdownMenuLabel>
          <DropdownMenuItem v-for="tool in TOOLS" :key="tool.to" as-child>
            <NuxtLink
              :to="tool.to"
              class="flex items-center gap-3 rounded-lg px-3 py-2 outline-none transition-colors data-[highlighted]:bg-chip"
              :aria-current="route.path === tool.to ? 'page' : undefined"
            >
              <span class="grid size-8 shrink-0 place-items-center rounded-lg bg-chip text-ink-2" aria-hidden="true">
                <component :is="tool.icon" :size="16" />
              </span>
              <span class="min-w-0">
                <span class="block text-sm font-medium" :class="route.path === tool.to ? 'text-brand-ink' : 'text-ink'">{{ tool.label }}</span>
                <span class="block truncate text-xs text-muted">{{ tool.hint }}</span>
              </span>
            </NuxtLink>
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenuPortal>
    </DropdownMenuRoot>
  </div>
</template>
