/**
 * 信号台统一弹簧物理参数（用于 motion-v layoutId 滑块与页签指示器）。
 * 克制、干脆、不拖泥带水；外层 app.vue 的 MotionConfig 会自动遵循 prefers-reduced-motion。
 */
export const SPRING_PILL = {
  type: 'spring',
  stiffness: 420,
  damping: 32,
  mass: 0.75,
} as const
