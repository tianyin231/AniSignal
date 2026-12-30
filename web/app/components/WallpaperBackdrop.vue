<script setup lang="ts">
// 应用唯一的随机壁纸背景层，不随页面和布局切换卸载。
// 图床原图或站内备用图固定在页面最底层，承托玻璃面板；
// 未开启或加载失败时不渲染（自然回退默认底色）。
// 开启时给 <html> 挂 data-wallpaper：main.css 据此把实底卡片切成毛玻璃，让壁纸透出来。
const { status, src, handleRenderError } = useWallpaper()
const active = computed(() => status.value === 'on' && Boolean(src.value))

if (import.meta.client) {
  watch(active, (on) => document.documentElement.toggleAttribute('data-wallpaper', on), { immediate: true })
  onBeforeUnmount(() => document.documentElement.removeAttribute('data-wallpaper'))
}
</script>

<template>
  <Transition name="sd-wallpaper-fade">
    <div v-if="active" class="pointer-events-none fixed inset-0 -z-10" aria-hidden="true">
      <img
        :key="src"
        referrerpolicy="no-referrer"
        :src="src"
        alt=""
        class="absolute inset-0 size-full object-cover object-center"
        @error="handleRenderError"
      >
      <!-- 壁纸只做轻量明暗适配，文字可读性交给各层毛玻璃表面。 -->
      <div class="wallpaper-veil absolute inset-0" />
    </div>
  </Transition>
</template>
