/**
 * The bootstrap screen's wiring: learn the gateway origin once, then leave.
 *
 * Everything the owner sees after `handOff` is the gateway's own document. This file is the
 * shell's entire UI, and it exists only because Capacitor's `server.url` is a build-time
 * constant while a gateway address is per-owner runtime state (see `network.mjs`).
 *
 * What it persists is the registry `web/src/lib/endpoints.ts` declares, in the shell's own
 * storage scope — which that module argues is the only scope that can hold it. See
 * `registry.mjs` for why this is a parity rail rather than an import.
 */

import './started.mjs'
import {
  COMPANION_ROUTE,
  companionUrl,
  GatewayUrlError,
  keepableOrigin,
  normalizeGatewayUrl,
  opensOutsideTheApp,
  outsideTheAppNotice,
  pairingTargetFromScan,
  publicOutsideNotice,
} from './network.mjs'
import { activeBaseUrl, forgetActiveGateway, readRegistry, rememberGateway } from './registry.mjs'
import { watchSafeAreaInsets } from './safeArea.mjs'

/** The remembered active gateway origin, or `''`. */
export function readStoredGateway(storage) {
  return activeBaseUrl(readRegistry(storage))
}

/** The platform the shell runs on, as Capacitor names it: `android`, `ios`, or `web` in a browser. */
export function platformOf(view) {
  try {
    return view?.Capacitor?.getPlatform?.() || 'web'
  } catch {
    return 'web'
  }
}

/** How long the shell waits for the keeper to say what it keeps before it goes on without it. */
export const KEEPER_WAIT_MS = 2000

/**
 * The native keeper of the owner's one public gateway (`native/android/OwnerGatewayPlugin.java`),
 * as this page reaches it, or `null` where there is none: iOS, a plain browser, and an Android
 * build without the plugin. `saved()` is the origin it keeps, or `''`, and brings the word the
 * keeper gives only to this page, whether this phone can keep a public origin at all (`keeps()`),
 * the host of the page the keeper last stopped (`refused()`), and where a redirect of this page's
 * own connect last went outside the app (`sent()`: a host the phone was asked to open, or a scheme
 * with its colon for another app), each told once, and dropped once another page shows in the app or
 * this page connects again, or `''`, with the site of this page's connect they came after (`from()`,
 * read by `keptFor`), or `''`;
 * `confirm(origin)` hands that word back, shows the phone's own
 * dialog naming the host, keeps the origin on a yes, and is true only when the keeper answers that
 * it kept exactly that origin. A keeper that fails answers `''` and `false`: a broken bridge admits
 * nothing.
 */
export function ownerGatewayOf(view) {
  const cap = view?.Capacitor
  try {
    if (typeof cap?.nativePromise !== 'function' || !cap.isPluginAvailable?.('OwnerGateway')) {
      return null
    }
  } catch {
    return null
  }
  let ask = ''
  let keeps = false
  let refused = ''
  let sent = ''
  let from = ''
  return {
    async saved() {
      try {
        const answer = await cap.nativePromise('OwnerGateway', 'saved', {})
        ask = typeof answer?.ask === 'string' ? answer.ask : ''
        keeps = answer?.keeps === true
        refused = typeof answer?.refused === 'string' ? answer.refused : ''
        sent = typeof answer?.sent === 'string' ? answer.sent : ''
        from = typeof answer?.from === 'string' ? answer.from : ''
        return typeof answer?.origin === 'string' ? answer.origin : ''
      } catch {
        return ''
      }
    },
    keeps: () => keeps,
    refused: () => refused,
    sent: () => sent,
    from: () => from,
    async confirm(origin) {
      try {
        const answer = await cap.nativePromise('OwnerGateway', 'confirm', { origin, ask })
        return answer?.confirmed === true && answer?.origin === origin
      } catch {
        return false
      }
    },
  }
}

/**
 * `raw`'s origin as the URL parser gives it, or `''` where it reads none or only an opaque one. A
 * try, not `URL.canParse`, which a WebView before 120 lacks.
 */
function originOf(raw) {
  try {
    const origin = new URL(raw).origin
    return origin === 'null' ? '' : origin
  } catch {
    return ''
  }
}

/** `raw`'s host name as the URL parser gives it, or `raw` itself where it reads none. */
function hostOf(raw) {
  try {
    return new URL(raw).hostname || raw
  } catch {
    return raw
  }
}

/**
 * Whether what the keeper last stopped or sent came after a connect to `remembered`: its site `from`
 * (`ownerGatewayOf`) is at `remembered`'s origin. True too where the keeper named no site, or either
 * cannot be read, so the shell sets a record aside only for a gateway saved since it.
 */
function keptFor(from, remembered) {
  const site = originOf(from)
  const saved = originOf(remembered)
  return !site || !saved || site === saved
}

/** `promise`'s answer, or `fallback` if it has none after `ms`. */
function within(promise, ms, fallback) {
  let timer
  const late = new Promise((resolve) => (timer = setTimeout(() => resolve(fallback), ms)))
  return Promise.race([promise, late]).finally(() => clearTimeout(timer))
}

