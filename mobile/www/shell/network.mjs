/**
 * The one place that knows WHERE the companion lives and WHICH hosts the shell may reach.
 *
 * This module is the shell's whole reason to exist. The companion UI is **served** by the
 * gateway at `#/companion` (`web/src/app/App.tsx`) — the shell does not contain a copy of it,
 * a re-implementation of it, or a build of it. It computes one URL and hands the WebView to
 * it. If a future change makes this file import anything out of `web/`, the shell has stopped
 * being a wrapper and become a fork.
 *
 * **Why the gateway URL is runtime state and not a build constant.** Capacitor's canonical
 * "wrap a remote site" recipe is `server.url` in `capacitor.config.json`, which is baked at
 * build time. Every PersonalClaw gateway lives at a different private address, so a baked URL
 * would mean one store build per user. The shell instead ships a tiny local bootstrap screen
 * whose only job is to learn the gateway origin once, remember it, and navigate away to it.
 *
 * **Why `allowNavigation` is a private-network rail and not `*`.** Capacitor keeps in-WebView
 * navigation to hosts on `server.allowNavigation` and kicks everything else to the system
 * browser. The companion is a LAN/tailnet surface, so the default list is exactly the private
 * ranges plus MagicDNS — a shell that cannot be steered onto a public phishing origin by a
 * link in rendered content. `capacitor.config.json` must carry every pattern below (asserted
 * by `tests/test_mobile_shell.py`). A public gateway is never on that list: on Android the owner
 * confirms one exact https host, which the app's keeper (`native/android/OwnerGatewayPlugin.java`)
 * keeps in the app, and on iOS a public gateway opens in the browser.
 */

/** The SPA hash route the gateway serves the companion at. Not a copy of it — a pointer. */
export const COMPANION_ROUTE = '#/companion'

/** The gateway's device-pairing page (`GET /pair`, `handlers/devices.py:pair_page`). */
export const PAIR_ROUTE = '/pair'

/**
 * Hostnames the shell may navigate to, as Capacitor `allowNavigation` globs (`*` = any run of
 * characters). RFC1918 is spelled out one `172.x` octet at a time because a glob cannot say
 * "16 through 31", and `172.*` would hand the shell most of a public /8.
 *
 * Tailscale is covered by `*.ts.net` (MagicDNS) rather than its 100.64/10 CGNAT range, for
 * the same reason: `100.*` would also match the public 100.0–100.63 space.
 *
 * Written out one literal at a time rather than generated with a loop, so that
 * `tests/test_mobile_shell.py` can compare this list against `capacitor.config.json` with a
 * dumb line scan — the Python suite parses this file, it does not execute node (the convention
 * `tests/test_desktop_seam.py` set). A generated list would need the rail to re-implement the
 * generator, which is how the two sides would come to disagree while both looking right.
 */
export const PRIVATE_HOST_PATTERNS = Object.freeze([
  'localhost',
  '127.0.0.1',
  '*.local',
  '10.*',
  '192.168.*',
  '172.16.*',
  '172.17.*',
  '172.18.*',
  '172.19.*',
  '172.20.*',
  '172.21.*',
  '172.22.*',
  '172.23.*',
  '172.24.*',
  '172.25.*',
  '172.26.*',
  '172.27.*',
  '172.28.*',
  '172.29.*',
  '172.30.*',
  '172.31.*',
  '*.ts.net',
])

/**
 * The hosts Android keeps in the app: the patterns above Android can also make origin rules of
 * (`mobile/scripts/androidOriginRules.mjs`, which writes Android's copy of the navigation list
 * at each `cap copy`). Android's WebView takes a wildcard only as a leading `*.`, so the private
 * IP ranges are not among them: on Android, a gateway reached by its IP address opens in the
 * browser, outside the app, and the shell says so before it goes (`boot.mjs`). A `.local` name
 * over https stays in the app. No Tailscale name is on the list: Funnel serves any tailnet's machine
 * names to the public internet with a valid certificate, and Chromium's `*.` matches at any depth,
 * so `*.ts.net` would hand Capacitor's bridge to anyone's page (the hook leaves it out of Android's
 * list). The owner can still confirm one Tailscale name as the one public host the app keeps
 * ({@link keepableOrigin}). Written out as literals for the same dumb line scan.
 *
 * Capacitor matches these label for label ({@link matchesHostMask}), not as the globs above:
 * `*.local` is `name.local` and no deeper.
 */
export const ANDROID_IN_APP_PATTERNS = Object.freeze([
  'localhost',
  '127.0.0.1',
  '*.local',
])

/** Schemes a gateway can be reached over. */
const ALLOWED_PROTOCOLS = Object.freeze(['http:', 'https:'])

