import autoAnimate from '@formkit/auto-animate'
import type { AutoAnimateOptions } from '@formkit/auto-animate'

export default defineNuxtPlugin((nuxtApp) => {
  nuxtApp.vueApp.directive<HTMLElement, Partial<AutoAnimateOptions> | undefined>('auto-animate', {
    mounted(el, binding) {
      autoAnimate(el, { duration: 180, easing: 'ease-out', ...binding.value })
    },
    getSSRProps() {
      return {}
    },
  })
})
