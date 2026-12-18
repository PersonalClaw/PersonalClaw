/**
 * Run by `webviewFloor.test.mjs` beside the shell's suites, under the same `--import` of
 * `removeNewer.mjs`: it shows that run really had the newer APIs gone.
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import { NEWER, ownerOf } from './newer.mjs'

const REMOVED = Symbol.for('personalclaw.webviewFloor.removed')

test('this run has every API newer than the WebView floor that node had deleted', () => {
  const removed = globalThis[REMOVED]
  assert.ok(Array.isArray(removed), 'removeNewer.mjs ran before this file, through --import')
  assert.ok(removed.length >= 90,
    `only ${removed.length} of ${NEWER.length} were deleted, too few for the run to show much`)
  for (const name of ['URL.canParse', 'URL.parse', 'Array.prototype.at', 'Object.hasOwn',
    'String.prototype.replaceAll', 'structuredClone', 'Promise.any', 'TypedArray.prototype.at',
    'Intl.NumberFormat.prototype.formatRange']) {
    assert.ok(removed.includes(name), `${name} is among the deleted`)
  }
  for (const path of removed) {
    const parts = path.split('.')
    const key = parts.pop()
    assert.equal(ownerOf(parts)[key], undefined, `${path} reads as missing, as on WebView 80`)
  }
  assert.equal(new Uint8Array(1).at, undefined, 'a typed array reads `at` through the prototype they share')
})
