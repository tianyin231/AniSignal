<script setup lang="ts">
import { Star, X } from 'lucide-vue-next'

defineProps<{ active: boolean, calendar?: boolean }>()
const emit = defineEmits<{ apply: [] }>()
const { games, selected, setFavorites } = useFavoriteGames()
const draft = ref<string[]>([])
const dialog = ref<HTMLDialogElement>()
function edit() {
  draft.value = [...selected.value]
  dialog.value?.showModal()
}
function apply(keys: string[], enabled: boolean) {
  setFavorites(keys, enabled)
  emit('apply')
  dialog.value?.close()
}
</script>

<template>
  <div v-if="games.length" class="inline-flex shrink-0 items-center gap-1">
    <button v-if="active && !calendar" type="button" class="rounded-full bg-chip px-3 py-2 text-xs text-ink-2" @click="apply(selected, false)">全部游戏</button>
    <button type="button" class="inline-flex h-9 items-center gap-1.5 rounded-full px-3 text-[13px] font-medium"
      :class="active ? 'bg-brand-soft text-brand-ink' : 'bg-chip text-ink-2 hover:text-brand-ink'"
      :aria-pressed="active" @click="selected.length && !active ? apply(selected, true) : edit()">
      <Star :size="14" aria-hidden="true" />{{ active ? '常玩游戏 · ' + selected.length : selected.length ? '仅看常玩' : '常玩游戏' }}
    </button>
    <button v-if="selected.length && !active" type="button" class="px-1.5 text-xs text-muted hover:text-ink" @click="edit">编辑</button>
    <dialog ref="dialog" class="popover m-auto w-[min(28rem,92vw)] p-5 text-ink backdrop:bg-ink/25" aria-labelledby="favorite-title" @click.self="dialog?.close()">
      <header class="mb-4 flex items-center justify-between">
        <h2 id="favorite-title" class="text-lg font-bold">常玩游戏</h2>
        <button type="button" aria-label="关闭" class="p-2" @click="dialog?.close()"><X :size="18" /></button>
      </header>
      <div class="grid max-h-[55dvh] grid-cols-2 gap-2 overflow-y-auto">
        <label v-for="game in games" :key="game.key" class="flex cursor-pointer items-center gap-2 rounded-xl p-2.5 text-sm"
          :class="draft.includes(game.key) ? 'bg-brand-soft text-brand-ink' : 'bg-chip'">
          <input v-model="draft" type="checkbox" class="size-4 shrink-0 accent-brand" :value="game.key">{{ game.label }}
        </label>
      </div>
      <footer class="mt-5 flex items-center justify-between gap-3">
        <button type="button" class="text-sm text-muted hover:text-ink" @click="draft = []">清空选择</button>
        <button type="button" class="btn-primary px-4 py-2" @click="apply(draft, !!draft.length)">{{ draft.length ? '仅看常玩游戏' : '全部游戏' }}</button>
      </footer>
    </dialog>
  </div>
</template>
