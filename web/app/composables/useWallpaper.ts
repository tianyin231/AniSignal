/**
 * 随机壁纸背景：与浅色/深色主题同级的用户偏好（localStorage 持久化）。
 * 显示走图床 CDN 直连（用户侧实测 4MB/s+，远快于经本站转发），服务器只负责
 * 解析地址与签发；下载走 /api/wallpaper/download（服务端只转发签发过的地址），
 * 保证下载的就是当前展示那张。失败回退默认极光背景。
 */

export type WallpaperStatus = 'off' | 'loading' | 'on' | 'failed'

const STORAGE_KEY = 'anisignal-wallpaper'
const API_TIMEOUT_MS = 20_000
const IMAGE_TIMEOUT_MS = 25_000

// 插件恢复与顶栏按钮共享同一次客户端请求。
let cancelLoad: (() => void) | undefined

export function useWallpaper() {
  const status = useState<WallpaperStatus>('wallpaper-status', () => 'off')
  // 当前展示的图床直连地址（同时用于下载链接）
  const src = useState<string>('wallpaper-src', () => '')

  function apply() {
    cancelLoad?.()
    status.value = 'loading'
    src.value = ''
    const controller = new AbortController()
    const probe = new Image()
    let timer = setTimeout(() => finish(false), API_TIMEOUT_MS)
    function finish(success: boolean) {
      if (controller.signal.aborted) return
      clearTimeout(timer)
      probe.onload = probe.onerror = null
      controller.abort()
      cancelLoad = undefined
      if (success) src.value = probe.src
      else probe.removeAttribute('src')
      status.value = success ? 'on' : 'failed'
    }
    cancelLoad = () => finish(false)
    $fetch<{ url?: string }>('/api/wallpaper', { signal: controller.signal, retry: 0 })
      .then(({ url }) => {
        if (controller.signal.aborted) return
        if (!url) return finish(false)
        clearTimeout(timer)
        timer = setTimeout(() => finish(false), IMAGE_TIMEOUT_MS)
        probe.onload = () => finish(true)
        probe.onerror = () => finish(false)
        probe.referrerPolicy = 'no-referrer'
        probe.src = url
      })
      .catch(() => finish(false))
  }

  function persist(value: string) {
    try {
      localStorage.setItem(STORAGE_KEY, value)
    } catch { /* 隐私模式等场景下不可写，忽略 */ }
  }

  function enable() {
    if (status.value === 'loading') return
    persist('1')
    apply()
  }

  function disable() {
    cancelLoad?.()
    persist('0')
    status.value = 'off'
    src.value = ''
  }

  /** 页面加载时恢复用户上次的选择（由 client 插件调用一次）。 */
  function restore() {
    try {
      if (localStorage.getItem(STORAGE_KEY) === '1') apply()
    } catch { /* 无法读取时视为未开启 */ }
  }

  return { status, src, enable, disable, restore }
}
