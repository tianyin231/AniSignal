/**
 * v-rise：首屏以下的卡片滚到眼前时轻轻浮入一次。
 * 只处理挂载时尚在视口下方的元素，首屏与无脚本环境始终直接可见；系统开启「减弱动态效果」时不启用。
 */
export default defineNuxtPlugin((nuxtApp) => {
  let observer: IntersectionObserver | undefined
  const reveal = (el: Element) => {
    observer?.unobserve(el)
    el.classList.replace('sd-rise-wait', 'sd-rise')
  }
  nuxtApp.vueApp.directive<HTMLElement>('rise', {
    mounted(el) {
      if (matchMedia('(prefers-reduced-motion: reduce)').matches || el.getBoundingClientRect().top < innerHeight) return
      observer ??= new IntersectionObserver(entries => entries.forEach(entry => entry.isIntersecting && reveal(entry.target)), { rootMargin: '0px 0px -6% 0px' })
      el.classList.add('sd-rise-wait')
      observer.observe(el)
    },
    unmounted: el => observer?.unobserve(el),
    getSSRProps: () => ({}),
  })
})
