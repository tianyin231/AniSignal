<script setup lang="ts">
import { Bell, ScanText } from 'lucide-vue-next'
import { PAGE_ALERT_LABELS, type PageAlertWhen } from '~/utils/lexicon'

const when = defineModel<PageAlertWhen>('when', { required: true })
const terms = defineModel<string>('terms', { required: true })
defineProps<{ busy: boolean, present?: string[], error?: string, ready: boolean }>()
defineEmits<{ preview: [] }>()
</script>

<template>
  <fieldset class="min-w-0 space-y-2 border-t border-line-soft pt-3 text-xs sm:col-span-2">
    <legend class="sr-only">提醒条件</legend>
    <div class="flex flex-wrap items-center justify-between gap-2">
      <span class="inline-flex items-center gap-1.5 font-semibold text-ink"><Bell :size="14" />提醒条件</span>
      <button type="button" class="inline-flex items-center gap-1 text-brand-ink hover:underline disabled:opacity-50" :disabled="busy || !ready" @click="$emit('preview')">
        <ScanText :size="14" />{{ busy ? '解析中…' : '测试规则' }}
      </button>
    </div>
    <div class="flex flex-wrap gap-1 rounded-xl bg-chip p-1" role="group" aria-label="提醒条件">
      <button
        v-for="(label, key) in PAGE_ALERT_LABELS" :key="key" type="button" :aria-pressed="when === key"
        class="min-h-8 flex-1 whitespace-nowrap rounded-lg px-2 font-medium transition-colors"
        :class="when === key ? 'bg-card text-brand-ink shadow-sm' : 'text-muted hover:text-ink'"
        @click="when = key"
      >{{ label }}</button>
    </div>
    <template v-if="when !== 'any'">
      <input v-model="terms" class="input h-9 w-full text-xs" aria-label="提醒关键词" placeholder="逗号分隔，匹配任一词，如 开放报名，现货">
      <p class="leading-relaxed text-muted">{{ when === 'appears' ? '标题或正文新出现任一关键词时提醒' : '任一关键词从标题和正文中消失时提醒' }}，其他已收录的变化仍可回看</p>
    </template>
    <div aria-live="polite">
      <p v-if="error" class="text-hot">{{ error }}</p>
      <p v-else-if="present && when !== 'any'" class="break-words rounded-lg bg-brand-soft px-3 py-2 text-brand-ink">
        {{ present.length ? `当前含有「${present.join('、')}」` : '当前不含这些关键词' }}，首次采集仅记录快照
      </p>
    </div>
  </fieldset>
</template>
