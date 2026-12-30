import { test } from 'node:test'
import assert from 'node:assert/strict'
import { outcome } from '../runtime/examples.mjs'

// P29: either verified blocker settles "can it ship"; missing evidence (denial, contradiction, timeout) settles nothing.
const P = true, B = false, M = undefined
const no = /cannot ship today\. Fewer than/, closed = /cannot ship today\. No pickup slots/, yes = /^This order can ship today\.$/
const rows = {
  ship: [[P, P, yes], [P, B, closed], [P, M], [B, P, no], [B, B, no], [B, M, no], [M, P], [M, B, closed], [M, M]],
  report: [[P, P, /At least 3 units.*slot is open/], [P, B, /At least 3 units.*No pickup slots/], [P, M],
    [B, P, /Fewer than 3 units.*slot is open/], [B, B, /Fewer than 3 units.*No pickup slots/], [B, M], [M, P], [M, B], [M, M]],
}

for (const [commission, quantity] of [['ship', 3], ['report', 3], ['ship', 2]]) {
  for (const [a, b, expected] of rows[commission]) {
    test(`${commission} ${quantity} units with stock ${a} and pickup ${b}`, () => {
      const text = outcome({ example: 'order', quantity, commission, workers: { a: { finding: a }, b: { finding: b } } })
      if (!expected) return assert.equal(text, undefined)
      assert.match(text, expected)
      if (expected === no) assert.match(text, new RegExp('Fewer than ' + quantity + ' units'))
    })
  }
}

test('a missing worker is missing evidence', () => {
  assert.match(outcome({ example: 'order', quantity: 3, workers: { a: { finding: false } } }), /Fewer than 3/)
  assert.equal(outcome({ example: 'order', quantity: 3, commission: 'report', workers: { a: { finding: false } } }), undefined)
})
