<script setup lang="ts">
import { Moon, Sun } from 'lucide-vue-next'

const theme = useState<'light' | 'dark'>('theme', () => 'light')

onMounted(() => {
  theme.value = document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light'
})

function applyTheme(next: 'light' | 'dark') {
  theme.value = next
  document.documentElement.classList.toggle('dark', next === 'dark')
  document.documentElement.dataset.theme = next
  try {
    localStorage.setItem('anisignal-theme', next)
  } catch {}
}

function toggle(event: MouseEvent) {
  const next = theme.value === 'dark' ? 'light' : 'dark'
  const doc = document as Document & {
    startViewTransition?: (callback: () => void) => { ready: Promise<void> }
  }
  const prefersReduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches

  if (!doc.startViewTransition || prefersReduced) {
    applyTheme(next)
    return
  }

  // 键盘触发时 event.clientX/Y 为 0，回退到按钮几何中心
  const target = event.currentTarget as HTMLElement | null
  const rect = target?.getBoundingClientRect()
  const x = event.clientX || (rect ? rect.left + rect.width / 2 : window.innerWidth / 2)
  const y = event.clientY || (rect ? rect.top + rect.height / 2 : 0)
  const endRadius = Math.hypot(
    Math.max(x, window.innerWidth - x),
    Math.max(y, window.innerHeight - y),
  )

  const transition = doc.startViewTransition(() => {
    applyTheme(next)
  })
  transition.ready.then(() => {
    document.documentElement.animate(
      {
        clipPath: [
          `circle(0px at ${x}px ${y}px)`,
          `circle(${endRadius}px at ${x}px ${y}px)`,
        ],
      },
      {
        duration: 500,
        easing: 'cubic-bezier(0.22, 1, 0.36, 1)',
        pseudoElement: '::view-transition-new(root)',
      },
    )
  }).catch(() => {})
}
</script>

<template>
  <button
    type="button"
    :aria-label="theme === 'dark' ? '切换到浅色模式' : '切换到深色模式'"
    class="group grid size-10 place-items-center rounded-[10px] text-muted transition-colors hover:bg-chip hover:text-ink"
    @click="toggle"
  >
    <Transition name="theme-icon" mode="out-in">
      <Sun v-if="theme === 'dark'" key="sun" :size="18" class="transition-transform duration-200 group-hover:rotate-12" />
      <Moon v-else key="moon" :size="18" class="transition-transform duration-200 group-hover:-rotate-12" />
    </Transition>
  </button>
</template>

<style scoped>
.theme-icon-enter-active,
.theme-icon-leave-active {
  transition: opacity 0.16s ease, transform 0.2s cubic-bezier(0.22, 1, 0.36, 1);
}
.theme-icon-enter-from {
  opacity: 0;
  transform: scale(0.75) rotate(-24deg);
}
.theme-icon-leave-to {
  opacity: 0;
  transform: scale(0.75) rotate(24deg);
}
</style>
