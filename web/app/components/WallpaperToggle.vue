<script setup lang="ts">
import { Download, ImageOff, Loader2, RefreshCw, Wallpaper as WallpaperIcon } from 'lucide-vue-next'
import type { Component } from 'vue'

// 壁纸开关：与浅色/深色主题同级的用户偏好。开启后旁边提供“换一张”与当前原图安全下载。
// 按钮以 status 为 key 强制重挂载，确保每次状态切换都重绘图标。
const { status, src, downloadUrl, switching, enable, disable, next } = useWallpaper()
const toast = useAppToast()
const downloading = ref(false)

const title = computed(() => ({
  off: '开启随机壁纸背景',
  loading: '取消加载壁纸',
  on: '关闭随机壁纸背景',
  failed: '壁纸加载失败，已回退默认背景，点击重试',
})[status.value])

const icon = computed<{ comp: Component; class: string }>(() => ({
  off: { comp: ImageOff, class: '' },
  loading: { comp: Loader2, class: 'animate-spin' },
  on: { comp: WallpaperIcon, class: 'text-brand-ink' },
  failed: { comp: ImageOff, class: 'text-hot' },
})[status.value]!)

function onToggle() {
  if (status.value === 'on' || status.value === 'loading') disable()
  else if (status.value === 'off' || status.value === 'failed') enable()
}

async function onSwap() {
  const ok = await next()
  if (!ok) toast.err('暂时无法切换壁纸，请稍后重试')
}

function parseFilename(disposition: string | null): string {
  const match = disposition?.match(/filename="([^"]+)"/)
  if (match?.[1]) return match[1]
  return src.value.endsWith('.svg') ? 'anisignal-wallpaper.svg' : 'anisignal-wallpaper.jpg'
}

async function onDownload() {
  if (downloading.value || !downloadUrl.value) return
  downloading.value = true
  try {
    const response = await fetch(downloadUrl.value, { credentials: 'same-origin' })
    if (!response.ok) {
      let detail = '壁纸下载失败，请稍后重试'
      try {
        const payload = await response.json()
        if (typeof payload?.detail === 'string' && payload.detail) detail = payload.detail
      } catch { /* ignore */ }
      toast.err(detail)
      return
    }
    const blob = await response.blob()
    const objectUrl = URL.createObjectURL(blob)
    try {
      const link = document.createElement('a')
      link.href = objectUrl
      link.download = parseFilename(response.headers.get('content-disposition'))
      document.body.appendChild(link)
      link.click()
      link.remove()
    } finally {
      setTimeout(() => URL.revokeObjectURL(objectUrl), 1000)
    }
  } catch {
    toast.err('壁纸下载失败，请检查网络后重试')
  } finally {
    downloading.value = false
  }
}
</script>

<template>
  <div class="flex items-center gap-0.5">
    <button
      :key="status"
      type="button"
      :aria-label="title"
      :title="title"
      class="grid size-9 place-items-center rounded-[10px] text-muted transition-colors hover:bg-chip hover:text-ink sm:size-10"
      @click="onToggle"
    >
      <component :is="icon.comp" :size="18" :class="icon.class" />
    </button>
    <button
      v-if="status === 'on'"
      type="button"
      title="换一张壁纸"
      aria-label="换一张壁纸"
      :disabled="switching"
      class="grid size-9 place-items-center rounded-[10px] text-muted transition-colors hover:bg-chip hover:text-ink disabled:opacity-50 sm:size-10"
      @click="onSwap"
    >
      <RefreshCw :size="16" :class="{ 'animate-spin': switching }" />
    </button>
    <button
      v-if="status === 'on'"
      type="button"
      title="下载当前背景原图"
      aria-label="下载当前背景原图"
      :disabled="downloading"
      class="grid size-9 place-items-center rounded-[10px] text-muted transition-colors hover:bg-chip hover:text-ink disabled:opacity-50 sm:size-10"
      @click="onDownload"
    >
      <Loader2 v-if="downloading" :size="16" class="animate-spin" />
      <Download v-else :size="17" />
    </button>
  </div>
</template>
