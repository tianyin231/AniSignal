<script setup lang="ts">
import { platformMeta, regionMeta, type SourceRef } from '~/utils/data'

defineProps<{ sources: (SourceRef & { contentId?: number | null })[] }>()
</script>

<template>
  <div class="overflow-x-auto">
    <table class="w-full min-w-[600px] text-left text-[13px]">
      <thead>
        <tr class="border-b border-line text-xs text-muted">
          <th class="whitespace-nowrap py-3 pr-4 font-medium">平台</th>
          <th class="whitespace-nowrap py-3 pr-4 font-medium">账号</th>
          <th class="whitespace-nowrap py-3 pr-4 font-medium">区域</th>
          <th class="whitespace-nowrap py-3 pr-4 font-medium">发布时间</th>
          <th class="whitespace-nowrap py-3 pr-4 font-medium">译文</th>
          <th class="whitespace-nowrap py-3 pr-4 font-medium">详情</th>
          <th class="whitespace-nowrap py-3 font-medium">原文</th>
        </tr>
      </thead>
      <tbody class="divide-y divide-line-soft">
        <tr v-for="s in sources" :key="s.platform + s.account + s.publishedAt">
          <td class="whitespace-nowrap py-3 pr-4">
            <span class="inline-flex items-center gap-1.5">
              <span
                class="grid size-4 shrink-0 place-items-center rounded-full text-[8px] font-bold text-white"
                :class="platformMeta[s.platform].badge"
                >{{ platformMeta[s.platform].short }}</span>
              <span class="text-ink-2">{{ platformMeta[s.platform].label }}</span>
            </span>
          </td>
          <td class="whitespace-nowrap py-3 pr-4 text-muted">{{ s.account }}</td>
          <td class="whitespace-nowrap py-3 pr-4 text-muted">{{ regionMeta[s.region] }}</td>
          <td class="whitespace-nowrap py-3 pr-4 tabular-nums text-muted">{{ s.publishedAt }}</td>
          <td class="whitespace-nowrap py-3 pr-4">
            <span v-if="s.translated" class="chip bg-brand-soft text-brand-ink">已译</span>
            <span v-else class="text-faint">—</span>
          </td>
          <td class="whitespace-nowrap py-3 pr-4">
            <NuxtLink v-if="s.contentId" :to="`/contents/${s.contentId}`" class="link">站内 ↗</NuxtLink>
            <span v-else class="text-faint">—</span>
          </td>
          <td class="whitespace-nowrap py-3">
            <a v-if="s.url" :href="s.url" target="_blank" rel="noopener" class="link">原文 ↗</a>
            <span v-else class="text-faint">—</span>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>