/**
 * The one public gateway the owner may add, by the host name it is served at: two or more labels
 * of letters, digits and inner hyphens, the last starting with a letter. So no IP address (its last
 * label is a number, or it is bracketed), no wildcard, no trailing dot and no single-label name.
 * The URL parser has already lowercased the host and turned any non-ASCII name into its `xn--`
 * form, which is the form the confirm step shows, so a look-alike name shows as one.
 * `native/android/OwnerGatewayRules.java` re-checks every origin the keeper keeps against this
 * same pattern (`test/ownerGatewayRules.test.mjs` holds the two equal).
 */
export const PUBLIC_NAME =
  /^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$/

/** A rejection the bootstrap UI can turn into a sentence, rather than a bare `Error`. */
export class GatewayUrlError extends Error {
  /**
   * `origin` is set only on `NEEDS_CONFIRM`: the public origin the owner is asked about. `target`
   * is where a confirmed scan goes (its `/pair` link), when a scan raised it.
   */
  constructor(code, message, { origin = '', target = '' } = {}) {
    super(message)
    this.name = 'GatewayUrlError'
    this.code = code
    this.origin = origin
    this.target = target
  }
}

/** The host name of `origin`, as the URL parser gives it, or `''` where it reads none. */
function hostnameOf(origin) {
  try {
    return new URL(origin).hostname
  } catch {
    return ''
  }
}

/** Whether `host`, as the URL parser gives it, is an IP address. */
function isIpAddress(host) {
  return host.startsWith('[') || /^[0-9.]+$/.test(host)
}

/**
 * The origin of a public gateway at `url`, or a coded refusal saying what to enter instead. `text`
 * is what the owner typed, for the sentence.
 */
function publicOrigin(url, text) {
  const host = url.hostname
  if (url.username || url.password) {
    throw new GatewayUrlError(
      'PUBLIC_CREDENTIALS',
      `Enter ${host} without a user name or password: you sign in on your gateway's own page.`,
    )
  }
  if (isIpAddress(host)) {
    throw new GatewayUrlError(
      'PUBLIC_NEEDS_NAME',
      `${host} is a public IP address. The app reaches a public gateway only by its exact name ` +
        `over https, such as https://claw.example.com.`,
    )
  }
  if (!PUBLIC_NAME.test(host)) {
    throw new GatewayUrlError(
      'PUBLIC_NOT_EXACT',
      `${text} is not one exact host name. Enter your gateway's own address, such as ` +
        `https://claw.example.com.`,
    )
  }
  if (url.port === '0') {
    throw new GatewayUrlError(
      'PUBLIC_NOT_EXACT',
      `${host} cannot be reached at port 0. Enter its address with the port it is served at, or none.`,
    )
  }
  if (url.protocol !== 'https:') {
    throw new GatewayUrlError(
      'PUBLIC_NEEDS_HTTPS',
      `${host} is on the public internet, and the app reaches a public gateway only over https. ` +
        `Enter https://${host}.`,
    )
  }
  return url.origin
}

/**
 * Does `host` match one glob of the private-network rail (`*` = any run of characters, dots
 * included)? This is how the rail is read everywhere but Android's in-app list, which Capacitor
 * matches label for label instead ({@link matchesHostMask}).
 *
 * Anchored at both ends on purpose: an unanchored match would let
 * `evil.com/?x=192.168.1.1` style hostnames through on a substring hit.
 */
export function matchesHostPattern(host, pattern) {
  if (!host || !pattern) return false
  const escaped = String(pattern).replace(/[.+?^${}()|[\]\\]/g, '\\$&')
  const rx = new RegExp(`^${escaped.replace(/\*/g, '.*')}$`, 'i')
  return rx.test(String(host))
}

/** `text`'s labels last first, split as Java's `String.split("\\.")` splits: trailing empty ones dropped. */
function labelsLastFirst(text) {
  const labels = String(text).split('.')
  if (text !== '') while (labels.length && labels[labels.length - 1] === '') labels.pop()
  return labels.reverse()
}

/**
 * Does `host` match `mask` as Capacitor's Android `HostMask` matches its navigation list? Label for
 * label from the right, `*` standing for one label, case aside; a mask of more than one label
 * matches only a host of as many. `test/ownerGatewayRules.test.mjs` holds this to Capacitor's own.
 */
export function matchesHostMask(host, mask) {
  if (host == null || mask == null) return false
  const hostLabels = labelsLastFirst(host)
  const maskLabels = labelsLastFirst(mask)
  if (maskLabels.length > 1 && hostLabels.length !== maskLabels.length) return false
  for (let i = 0; i < Math.min(hostLabels.length, maskLabels.length); i++) {
    if (maskLabels[i] !== '*' && maskLabels[i].toUpperCase() !== hostLabels[i].toUpperCase()) return false
  }
  return true
}

/** Is `host` on the private-network rail? */
export function isPrivateGatewayHost(host) {
  return PRIVATE_HOST_PATTERNS.some((pattern) => matchesHostPattern(host, pattern))
}

