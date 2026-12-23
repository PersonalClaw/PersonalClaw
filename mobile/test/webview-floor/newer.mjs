/**
 * Every JavaScript and web API that node has and that no Android System WebView at or below the
 * shell's floor has: its path, and the first `webview_android` version MDN's browser-compat-data
 * 8.1.13 gives it (`Infinity`: no Android WebView has it). The floor is `android.minWebViewVersion`
 * in `capacitor.config.json`, 80. `removeNewer.mjs` deletes each one node lets it, before the
 * shell's suites run (`Symbol.dispose` and `Symbol.asyncDispose` cannot be deleted), and
 * `webviewFloor.test.mjs` refuses a shell field of the same name as one of these.
 *
 * A path starts at `globalThis`, or at `TypedArray`, the prototype every typed array class shares,
 * which has no global name ({@link ownerOf}). Made from node 24's globals, their statics and
 * prototypes, and Intl's classes one level in: a newer node may add an API this list lacks, which
 * the static name check in `webviewFloor.test.mjs` still refuses in the shell.
 */
export const NEWER = Object.freeze([
  ['AbortSignal.abort', 93], ['AbortSignal.any', 116], ['AbortSignal.prototype.reason', 98],
  ['AbortSignal.prototype.throwIfAborted', 100], ['AbortSignal.timeout', 124], ['AggregateError', 85],
  ['Array.fromAsync', 121], ['Array.prototype.at', 92], ['Array.prototype.findLast', 97],
  ['Array.prototype.findLastIndex', 97], ['Array.prototype.toReversed', 110],
  ['Array.prototype.toSorted', 110], ['Array.prototype.toSpliced', 110], ['Array.prototype.with', 110],
  ['ArrayBuffer.prototype.detached', 114], ['ArrayBuffer.prototype.maxByteLength', 111],
  ['ArrayBuffer.prototype.resizable', 111], ['ArrayBuffer.prototype.resize', 111],
  ['ArrayBuffer.prototype.transfer', 114], ['ArrayBuffer.prototype.transferToFixedLength', 114],
  ['AsyncDisposableStack', 134], ['Atomics', 89], ['Blob.prototype.bytes', 144],
  ['Crypto.prototype.randomUUID', 92], ['DataView.prototype.getFloat16', 135],
  ['DataView.prototype.setFloat16', 135], ['DisposableStack', 134], ['Error.isError', 134],
  ['FinalizationRegistry', 84], ['Float16Array', 135], ['Headers.prototype.getSetCookie', 113],
  ['Intl.DisplayNames', 81], ['Intl.DurationFormat', 129],
  ['Intl.Locale.prototype.firstDayOfWeek', 128], ['Intl.Locale.prototype.getCalendars', 130],
  ['Intl.Locale.prototype.getCollations', 130], ['Intl.Locale.prototype.getHourCycles', 130],
  ['Intl.Locale.prototype.getNumberingSystems', 130], ['Intl.Locale.prototype.getTextInfo', 130],
  ['Intl.Locale.prototype.getTimeZones', 130], ['Intl.Locale.prototype.getWeekInfo', 130],
  ['Intl.NumberFormat.prototype.formatRange', 106],
  ['Intl.NumberFormat.prototype.formatRangeToParts', 106],
  ['Intl.PluralRules.prototype.selectRange', 106], ['Intl.Segmenter', 87],
  ['Intl.supportedValuesOf', 99], ['Iterator.from', 122], ['Iterator.prototype.drop', 122],
  ['Iterator.prototype.every', 122], ['Iterator.prototype.filter', 122],
  ['Iterator.prototype.find', 122], ['Iterator.prototype.flatMap', 122],
  ['Iterator.prototype.forEach', 122], ['Iterator.prototype.map', 122],
  ['Iterator.prototype.reduce', 122], ['Iterator.prototype.some', 122],
  ['Iterator.prototype.take', 122], ['Iterator.prototype.toArray', 122], ['JSON.isRawJSON', 114],
  ['JSON.rawJSON', 114], ['Map.groupBy', 117], ['Math.f16round', 135], ['Object.groupBy', 117],
  ['Object.hasOwn', 93], ['PerformanceResourceTiming.prototype.deliveryType', 117],
  ['PerformanceResourceTiming.prototype.responseStatus', 109], ['Promise.any', 85],
  ['Promise.try', 128], ['Promise.withResolvers', 119], ['ReadableByteStreamController', 89],
  ['ReadableStream.from', Infinity], ['ReadableStream.prototype.values', 124],
  ['ReadableStreamBYOBReader', 89], ['ReadableStreamBYOBRequest', 89], ['RegExp.escape', 136],
  ['RegExp.prototype.hasIndices', 90], ['RegExp.prototype.unicodeSets', 112],
  ['Request.prototype.body', 105], ['Request.prototype.bytes', 132], ['Request.prototype.duplex', 131],
  ['Request.prototype.formData', Infinity], ['Request.prototype.isReloadNavigation', 150],
  ['Response.json', 105], ['Response.prototype.bytes', 132], ['Response.prototype.formData', Infinity],
  ['Set.prototype.difference', 122], ['Set.prototype.intersection', 122],
  ['Set.prototype.isDisjointFrom', 122], ['Set.prototype.isSubsetOf', 122],
  ['Set.prototype.isSupersetOf', 122], ['Set.prototype.symmetricDifference', 122],
  ['Set.prototype.union', 122], ['SharedArrayBuffer', Infinity], ['String.prototype.at', 92],
  ['String.prototype.isWellFormed', 111], ['String.prototype.replaceAll', 85],
  ['String.prototype.toWellFormed', 111], ['structuredClone', 98],
  ['SubtleCrypto.prototype.decapsulateBits', 155], ['SubtleCrypto.prototype.decapsulateKey', 155],
  ['SubtleCrypto.prototype.encapsulateBits', 155], ['SubtleCrypto.prototype.encapsulateKey', 155],
  ['SubtleCrypto.prototype.getPublicKey', 155], ['SubtleCrypto.supports', 155],
  ['SuppressedError', 134], ['Symbol.asyncDispose', 127], ['Symbol.dispose', 125],
  ['TypedArray.prototype.at', 92], ['TypedArray.prototype.findLast', 97],
  ['TypedArray.prototype.findLastIndex', 97], ['TypedArray.prototype.toReversed', 110],
  ['TypedArray.prototype.toSorted', 110], ['TypedArray.prototype.with', 110], ['URL.canParse', 120],
  ['URL.parse', 126], ['URLPattern', 95], ['URLSearchParams.prototype.size', 113], ['WeakRef', 84],
  ['WritableStream.prototype.close', 81], ['WritableStreamDefaultController.prototype.signal', 98],
])

/**
 * The object the parts of a path before its last lead to: `globalThis` for none, else from the
 * path's root, or `undefined` where one is missing.
 */
export function ownerOf(parts) {
  if (parts.length === 0) return globalThis
  const [root, ...rest] = parts
  let owner = root === 'TypedArray' ? Object.getPrototypeOf(Int8Array) : globalThis[root]
  for (const part of rest) owner = owner == null ? undefined : owner[part]
  return owner
}
