/**
 * 管理端 toast：所有异步操作的可感知反馈（成功/失败 + 时间戳）。
 * 底层复用全站 vue-sonner（AppToaster），保留既有 ok / err / info 调用方式。
 */

export interface AdminToast {
  id: number
  type: 'ok' | 'err' | 'info'
  text: string
  at: string
}

let seq = 0

export function useAdminToast() {
  const toasts = useState<AdminToast[]>('admin-toasts', () => [])
  const appToast = useAppToast()

  function push(type: AdminToast['type'], text: string, duration = 4000) {
    const id = ++seq
    const at = appToast.nowStamp()
    toasts.value.push({ id, type, text, at })
    if (toasts.value.length > 5) toasts.value.shift()
    setTimeout(() => {
      toasts.value = toasts.value.filter(t => t.id !== id)
    }, duration)

    if (type === 'ok') appToast.ok(text, { description: at, duration })
    else if (type === 'err') appToast.err(text, { description: at, duration })
    else appToast.info(text, { description: at, duration })
  }

  return {
    toasts,
    ok: (text: string) => push('ok', text),
    err: (text: string) => push('err', text, 6000),
    info: (text: string) => push('info', text),
  }
}