/**
 * What a connect answers when the app on this platform would open the gateway outside itself
 * (`network.mjs`, `opensOutsideTheApp`): the gateway is remembered, but the WebView is not
 * handed off. The shell says why first, and goes only when the owner chooses to.
 */
function outside(gatewayUrl, target, keeps) {
  return { ok: false, code: 'OPENS_OUTSIDE', message: outsideTheAppNotice(gatewayUrl, { keeps }), gatewayUrl, target }
}

/**
 * The confirm a gateway Android opens outside the app needs first where the phone *keeps* a public
 * host and could keep this one (`keepableOrigin`): a Tailscale name, or a public name a private glob
 * catches. `null` where none can keep it in the app.
 */
function confirmFirst(origin, platform, { owner, keeper, keeps }) {
  if (!keeps || !opensOutsideTheApp(origin, platform, { owner, keeper }) || !keepableOrigin(origin)) return null
  const host = new URL(origin).host
  return new GatewayUrlError(
    'NEEDS_CONFIRM',
    `The app opens ${host} only once you confirm it is your own PersonalClaw.`,
    { origin },
  )
}

/**
 * What a connect answers for a public gateway the owner has not confirmed: nothing is
 * remembered or opened, and the caller asks (`start`), or offers the browser where it cannot.
 */
function unconfirmed(err, target) {
  return { ok: false, code: err.code, message: err.message, gatewayUrl: err.origin, target }
}

/** What the shell says when the owner answers no at the confirm. */
function declinedNotice(origin) {
  const host = new URL(origin).host
  return `${host} was not added, and nothing was saved. Press Connect to be asked again.`
}

/**
 * Navigate the WebView to the served companion. `replace`, not `assign`: the bootstrap must not
 * sit in the history stack, or Android's back gesture out of the companion lands on it.
 */
export function handOff(location, url) {
  location.replace(url)
}

/**
 * Connect to `raw`, recording it as the active endpoint on success. Returns the error message on
 * failure so the caller can render it; throws nothing a UI has to unwrap. `owner` is the public
 * origin the owner confirmed (`ownerGatewayOf`), the only public one it admits; `keeper` is whether
 * the phone has the keeper, which decides what Android keeps in the app, and `keeps` whether the
 * keeper can keep a public host at all, which a gateway Android would open outside the app is then
 * asked about as one.
 */
export function connect({ raw, storage, location, platform = 'web', owner = '', keeper = false, keeps = false }) {
  try {
    const origin = normalizeGatewayUrl(raw, { owner })
    // The URL is computed before anything is persisted: an address that cannot produce a
    // companion URL must not leave a row behind.
    const target = companionUrl(origin, { owner })
    const ask = confirmFirst(origin, platform, { owner, keeper, keeps })
    if (ask) return unconfirmed(ask, target)
    rememberGateway(storage, { baseUrl: origin })
    if (opensOutsideTheApp(origin, platform, { owner, keeper })) return outside(origin, target, keeps)
    handOff(location, target)
    return { ok: true, gatewayUrl: origin }
  } catch (err) {
    if (err instanceof GatewayUrlError && err.code === 'NEEDS_CONFIRM') {
      return unconfirmed(err, `${err.origin}/${COMPANION_ROUTE}`)
    }
    if (err instanceof GatewayUrlError) return { ok: false, code: err.code, message: err.message }
    throw err
  }
}

/**
 * Redeem a scanned pairing QR: record the origin the QR resolved to, then hand the WebView to the
 * gateway's own `/pair` page so the exchange — and its `Set-Cookie` — happens in the jar the
 * companion will read from.
 *
 * The shell deliberately does not call `POST /api/devices/pair/complete` itself. That route
 * answers with an httponly cookie, so a native redemption would hold a session the WebView could
 * not use, and would be a second device-session contract beside the one on `main`.
 */
export function connectFromScan({ scanned, storage, location, platform = 'web', owner = '', keeper = false, keeps = false }) {
  try {
    const { gatewayUrl, target } = pairingTargetFromScan(scanned, { owner })
    const ask = confirmFirst(gatewayUrl, platform, { owner, keeper, keeps })
    if (ask) return unconfirmed(ask, target)
    rememberGateway(storage, { baseUrl: gatewayUrl })
    if (opensOutsideTheApp(gatewayUrl, platform, { owner, keeper })) return outside(gatewayUrl, target, keeps)
    handOff(location, target)
    return { ok: true, gatewayUrl }
  } catch (err) {
    if (err instanceof GatewayUrlError && err.code === 'NEEDS_CONFIRM') {
      return unconfirmed(err, err.target)
    }
    if (err instanceof GatewayUrlError) return { ok: false, code: err.code, message: err.message }
    throw err
  }
}

/**
 * Wire the document. Idempotent enough to call once from an inline module script.
 *
 * Where the phone has a keeper (`ownerGatewayOf`), it is asked once which public origin it keeps:
 * that one origin is the only public gateway this launch admits. The form is wired first, and
 * nothing connects, remembered or pressed, until the keeper answers or `keeperWait` passes, after
 * which the shell goes on as if it kept nothing. With no keeper, nothing awaits, and the wiring is
 * done when this returns.
 */