/**
 * Whether the app on *platform* (Capacitor's `getPlatform()`: `android`, `ios` or `web`) opens
 * the gateway at *origin* outside itself, in the browser. On Android that is every gateway over
 * http, which the app's keeper sends to the browser, and over https any host Capacitor does not
 * keep ({@link ANDROID_IN_APP_PATTERNS}, label for label), unless the *keeper* is there and keeps
 * it: the *owner*'s confirmed public origin.
 * `OwnerGatewayRules.java` is the rule itself; `test/ownerGatewayRules.test.mjs` holds the two
 * equal.
 */
export function opensOutsideTheApp(origin, platform, { owner = '', keeper = false } = {}) {
  if (platform !== 'android') return false
  if (keeper && owner && origin === owner) return false
  let url
  try {
    url = new URL(origin)
  } catch {
    return false
  }
  if (url.protocol !== 'https:') return true
  return !ANDROID_IN_APP_PATTERNS.some((mask) => matchesHostMask(url.hostname, mask))
}

/**
 * Whether Capacitor's bridge reaches a page at *host* on Android: whether a WebView origin rule made
 * of {@link ANDROID_IN_APP_PATTERNS} matches it, a leading `*.` matching that name and every name
 * under it, as `OwnerGatewayRules.bridged` reads one.
 */
function bridgedOnAndroid(host) {
  return ANDROID_IN_APP_PATTERNS.some((pattern) =>
    pattern.startsWith('*.') ? host === pattern.slice(2) || host.endsWith(pattern.slice(1)) : host === pattern,
  )
}

/**
 * *origin* as the Android keeper could keep it, as the one public gateway the owner confirms, or
 * `''`: an https origin of a name {@link publicOrigin} accepts, at a host Capacitor's bridge does not
 * reach. That takes in a Tailscale name and a public name a private glob catches
 * (`10.example.com`), which Android opens in the app no other way, and never a `.local` name.
 * `OwnerGatewayRules.keptOf` is the keeper's own rule (`test/ownerGatewayRules.test.mjs` holds the
 * two equal).
 */
export function keepableOrigin(origin) {
  let url
  try {
    url = new URL(origin)
  } catch {
    return ''
  }
  if (url.protocol !== 'https:') return ''
  try {
    publicOrigin(url, String(origin))
  } catch {
    return ''
  }
  return bridgedOnAndroid(url.hostname) ? '' : url.origin
}

/**
 * What the shell says before it opens such a gateway outside the app, and what would keep it in the
 * app, only where something can: its https address, for a name the keeper could keep on a phone
 * that *keeps* a public host; else, on such a phone, an https name the gateway is served at, which
 * the owner confirms. No notice names an https `.local` or loopback address: the app trusts no
 * certificate such a name can get.
 */
export function outsideTheAppNotice(origin, { keeps = false } = {}) {
  const url = new URL(origin)
  const host = url.hostname
  const confirm = keeps
    ? ' To keep it in the app, enter an https name it is served at, such as its Tailscale name, and confirm it.'
    : ''
  if (url.protocol !== 'https:') {
    const https = keeps && keepableOrigin(`https://${host}`)
    return (
      `${host} is reached over http, and on Android the app opens a gateway over http in your ` +
      `browser, outside the app.` +
      (https ? ' If it has an https address, enter that to keep it in the app.' : confirm)
    )
  }
  if (isIpAddress(host)) {
    return (
      `${host} is an IP address, and on Android the app opens a gateway at an IP address in your ` +
      `browser, outside the app.${confirm}`
    )
  }
  return `${host} is not a name the app keeps inside it on Android, so it opens in your browser, outside the app.${confirm}`
}

/** What the shell says before it opens a public gateway in the browser, where it has no keeper. */
export function publicOutsideNotice(origin) {
  const host = new URL(origin).host
  return (
    `${host} is on the public internet, and this app cannot keep a public gateway inside it, so it ` +
    `opens ${host} in your browser.`
  )
}

/**
 * Turn whatever the owner typed or scanned into a gateway **origin**.
 *
 * Accepts a bare `host:port` (what someone reads off `personalclaw status`) as well as a full
 * URL, and throws a coded `GatewayUrlError` for everything it will not accept. Returns only
 * the origin: any path, query or fragment the input carried is dropped, because the shell —
 * not the input — decides which route to open.
 *
 * A public host is accepted only as the *owner* origin: the one public gateway the owner
 * confirmed on the phone, compared exactly (scheme, host and port, after the URL parser has
 * normalised them). Any other public https host throws `NEEDS_CONFIRM` carrying its origin, so the
 * shell can ask; one that could never be confirmed (http, an IP address, a wildcard) throws a
 * code whose sentence says what to enter instead.
 *
 * The owner's host, where a private glob also catches it (a Tailscale name), is reached over https
 * only, as the Android keeper loads it: typed with no scheme it means https, and over http it throws
 * `KEPT_HTTPS_ONLY`, because the keeper opens it over http nowhere, in the app or outside it.
 */
