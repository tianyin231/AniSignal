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
    <div class="flex flex-col sm:min-h-[176px]">
      <div class="min-w-0" :class="cover ? 'sm:max-w-[52%]' : ''">
        <p class="num text-xs font-semibold uppercase tracking-[0.24em]" :class="cover ? 'text-muted' : tone.text">{{ meta.en }}</p>
        <h1 class="mt-1.5 text-[34px] font-extrabold leading-none tracking-tight text-ink sm:text-[46px]">{{ meta.label }}</h1>
        <div class="mt-3 h-6 min-w-0">
          <NuxtLink v-if="latest" :to="latest.to" class="block truncate text-[15px] text-ink-2 transition-colors hover:text-ink">
            最新：{{ latest.title }}
          </NuxtLink>
        </div>
      </div>
      <div class="mt-auto flex flex-col items-start gap-3.5 pt-4">
        <div class="flex flex-wrap gap-x-6 gap-y-2 text-[13px] text-muted">
          <p><span class="num mr-1.5 text-2xl font-bold text-ink">{{ ongoing }}</span>项进行中</p>
          <p><span class="num mr-1.5 text-2xl font-bold text-ink">{{ upcoming }}</span>项即将开始</p>
          <p><span class="num mr-1.5 text-2xl font-bold text-ink">{{ newCount ?? '—' }}</span>条新内容</p>
        </div>
        <nav v-if="quickLinks.length" class="-mx-5 flex max-w-[calc(100%+2.5rem)] gap-2 overflow-x-auto px-5 py-0.5 [scrollbar-width:none] sm:mx-0 sm:max-w-full sm:flex-wrap sm:overflow-visible sm:px-0" :aria-label="`${meta.label}官方入口`">
          <a
            v-for="link in quickLinks"
            :key="link.url"
            :href="link.url"
            target="_blank"
            rel="noopener"
            class="sd-hero-pill sd-press inline-flex h-9 max-w-[14.5rem] shrink-0 items-center gap-1.5 rounded-full px-3 text-[12.5px] font-medium transition-colors sm:h-8"
          >
            <span class="truncate">{{ link.label || link.title }}</span>
            <ArrowUpRight :size="13" class="shrink-0 text-faint" aria-hidden="true" />
          </a>
        </nav>
      </div>
    </div>
  </SignalHero>
</template>
