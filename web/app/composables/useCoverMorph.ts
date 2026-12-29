import type { ContentDetail } from '~/composables/usePublicApi'
import { imageUrl } from '~/utils/image'

const ready = new Map<string, ContentDetail>()
// 模块级转场锁：防止用户连续点击不同卡片时并发触发 startViewTransition 互相覆盖 data-morph
let morphBusy = false

/** 详情页取用点击时已经拿到的正文；只用一次，之后仍走正常请求。 */
export function takeReadyContent(id: string) {
  const hit = ready.get(id)
  ready.delete(id)
  return hit
}

function warmHeroImage(content: ContentDetail): Promise<void> {
  if (!content.media[0]) return Promise.resolve()
  const src = imageUrl(content.media[0], 1280)
  if (!src) return Promise.resolve()
  return new Promise((resolve) => {
    const img = new Image()
    img.referrerPolicy = 'no-referrer'
    const done = () => resolve()
    const timer = setTimeout(done, 180)
    img.onload = () => { clearTimeout(timer); done() }
    img.onerror = () => { clearTimeout(timer); done() }
    img.src = src
  })
}

/**
 * 点开内容时，列表里的封面直接展开成详情页的大图（View Transitions）。
 * 先取回正文再切换画面，等待期间页面仍可操作；浏览器不支持、开启减弱动态效果或带修饰键点击时走普通跳转。
 */
export function useCoverMorph() {
  const nuxtApp = useNuxtApp()
  const router = useRouter()
  const { api } = usePublicApi()
  const indicator = useLoadingIndicator()

  return async function openWithCover(event: MouseEvent, id: string) {
    const trigger = event.currentTarget as HTMLElement | null
    const image = trigger?.querySelector<HTMLElement>('[data-cover]')
      ?? trigger?.closest('.sd-feed-row')?.querySelector<HTMLElement>('[data-cover]')
      ?? null
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button || event.defaultPrevented) return
    if (!image || !document.startViewTransition || matchMedia('(prefers-reduced-motion: reduce)').matches) return
    event.preventDefault()
    if (morphBusy) return
    morphBusy = true
    const to = router.resolve(`/contents/${id}`)
    const root = document.documentElement
    indicator.start()
    try {
      const [content] = await Promise.all([api<ContentDetail>(`/api/contents/${id}`), preloadRouteComponents(to)])
      ready.clear()
      ready.set(id, content)
      await warmHeroImage(content)
      image.style.viewTransitionName = 'sd-cover'
      const transition = document.startViewTransition(async () => {
        // 旧画面已截取，此时再标记新页题图；从一篇点到另一篇时，两张图才不会重名
        image.style.viewTransitionName = ''
        root.dataset.morph = ''
        // 本次由画面过渡接管，跳过页面自带的淡入淡出，避免两套动画互相等待
        const skip = router.beforeResolve((next) => { next.meta.pageTransition = false })
        const swapped = new Promise<void>((resolve) => {
          nuxtApp.hooks.hookOnce('page:finish', () => resolve())
          setTimeout(resolve, 800)
        })
        await router.push(to)
        await swapped
        await nextTick()
        skip()
        window.scrollTo({ top: 0, behavior: 'instant' })
      })
      await transition.finished
    }
    catch {
      // 预取失败交回普通跳转，由详情页给出错误状态
      if (router.currentRoute.value.path !== to.path) await router.push(to)
    }
    finally {
      image.style.viewTransitionName = ''
      delete root.dataset.morph
      delete router.currentRoute.value.meta.pageTransition
      indicator.finish()
      morphBusy = false
    }
  }
}
