<script setup lang="ts">
/** 栏目页统一页头：大标题 + 可选数量，右侧放本页操作。各页标题字号、位置与首页一致。 */
defineProps<{ title: string, count?: number | null, /** 只有一个小按钮时，手机上也与标题同排 */ inline?: boolean }>()
</script>

<template>
  <header class="mb-4 flex items-center justify-between gap-x-6 gap-y-3 md:mb-5" :class="{ 'flex-wrap': !inline }">
    <div class="wall-heading min-w-0">
      <h1 class="sd-page-title">
        {{ title }}<span v-if="count" class="num ml-2.5 text-xl font-medium tracking-normal text-faint"><span class="sr-only">，共 </span><NumFlow :value="count" /></span>
      </h1>
    </div>
    <div v-if="$slots.default" class="flex items-center gap-2" :class="inline ? 'shrink-0' : 'min-w-0 flex-wrap max-md:w-full'">
      <slot />
    </div>
  </header>
</template>
