import type { ComputedRef, Ref } from 'vue'

/**
 * 保留动态 key 异步请求上一次的非空结果：
 * 1. 切换时间范围、分区或页签时不再瞬间变 undefined 导致白屏/高度塌陷闪跳；
 * 2. 让 NumFlow 等数字组件保持挂载，真正从旧值平滑滚动到新值。
 */
export function useKeepPrevious<T>(source: Ref<T | null | undefined>): ComputedRef<T | undefined> {
  const kept = shallowRef<T | undefined>(source.value ?? undefined)
  watch(source, (val) => {
    if (val != null) kept.value = val
  })
  return computed(() => source.value ?? kept.value)
}
