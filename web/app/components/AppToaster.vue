<script setup lang="ts">
import { Toaster } from 'vue-sonner'
import 'vue-sonner/style.css'

const theme = useState<'light' | 'dark'>('theme', () => 'light')
</script>

<template>
  <ClientOnly>
    <Toaster
      class="sd-toaster"
      position="bottom-right"
      :theme="theme"
      :visible-toasts="4"
      :offset="{ bottom: '16px', right: '16px' }"
      :mobile-offset="{ bottom: '76px', left: '12px', right: '12px' }"
      close-button
      :toast-options="{
        classes: {
          toast: 'sd-toast',
          title: 'sd-toast-title',
          description: 'sd-toast-desc',
          closeButton: 'sd-toast-close',
        },
      }"
    />
  </ClientOnly>
</template>
