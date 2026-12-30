/**
 * 随机壁纸背景：
 * - 优先直连图床原图，浏览器侧不可达时自动降级到同响应里的站内日/夜风景图，并记住短暂冷却避免反复干等；
 * - 同会话内通过 sessionStorage 记住当前壁纸，刷新页面保持一致且可走浏览器缓存；
 * - 支持主动“换一张”，以及挂载后 <img> 二次加载失败自动降级或退出壁纸模式。
 */
export type WallpaperStatus = 'off' | 'loading' | 'on' | 'failed'

interface WallpaperInfo {
  url: string
  fallback_url?: string
  download_url?: string
}

interface SavedWallpaper {
  src: string
  downloadUrl: string
  fallbackUrl: string
}

const STORAGE_KEY = 'anisignal-wallpaper'
const SESSION_KEY = 'anisignal-wallpaper-session'
const REMOTE_FAIL_KEY = 'anisignal-wallpaper-remote-fail-until'
const API_TIMEOUT_MS = 5_000
const IMAGE_TIMEOUT_MS = 5_000
const REMOTE_COOLDOWN_MS = 180_000
const FRESH_COOLDOWN_MS = 60_000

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

function localDownloadHref(url: string) {
  return `/api/wallpaper/download?url=${encodeURIComponent(url)}`
}

function readSession(): SavedWallpaper | null {
  try {
    const raw = sessionStorage.getItem(SESSION_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw)
    if (typeof parsed?.src === 'string' && parsed.src) {
      return {
        src: parsed.src,
        downloadUrl: typeof parsed.downloadUrl === 'string' && parsed.downloadUrl ? parsed.downloadUrl : localDownloadHref(parsed.src),
        fallbackUrl: typeof parsed.fallbackUrl === 'string' ? parsed.fallbackUrl : '',
      }
    }
  } catch { /* ignore */ }
  return null
}

function writeSession(saved: SavedWallpaper | null) {
  try {
    if (saved) sessionStorage.setItem(SESSION_KEY, JSON.stringify(saved))
    else sessionStorage.removeItem(SESSION_KEY)
  } catch { /* ignore */ }
}

function remoteFailUntil(): number {
  try {
    return Number(sessionStorage.getItem(REMOTE_FAIL_KEY) || 0) || 0
  } catch {
    return 0
  }
}

function markRemoteFailed(ms: number) {
  try {
    if (ms > 0) sessionStorage.setItem(REMOTE_FAIL_KEY, String(Date.now() + ms))
    else sessionStorage.removeItem(REMOTE_FAIL_KEY)
  } catch { /* ignore */ }
}

function detectTheme(): 'light' | 'dark' {
  if (typeof document === 'undefined') return 'light'
  return document.documentElement.classList.contains('dark') ? 'dark' : 'light'
}

function detectOrientation(): 'portrait' | 'landscape' {
  if (typeof window === 'undefined') return 'landscape'
  return window.innerHeight > window.innerWidth ? 'portrait' : 'landscape'
}

