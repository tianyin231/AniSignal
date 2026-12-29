import test from 'node:test'
import assert from 'node:assert/strict'
import { galleryCells } from '../app/utils/gallery.ts'
import { parseRegisteredSpan, productSteps } from '../app/utils/product-utils.ts'
import { sameHeadline } from '../app/utils/text.ts'

/** 每行 6 等分：任意张数累加后都应恰好填满整行。 */
function fillsRows(cells: string[], prefix: RegExp) {
  let used = 0
  for (const cell of cells) {
    const span = Number(cell.match(prefix)![1])
    if (used + span > 6) return false
    used = (used + span) % 6
  }
  return used === 0
}

test('正文配图在手机与桌面都不留空格', () => {
  for (let count = 1; count <= 20; count++) {
    const cells = galleryCells(count)
    assert.equal(cells.length, count)
    assert.ok(fillsRows(cells, /(?:^| )col-span-(\d)/), `手机 ${count} 张`)
    assert.ok(fillsRows(cells.map(cell => cell.replace(/^col-span-(\d)(?!.*sm:col-span)/, 'sm:col-span-$1')), /sm:col-span-(\d)/), `桌面 ${count} 张`)
  }
  assert.deepEqual(galleryCells(0), [])
})

test('登记日期识别手填写法，只写月份时按整月计', () => {
  const month = parseRegisteredSpan('2026 年 6 月')!
  assert.equal(new Date(month.start).toISOString(), '2026-05-31T16:00:00.000Z')
  assert.equal(new Date(month.end).toISOString(), '2026-06-30T16:00:00.000Z')
  const range = parseRegisteredSpan('2026-08-01 至 2026-08-10')!
  assert.equal((range.end - range.start) / 86_400_000, 10)
  assert.equal(parseRegisteredSpan('待官方公布'), null)
  assert.equal(parseRegisteredSpan('2026-13-01'), null)
})

test('商品进度只陈述日期先后，没有开箱时停在尚未到来', () => {
  const now = Date.now()
  const day = (offset: number) => new Date(now + offset * 86_400_000).toISOString().slice(0, 10)
  const brief = { archived: false, unboxing_accounts: 0, unboxing_from: null, unboxing_to: null, unboxing_note: '尚无开箱分享', quality_accounts: 0, quality_latest: null, official_text: '', official_registered: true }
  const steps = productSteps({ presale_at: day(-90), balance_window: `${day(-3)} 至 ${day(3)}`, original_ship_at: day(60), ship_note: ' ', brief }, now)
  assert.deepEqual(steps.map(step => [step.key, step.state]), [['presale', 'past'], ['balance', 'now'], ['ship', 'next'], ['unboxing', 'next']])
  assert.equal(steps[0]!.text, day(-90).replaceAll('-', '/'))
  assert.equal(steps[2]!.note, undefined)
  const arrived = productSteps({ presale_at: null, balance_window: null, original_ship_at: '另行通知', ship_note: null, brief: { ...brief, unboxing_accounts: 2, unboxing_from: `${day(-5)}T04:00:00` } }, now)
  assert.deepEqual(arrived.map(step => step.state), ['unknown', 'past'])
})

test('结论与标题是否同一句话：忽略作品名、标点与空白', () => {
  assert.ok(sameHeadline('《鸣潮》3.1 版本前瞻特别节目预告', '3.1版本 前瞻特别节目预告。'))
  assert.ok(!sameHeadline('3.1 版本前瞻特别节目预告，延期至周六', '3.1 版本前瞻特别节目预告'))
  assert.ok(!sameHeadline('', ''))
})
