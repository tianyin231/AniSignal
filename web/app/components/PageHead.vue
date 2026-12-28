<script setup lang="ts">
/** 栏目页统一页头：大标题 + 可选数量，右侧放本页操作。各页标题字号、位置与首页一致。 */
defineProps<{ title: string, count?: number | null }>()
</script>

<template>
  <header class="mb-4 flex flex-wrap items-center justify-between gap-x-6 gap-y-3 md:mb-5">
    <div class="wall-heading min-w-0">
      <h1 class="sd-page-title">
        {{ title }}<span v-if="count" class="num ml-2.5 text-xl font-medium tracking-normal text-faint"><span class="sr-only">，共 </span><NumFlow :value="count" /></span>
      </h1>
    </div>
    <div v-if="$slots.default" class="flex min-w-0 flex-wrap items-center gap-2 max-md:w-full">
      <slot />
    </div>
  </header>
</template>
