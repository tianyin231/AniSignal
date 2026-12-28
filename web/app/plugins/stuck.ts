/**
 * v-stuck：吸顶条真正贴住顶栏时挂上 data-stuck，供样式区分「随卡片静止」与「压在内容上」两种状态。
 * 响应式断点跨越 md（top-14 / md:top-16）时自动重建观察器，保持贴顶阈值精确。
 */
export default defineNuxtPlugin((nuxtApp) => {
  const cleanups = new WeakMap<Element, () => void>()
  nuxtApp.vueApp.directive<HTMLElement>('stuck', {
    mounted(el) {
      let observer: IntersectionObserver | undefined
      const observe = () => {
        observer?.disconnect()
        const top = Number.parseFloat(getComputedStyle(el).top) || 0
        // 顶边多收 1px：贴住后必被裁掉一线；底边远远放宽，未贴住时始终算完整可见。
        // 这样只有「贴住 / 未贴住」两种结果，一次跳到页面深处也不会漏判。
        observer = new IntersectionObserver(([entry]) => {
          if (entry) el.toggleAttribute('data-stuck', entry.intersectionRatio < 1)
        }, { rootMargin: `-${top + 1}px 0px 1000000px 0px`, threshold: 1 })
        observer.observe(el)
      }
      observe()
      const mq = window.matchMedia('(min-width: 48rem)')
      mq.addEventListener('change', observe)
      cleanups.set(el, () => {
        observer?.disconnect()
        mq.removeEventListener('change', observe)
      })
    },
    unmounted(el) {
      cleanups.get(el)?.()
      cleanups.delete(el)
    },
    getSSRProps: () => ({}),
  })
})
