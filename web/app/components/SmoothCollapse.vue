<script setup lang="ts">
/**
 * 基于 CSS Grid 0fr <-> 1fr 的平滑高度展开/收起容器：
 * 避免 v-if 区块突然出现或消失导致的页面整体上下跳变，收起时自动 inert 屏蔽焦点。
 */
defineProps<{ open: boolean }>()
</script>

<template>
  <div
    class="sd-collapse"
    :data-open="open ? 'true' : 'false'"
    :aria-hidden="!open || undefined"
    :inert="!open"
  >
    <div class="sd-collapse-inner">
      <slot />
    </div>
  </div>
</template>
