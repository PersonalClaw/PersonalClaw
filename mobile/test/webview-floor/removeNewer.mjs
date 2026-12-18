/**
 * Loaded with `node --import` by `webviewFloor.test.mjs`, so the shell's own suites run on a
 * node with every API in `NEWER` deleted: nothing the shell needs may be newer than its
 * WebView floor. The paths actually deleted are kept, frozen, on `globalThis[REMOVED]` for
 * `gone.mjs` to check.
 */
import { NEWER, ownerOf } from './newer.mjs'

export const REMOVED = Symbol.for('personalclaw.webviewFloor.removed')

/**
 * Node builds some globals (`fetch`, `Request`, `WebSocket` and others) the first time they are
 * read, with code that calls APIs on the list; every one is read here, and every owner found,
 * before anything is deleted, so node's own code loads whole and only the suites see the gaps.
 */
for (const [name, descriptor] of Object.entries(Object.getOwnPropertyDescriptors(globalThis))) {
  if (typeof descriptor.get !== 'function' || name === 'localStorage' || name === 'sessionStorage') continue
  try {
    void globalThis[name]
  } catch {
    continue
  }
}

const found = []
for (const [path] of NEWER) {
  const parts = path.split('.')
  const key = parts.pop()
  const owner = ownerOf(parts)
  if (owner != null && Object.prototype.hasOwnProperty.call(owner, key)) found.push([path, owner, key])
}

const removed = []
for (const [path, owner, key] of found) {
  if (Reflect.deleteProperty(owner, key) && !Object.prototype.hasOwnProperty.call(owner, key)) {
    removed.push(path)
  }
}
globalThis[REMOVED] = Object.freeze(removed)
