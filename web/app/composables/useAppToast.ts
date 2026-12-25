import { toast } from 'vue-sonner'

export interface ToastOptions {
  description?: string
  duration?: number
}

function nowStamp(): string {
  return new Date().toLocaleTimeString('zh-CN', { hour12: false })
}

/**
 * 全站统一轻提示（基于 vue-sonner，支持堆叠展开、悬停暂停与手势滑走）。
 * 公开页、账号中心与管理看板共用同一个挂载于 app.vue 的 AppToaster。
 */
export function useAppToast() {
  const ok = (text: string, options?: ToastOptions) => {
    if (!import.meta.client) return
    return toast.success(text, {
      description: options?.description,
      duration: options?.duration ?? 3200,
    })
  }

  const err = (text: string, options?: ToastOptions) => {
    if (!import.meta.client) return
    return toast.error(text, {
      description: options?.description,
      duration: options?.duration ?? 5500,
    })
  }

  const info = (text: string, options?: ToastOptions) => {
    if (!import.meta.client) return
    return toast.info(text, {
      description: options?.description,
      duration: options?.duration ?? 3600,
    })
  }

  return {
    ok,
    err,
    info,
    dismiss: (id?: string | number) => (import.meta.client ? toast.dismiss(id) : undefined),
    nowStamp,
  }
}
