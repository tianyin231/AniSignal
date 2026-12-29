/**
 * 正文配图的铺排：任意张数都铺满整行，末尾不留空格。
 * 手机两列、桌面三列（内部按 6 等分），余数由前几张放大吸收。
 */
export function galleryCells(count: number): string[] {
  return Array.from({ length: count }, (_, index) => {
    const phone = count % 2 && index === 0 ? 'col-span-6 aspect-[16/9]' : 'col-span-3 aspect-[16/10]'
    if (count === 1) return 'col-span-6 aspect-[16/9]'
    if (count === 4) return `${phone} sm:col-span-3 sm:aspect-[16/10]`
    const rest = count % 3
    if (rest === 1 && index === 0) return `${phone} sm:col-span-6 sm:aspect-[21/9]`
    if (rest === 2 && index < 2) return `${phone} sm:col-span-3 sm:aspect-[16/10]`
    return `${phone} sm:col-span-2 sm:aspect-[16/10]`
  })
}
