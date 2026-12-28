<script setup lang="ts">
import { imageSrcset, imageUrl } from '~/utils/image'

/**
 * 统一信号台频道头图基座（浅/深主题与壁纸毛玻璃自适应）：
 * 被游戏频道（ChannelHero）、AI/Galgame 快讯（ChannelPage）与所有主题流（TopicChannelHero）共用，
 * 右侧封面经 mask-image 柔雾羽化融入底板，既保原色质感又保证左侧文字高对比度。
 */
const props = withDefaults(defineProps<{
  ariaLabel: string
  cover?: string
  coverWidth?: 'wide' | 'half'
  accentHex?: string
  themeClass?: string
  hasAside?: boolean
}>(), {
  cover: '',
  coverWidth: 'half',
  accentHex: '',
  themeClass: '',
  hasAside: false,
})

const coverFailed = ref(false)
watch(() => props.cover, () => { coverFailed.value = false })
const showCover = computed(() => Boolean(props.cover && !coverFailed.value))
</script>

<template>
  <section
    class="sd-hero relative isolate overflow-hidden"
    :class="themeClass"
    :style="accentHex ? { '--sd-hero-tone': accentHex } : undefined"
    :aria-label="ariaLabel"
  >
    <!-- 有封面时：直接用同一封面图做大半径模糊氛围底色，色彩自然随头图流动；无封面时回退轻量频道柔光 -->
    <div v-if="showCover" class="pointer-events-none absolute inset-0 -z-10 overflow-hidden" aria-hidden="true">
      <img
        :src="imageUrl(cover, 320)"
        alt=""
        decoding="async"
        referrerpolicy="no-referrer"
        class="sd-hero-ambient-img size-full object-cover"
      >
      <div class="sd-hero-ambient-veil absolute inset-0" />
    </div>
    <div v-else class="sd-hero-glow pointer-events-none absolute inset-0 -z-10" aria-hidden="true" />

    <!-- 右侧封面图：mask-image 直接羽化融入底板，不压黑遮罩 -->
    <div
      v-if="showCover"
      class="sd-hero-cover pointer-events-none relative w-full overflow-hidden sm:absolute sm:inset-y-0 sm:right-0 sm:-z-10"
      :data-width="coverWidth"
      :class="coverWidth === 'wide' ? 'sm:w-[62%]' : 'sm:w-[46%]'"
    >
      <img
        :src="imageUrl(cover, 1600)"
        :srcset="imageSrcset(cover, [640, 960, 1600])"
        :sizes="coverWidth === 'wide' ? '(min-width: 1280px) 760px, (min-width: 640px) 62vw, 100vw' : '(min-width: 640px) 46vw, 100vw'"
        alt=""
        decoding="async"
        fetchpriority="high"
        referrerpolicy="no-referrer"
        class="aspect-[16/9] w-full object-cover sm:aspect-auto sm:h-full"
        :class="coverWidth === 'wide' ? 'opacity-95 dark:opacity-90' : 'opacity-90 dark:opacity-80'"
        @error="coverFailed = true"
      >
    </div>

    <!-- 内容布局：支持右侧独立卡片插槽或封面并排 -->
    <div
      class="relative px-5 py-6 sm:px-8 sm:py-7"
      :class="[
        hasAside && !showCover ? 'grid items-center gap-6 lg:grid-cols-[minmax(0,1fr)_320px]' : '',
        showCover ? 'max-sm:-mt-10 max-sm:pt-2' : '',
      ]"
    >
      <div class="min-w-0" :class="showCover && coverWidth === 'half' ? 'sm:max-w-[54%]' : ''">
        <slot />
      </div>
      <slot v-if="hasAside && !showCover" name="aside" />
    </div>
  </section>
</template>
