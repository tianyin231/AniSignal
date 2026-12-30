/** 用户开启后优先直连原图。图床在浏览器侧不可用时，改用本站提供的同一张备用图。 */
export type WallpaperStatus = 'off' | 'loading' | 'on' | 'failed'

const STORAGE_KEY = 'anisignal-wallpaper'
const API_TIMEOUT_MS = 6_000
const IMAGE_TIMEOUT_MS = 10_000

// 插件恢复与顶栏按钮共享同一次客户端请求。
let pending: AbortController | undefined

function loadImage(url: string, signal: AbortSignal): Promise<boolean> {
  return new Promise((resolve) => {
    const image = new Image()
    const timer = setTimeout(fail, IMAGE_TIMEOUT_MS)

    function finish(ok: boolean) {
      clearTimeout(timer)
      signal.removeEventListener('abort', fail)
      image.onload = image.onerror = null
      if (!ok) image.removeAttribute('src')
      resolve(ok)
    }

    function fail() { finish(false) }

    signal.addEventListener('abort', fail, { once: true })
    image.onload = () => finish(true)
    image.onerror = fail
    image.referrerPolicy = 'no-referrer'
    image.src = url
  })
}

export function useWallpaper() {
  const status = useState<WallpaperStatus>('wallpaper-status', () => 'off')
  const src = useState<string>('wallpaper-src', () => '')

  async function apply() {
    pending?.abort()
    const controller = new AbortController()
    pending = controller
    status.value = 'loading'
    src.value = ''
    const timer = setTimeout(() => controller.abort(), API_TIMEOUT_MS)
    try {
      const { url, fallback_url } = await $fetch<{ url: string, fallback_url?: string }>(
        '/api/wallpaper', { signal: controller.signal, retry: 0 },
      )
      clearTimeout(timer)
      for (const candidate of [url, fallback_url]) {
        if (!candidate || controller.signal.aborted) break
        if (await loadImage(candidate, controller.signal)) {
          // 保留签发时的原始地址，站内图片不能换成浏览器补全的绝对地址。
          if (pending === controller) src.value = candidate
          break
        }
      }
    } catch { /* 接口不可用时保留默认背景。 */ }
    finally {
      clearTimeout(timer)
      if (pending === controller) {
        pending = undefined
        status.value = src.value ? 'on' : 'failed'
      }
    }
  }

  function persist(value: string) {
    try {
      localStorage.setItem(STORAGE_KEY, value)
    } catch { /* 隐私模式等场景下不可写，忽略 */ }
  }

  function enable() {
    if (status.value === 'loading') return
    persist('1')
    void apply()
  }

  function disable() {
    pending?.abort()
    pending = undefined
    persist('0')
    status.value = 'off'
    src.value = ''
  }

  /** 页面加载时恢复用户上次的选择（由 client 插件调用一次）。 */
  function restore() {
    try {
      if (localStorage.getItem(STORAGE_KEY) === '1') void apply()
    } catch { /* 无法读取时视为未开启 */ }
  }

  return { status, src, enable, disable, restore }
}
