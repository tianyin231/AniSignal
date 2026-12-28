<script setup lang="ts">
import { ArrowUpRight } from 'lucide-vue-next'
import { channelThemeClass, communityClasses, communityMeta } from '~/composables/useGameSection'

/**
 * 游戏频道头图：基于统一 SignalHero 基座，展示游戏名、核心数字与官方入口。
 */
const props = defineProps<{
  communityKey: string
  cover?: string
  newCount: number | null
  ongoing: number
  upcoming: number
  latest?: { title: string, to: string } | null
}>()

const meta = computed(() => communityMeta(props.communityKey))
const tone = computed(() => communityClasses(meta.value?.color ?? 'blue'))

const key = computed(() => props.communityKey)
const { items: links, fetchOnce } = useOfficialLinks(key)
onMounted(() => fetchOnce())
watch(key, () => fetchOnce())
const quickLinks = computed(() => links.value.slice(0, 6))
</script>

<template>
  <SignalHero
    v-if="meta"
    class="mb-4 md:mb-5"
    :aria-label="`${meta.label}频道`"
    :cover="cover"
    cover-width="wide"
    :theme-class="channelThemeClass(communityKey)"
  >
    <div class="flex flex-col sm:min-h-[184px]" :class="{ 'max-sm:-mt-24': cover }">
      <p class="num text-xs font-medium uppercase tracking-[0.24em]" :class="tone.text">{{ meta.en }}</p>
      <h1 class="mt-1.5 text-[36px] font-extrabold leading-none text-white sm:text-[48px]">{{ meta.label }}</h1>
      <div class="mt-3 h-6 min-w-0">
        <NuxtLink v-if="latest" :to="latest.to" class="block max-w-xl truncate text-[15px] text-white/85 hover:text-white">
          最新：{{ latest.title }}
        </NuxtLink>
      </div>
      <div class="mt-auto flex flex-wrap items-end justify-between gap-x-8 gap-y-4 pt-5">
        <div class="flex flex-wrap gap-x-6 gap-y-2 text-[13px] text-white/75">
          <p><span class="num mr-1.5 text-2xl font-bold text-white">{{ ongoing }}</span>项进行中</p>
          <p><span class="num mr-1.5 text-2xl font-bold text-white">{{ upcoming }}</span>项即将开始</p>
          <p><span class="num mr-1.5 text-2xl font-bold text-white">{{ newCount ?? '—' }}</span>条新内容</p>
        </div>
        <nav v-if="quickLinks.length" class="-mx-5 flex h-9 max-w-[calc(100%+2.5rem)] gap-2 overflow-x-auto px-5 [scrollbar-width:none] sm:mx-0 sm:max-w-full sm:px-0" :aria-label="`${meta.label}官方入口`">
          <a
            v-for="link in quickLinks"
            :key="link.url"
            :href="link.url"
            target="_blank"
            rel="noopener"
            class="inline-flex h-9 max-w-[16rem] shrink-0 items-center gap-1.5 rounded-full bg-white/12 px-3.5 text-[13px] text-white backdrop-blur-md transition-colors hover:bg-white/22"
          >
            <span class="truncate">{{ link.label || link.title }}</span>
            <ArrowUpRight :size="13" class="shrink-0" aria-hidden="true" />
          </a>
        </nav>
      </div>
    </div>
  </SignalHero>
</template>
