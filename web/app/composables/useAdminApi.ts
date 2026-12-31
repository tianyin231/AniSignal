/**
 * Admin API 客户端：使用服务端可撤销的 HttpOnly 管理会话 Cookie 或已绑定的站点管理员账号会话，
 * 不在浏览器 JS Cookie 中持久化静态管理员 Token；401 时自动清理并回登录页。
 */
export function useAdminApi() {
  const token = useState<boolean>('admin_session_active', () => false)
  const legacyToken = useCookie('anisignal_admin_token')
  const config = useRuntimeConfig()
  const ssrHeaders = import.meta.server ? useRequestHeaders(['cookie']) : undefined
  const { user, fetchMe } = useAuth()

  // SSR 直连 FastAPI；浏览器走同源（Nitro 运行时中间件代理 /api/admin/**）
  const baseURL = import.meta.server ? config.apiSsrBase : config.public.apiBase
  const api = $fetch.create({
    baseURL,
    onRequest({ options }) {
      const headers = new Headers(options.headers)
      if (ssrHeaders?.cookie && !headers.has('cookie')) {
        headers.set('cookie', ssrHeaders.cookie)
      }
      options.headers = headers
    },
    onResponseError({ response }) {
      if (response.status === 401) {
        token.value = false
        legacyToken.value = null
        if (user.value?.is_admin) {
          user.value = { ...user.value, is_admin: false }
        }
        if (import.meta.client && !window.location.pathname.startsWith('/admin/login')) {
          navigateTo('/admin/login')
        }
      }
    },
  })

  async function checkSession(): Promise<boolean> {
    try {
      const res = await $fetch<{ authenticated: boolean, mode: string | null }>('/api/admin/session', {
        baseURL,
        headers: ssrHeaders?.cookie ? { cookie: ssrHeaders.cookie } : undefined,
      })
      token.value = res.authenticated && res.mode === 'session'
      return res.authenticated
    } catch {
      token.value = false
      return false
    }
  }

  async function login(candidate: string, bindCurrentUser = false): Promise<boolean> {
    if (bindCurrentUser) {
      try {
        await $fetch('/api/admin/users/bind-self', {
          method: 'POST',
          baseURL,
          headers: { 'X-Admin-Token': candidate },
        })
        await fetchMe()
        token.value = false
        legacyToken.value = null
        return true
      } catch {
        // 绑定未成功时回退签发 HttpOnly 管理会话
      }
    }
    try {
      await $fetch('/api/admin/session', {
        method: 'POST',
        baseURL,
        headers: { 'X-Admin-Token': candidate },
      })
      token.value = true
      legacyToken.value = null
      return true
    } catch {
      return false
    }
  }

  async function logout() {
    token.value = false
    legacyToken.value = null
    try {
      await $fetch('/api/admin/session', { method: 'DELETE', baseURL })
    } catch {
      // 网络失败时仍保持本地退出状态
    }
  }

  return { api, token, checkSession, login, logout }
}
