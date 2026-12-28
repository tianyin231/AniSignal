import type { RouterConfig } from '@nuxt/schema'

// 只有页内锚点平滑滚动；换页直接回到顶部，避免新页面先从旧位置滑一段。
export default { scrollBehaviorType: 'smooth' } satisfies RouterConfig
