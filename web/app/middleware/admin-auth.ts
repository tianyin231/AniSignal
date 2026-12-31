import type { AuthUser } from '~/composables/useAuth'

/**
 * /admin 路由守卫：支持 HttpOnly 管理员会话 Cookie 或已绑定的站点管理员账号会话。
 */
export default defineNuxtRouteMiddleware(async (to) => {
  if (to.path === '/admin/login') return
  const { token, checkSession } = useAdminApi()
  if (import.meta.server) {
    // 服务端 SSR 读取 HttpOnly 管理会话 Cookie；同时保留旧 cookie 名称以兼容仅起 Nuxt 的烟雾检查
    if (useCookie('anisignal_admin_session').value || useCookie('anisignal_admin_token').value) {
      token.value = true
      return
    }
  } else if (token.value) {
    return
  }

  const { user, loaded, fetchMe } = useAuth()
  if (import.meta.server) {
    const cookieHeader = useRequestHeaders(['cookie'])
    if (cookieHeader.cookie) {
      try {
        const config = useRuntimeConfig()
        const res = await $fetch<{ user: AuthUser | null }>('/api/auth/session', {
          baseURL: config.apiSsrBase,
          headers: cookieHeader,
        })
        user.value = res.user
        loaded.value = true
      } catch {
        user.value = null
      }
    }
  } else if (!loaded.value) {
    await fetchMe()
  }

  if (user.value?.is_admin) return
  if (import.meta.client && await checkSession()) return
  return navigateTo('/admin/login', { replace: true })
})