export function useWallpaper() {
  const status = useState<WallpaperStatus>('wallpaper-status', () => 'off')
  const src = useState<string>('wallpaper-src', () => '')
  const downloadUrl = useState<string>('wallpaper-download-url', () => '')
  const fallbackUrl = useState<string>('wallpaper-fallback-url', () => '')
  const switching = useState<boolean>('wallpaper-switching', () => false)

  function commit(nextSrc: string, nextDownload: string, nextFallback: string) {
    src.value = nextSrc
    downloadUrl.value = nextDownload
    fallbackUrl.value = nextFallback
    status.value = 'on'
    writeSession({ src: nextSrc, downloadUrl: nextDownload, fallbackUrl: nextFallback })
  }

  async function apply(options: { fresh?: boolean; keepCurrent?: boolean } = {}): Promise<boolean> {
    const { fresh = false, keepCurrent = false } = options
    pending?.abort()
    const controller = new AbortController()
    pending = controller
    if (keepCurrent && status.value === 'on' && src.value) {
      switching.value = true
    } else {
      status.value = 'loading'
      src.value = ''
      downloadUrl.value = ''
      fallbackUrl.value = ''
    }

    const failUntil = remoteFailUntil()
    const remainingCooldown = failUntil - Date.now()
    const skipRemote = fresh
      ? remainingCooldown > (REMOTE_COOLDOWN_MS - FRESH_COOLDOWN_MS)
      : remainingCooldown > 0

    const timer = setTimeout(() => controller.abort(), API_TIMEOUT_MS)
    let loaded = false
    try {
      const query: Record<string, string> = {
        theme: detectTheme(),
        orientation: detectOrientation(),
      }
      if (fresh) query.fresh = '1'
      if (skipRemote) query.local_only = '1'
      if (fresh && src.value) query.exclude = src.value

      const info = await $fetch<WallpaperInfo>('/api/wallpaper', {
        query,
        signal: controller.signal,
        retry: 0,
      })
      clearTimeout(timer)

      const candidates: Array<{ url: string; download: string; isRemote: boolean }> = []
      if (info.url) {
        candidates.push({
          url: info.url,
          download: info.download_url || localDownloadHref(info.url),
          isRemote: info.url.startsWith('https://'),
        })
      }
      if (info.fallback_url && info.fallback_url !== info.url) {
        candidates.push({
          url: info.fallback_url,
          download: localDownloadHref(info.fallback_url),
          isRemote: false,
        })
      }

      let remoteFailed = false
      for (const candidate of candidates) {
        if (controller.signal.aborted) break
        if (await loadImage(candidate.url, controller.signal)) {
          if (pending === controller) {
            if (candidate.isRemote) markRemoteFailed(0)
            else if (remoteFailed) markRemoteFailed(REMOTE_COOLDOWN_MS)
            commit(candidate.url, candidate.download, info.fallback_url || (candidate.isRemote ? '' : candidate.url))
            loaded = true
          }
          break
        }
        if (candidate.isRemote) remoteFailed = true
      }
      if (!loaded && remoteFailed) markRemoteFailed(REMOTE_COOLDOWN_MS)
    } catch { /* 接口不可用时保留默认或当前背景。 */ }
    finally {
      clearTimeout(timer)
      if (pending === controller) {
        pending = undefined
        switching.value = false
        if (!loaded && !(keepCurrent && src.value)) {
          status.value = src.value ? 'on' : 'failed'
        }
      }
    }
    return loaded
  }

  function persist(value: string) {
    try { localStorage.setItem(STORAGE_KEY, value) } catch { /* 隐私模式忽略 */ }
  }

  function enable() {
    if (status.value === 'loading') return
    persist('1')
    void apply()
  }

  async function next(): Promise<boolean> {
    if (status.value === 'loading' || switching.value) return false
    persist('1')
    return apply({ fresh: true, keepCurrent: status.value === 'on' })
  }

  function disable() {
    pending?.abort()
    pending = undefined
    switching.value = false
    persist('0')
    writeSession(null)
    status.value = 'off'
    src.value = ''
    downloadUrl.value = ''
    fallbackUrl.value = ''
  }

  /** 底层 <img> 二次渲染失效时立即切站内兜底图，避免卡片透明悬空在空白底上。 */
  function handleRenderError() {
    if (status.value !== 'on') return
    if (fallbackUrl.value && src.value !== fallbackUrl.value) {
      markRemoteFailed(REMOTE_COOLDOWN_MS)
      commit(fallbackUrl.value, localDownloadHref(fallbackUrl.value), fallbackUrl.value)
      return
    }
    writeSession(null)
    src.value = ''
    downloadUrl.value = ''
    fallbackUrl.value = ''
    status.value = 'failed'
  }

  /** 页面加载时恢复用户上次的选择（同会话优先复用原壁纸，由 client 插件调用一次）。 */
  function restore() {
    try {
      if (localStorage.getItem(STORAGE_KEY) !== '1') return
    } catch {
      return
    }
    const saved = readSession()
    if (!saved) {
      void apply()
      return
    }
    pending?.abort()
    const controller = new AbortController()
    pending = controller
    status.value = 'loading'
    void loadImage(saved.src, controller.signal).then((ok) => {
      if (pending !== controller) return
      pending = undefined
      if (ok) {
        commit(saved.src, saved.downloadUrl, saved.fallbackUrl)
      } else {
        writeSession(null)
        void apply()
      }
    })
  }

  return { status, src, downloadUrl, switching, enable, disable, next, restore, handleRenderError }
}