export async function start({ doc, view, storage, location, keeperWait = KEEPER_WAIT_MS }) {
  const shell = doc.getElementById('shell')
  if (shell) watchSafeAreaInsets(doc, view, shell)

  const form = doc.getElementById('connect')
  const field = doc.getElementById('gateway')
  const status = doc.getElementById('status')
  const away = doc.getElementById('open-outside')
  const platform = platformOf(view)
  const keeper = ownerGatewayOf(view)
  const hasKeeper = Boolean(keeper)
  let owner = ''
  let keepsPublic = false
  let stopped = ''
  let went = ''
  let from = ''
  const known = keeper
    ? within(keeper.saved(), keeperWait, '').then((origin) => {
        owner = origin
        keepsPublic = keeper.keeps()
        stopped = keeper.refused()
        went = keeper.sent()
        from = keeper.from()
      })
    : null

  const fail = (message) => {
    if (status) {
      status.textContent = message
      status.hidden = false
    }
  }

  // A gateway this platform opens outside the app is never handed off unasked: the shell says
  // why, and the WebView goes only on the owner's Open in browser.
  let pending = ''
  const offer = (result) => {
    fail(result.message)
    pending = result.target
    if (away) away.hidden = false
  }
  away?.addEventListener?.('click', () => {
    if (pending) handOff(location, pending)
  })
  // A public gateway the owner has not confirmed: the keeper's own dialog asks, naming the host,
  // and only a yes keeps it and opens it. With no keeper the shell offers the browser instead,
  // as for any gateway it opens outside itself.
  const ask = async (result) => {
    if (!keepsPublic) return offer({ ...result, message: publicOutsideNotice(result.gatewayUrl) })
    if (!(await keeper.confirm(result.gatewayUrl))) return fail(declinedNotice(result.gatewayUrl))
    owner = result.gatewayUrl
    const again = connect({ raw: owner, storage, location, platform, owner, keeper: hasKeeper, keeps: keepsPublic })
    if (!again.ok) fail(again.message)
  }
  const answer = (result) => {
    if (result.code === 'OPENS_OUTSIDE') return offer(result)
    if (result.code === 'NEEDS_CONFIRM') return ask(result)
    return fail(result.message)
  }

  form?.addEventListener?.('submit', async (event) => {
    event.preventDefault?.()
    if (status) status.hidden = true
    if (away) away.hidden = true
    pending = ''
    if (known) await known
    const result = connect({ raw: field?.value, storage, location, platform, owner, keeper: hasKeeper, keeps: keepsPublic })
    if (!result.ok) await answer(result)
  })

  if (known) await known
  const remembered = readStoredGateway(storage)
  if (remembered) {
    if (field) field.value = remembered
    const told = keptFor(from, remembered)
    if (stopped && told) {
      // The keeper stopped a page and came back here: a gateway whose page does that by itself
      // would bounce the owner between the two at every start, so Connect goes back to it.
      const host = hostOf(remembered)
      return fail(
        `PersonalClaw stopped a page at ${stopped} that it does not open in the app, so it did not ` +
          `open ${host} again. Press Connect to try again.`,
      )
    }
    if (went && told) {
      const host = hostOf(remembered)
      if (went.endsWith(':')) {
        return fail(
          `Last time ${host} sent PersonalClaw to an address for another app, so it did not open ${host} ` +
            `again. Press Connect to try again.`,
        )
      }
      const keepable = keepsPublic && Boolean(keepableOrigin(`https://${went}`))
      const next = keepable
        ? `If ${went} is your own gateway, enter its https address here; otherwise press Connect to try again.`
        : 'Press Connect to try again.'
      return fail(
        `Last time ${host} sent PersonalClaw to ${went}, outside the app, so it did not open ${host} again. ` +
          `A sign-in there does not sign the app in. ${next}`,
      )
    }
    const result = connect({ raw: remembered, storage, location, platform, owner, keeper: hasKeeper, keeps: keepsPublic })
    if (result.ok) return
    if (result.code === 'OPENS_OUTSIDE') {
      offer(result)
    } else if (result.code === 'NEEDS_CONFIRM') {
      // A public gateway the keeper no longer holds stays remembered, and no dialog opens that
      // the owner did not ask for: Connect asks.
      if (keepsPublic) fail(`${result.message} Press Connect to confirm it.`)
      else offer({ ...result, message: publicOutsideNotice(result.gatewayUrl) })
    } else {
      // A remembered address that no longer validates (the shell's allowed hosts changed under
      // it, say) must not wedge the app on a blank screen — drop the row and ask again.
      forgetActiveGateway(storage)
      fail(result.message)
    }
  }
}

/**
 * Start the shell in the page `view` (the window). A failure is written to the console by `log`,
 * never left as an unhandled rejection.
 */
export function run(view, log = console.error) {
  return Promise.resolve()
    .then(() => start({ doc: view.document, view, storage: view.localStorage, location: view.location }))
    .catch((err) => log('PersonalClaw could not start its connect page:', err))
}

// Only in a real document; importing this module from a test must not touch anything.
if (typeof document !== 'undefined' && typeof window !== 'undefined') run(window)
