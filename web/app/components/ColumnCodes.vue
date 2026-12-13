<script setup lang="ts">
import type { ColumnArchive } from '~/utils/columns'
import { fmtTime } from '~/utils/admin-types'

const props = defineProps<{ codes: ColumnArchive['codes'] }>()
const active = computed(() => props.codes.filter(c => !c.expired))
const expired = computed(() => props.codes.filter(c => c.expired))
</script>

<template>
  <CodesCard v-if="active.length" :codes="active" compact />
  <details v-if="expired.length" class="panel p-4 text-sm">
    <summary class="cursor-pointer font-semibold text-ink-2">往期兑换码记录（已过期）</summary>
    <p v-for="code in expired" :key="code.code" class="mt-3 flex flex-wrap justify-between gap-1 text-xs text-muted">
      <code class="break-all">{{ code.code }}</code>{{ code.expires_at ? fmtTime(code.expires_at) : '有效期未公布' }}
    </p>
  </details>
</template>