export function normalizeGatewayUrl(raw, { owner = '' } = {}) {
  const text = String(raw ?? '').trim()
  if (!text) throw new GatewayUrlError('EMPTY', 'Enter your gateway address.')

  // No scheme means someone typed `192.168.1.5:10000`. Default to http: rather than https:,
  // because a gateway on a private address is overwhelmingly plain HTTP.
  const schemed = /^[a-z][a-z0-9+.-]*:\/\//i.test(text)
  const candidate = schemed ? text : `http://${text}`

  let url
  try {
    url = new URL(candidate)
  } catch {
    throw new GatewayUrlError('BAD_URL', `${text} is not an address.`)
  }
  if (!ALLOWED_PROTOCOLS.includes(url.protocol)) {
    throw new GatewayUrlError('BAD_SCHEME', 'A gateway is reached over http or https.')
  }
  if (!url.hostname) throw new GatewayUrlError('BAD_URL', `${text} is not an address.`)
  if (isPrivateGatewayHost(url.hostname)) {
    if (owner && url.hostname === hostnameOf(owner)) {
      if (!schemed) url = new URL(`https://${text}`)
      if (url.protocol !== 'https:') {
        throw new GatewayUrlError(
          'KEPT_HTTPS_ONLY',
          `PersonalClaw opens ${url.hostname} only at ${owner}, the address you confirmed. Enter that ` +
            `address, or another https address to change it.`,
        )
      }
    }
    return url.origin
  }

  // A public host typed with no scheme means https, the only scheme a public gateway is reached
  // over: `claw.example.com` is not refused for an http nobody typed.
  if (!schemed) url = new URL(`https://${text}`)
  const origin = publicOrigin(url, text)
  if (owner && origin === owner) return origin
  throw new GatewayUrlError(
    'NEEDS_CONFIRM',
    `${url.host} is on the public internet. The app opens it only once you confirm it is your ` +
      `own PersonalClaw.`,
    { origin },
  )
}

/**
 * The served companion URL for a gateway — the single thing this shell wraps.
 */
export function companionUrl(rawGatewayUrl, options) {
  return `${normalizeGatewayUrl(rawGatewayUrl, options)}/${COMPANION_ROUTE}`
}

/**
 * Read a scanned pairing QR (`PairingQr` renders it; `pair/start` composes it) into somewhere to go.
 *
 * The payload is one URL — `<base>/pair?code=XXXX-XXXX` — and `base` is resolved server-side
 * precisely so the scanning phone gets the LAN address rather than the `127.0.0.1` a browser
 * would have composed. So a scan configures the gateway URL *and* delivers the code: the shell
 * never asks the owner to type an address it was just handed.
 *
 * The shell deliberately does NOT redeem the code itself. `POST /api/devices/pair/complete`
 * answers with a `Set-Cookie` (httponly, SameSite=Lax, `pc_token_{port}`), so the session must
 * land in the WebView's own cookie jar — which happens by letting the served `/pair` page do
 * the exchange inside that WebView. A shell that redeemed the code natively would hold a
 * session the WebView could not use, and would be a second device-session contract.
 */
export function pairingTargetFromScan(scanned, { owner = '' } = {}) {
  const text = String(scanned ?? '').trim()
  if (!text) throw new GatewayUrlError('EMPTY', 'Nothing was scanned.')

  let url
  try {
    url = new URL(text)
  } catch {
    throw new GatewayUrlError('BAD_URL', 'That QR code is not a pairing link.')
  }
  // A public gateway's own QR names its public address (`_pair_base_url` prefers it): asked about
  // like a typed one, once the link is known to be a pairing link, and with the code kept.
  let origin
  let unconfirmed = null
  try {
    origin = normalizeGatewayUrl(url.origin, { owner })
  } catch (err) {
    if (!(err instanceof GatewayUrlError) || err.code !== 'NEEDS_CONFIRM') throw err
    origin = err.origin
    unconfirmed = err
  }
  if (url.pathname.replace(/\/+$/, '') !== PAIR_ROUTE) {
    throw new GatewayUrlError('NOT_PAIRING', 'That QR code is not a pairing link.')
  }
  const code = (url.searchParams.get('code') ?? '').trim()
  if (!code) throw new GatewayUrlError('NO_CODE', 'That pairing link carries no code.')

  const target = `${origin}${PAIR_ROUTE}?code=${encodeURIComponent(code)}`
  if (unconfirmed) {
    throw new GatewayUrlError('NEEDS_CONFIRM', unconfirmed.message, { origin, target })
  }
  return { gatewayUrl: origin, target }
}
