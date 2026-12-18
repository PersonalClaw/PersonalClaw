import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

import {
  connect,
  connectFromScan,
  ownerGatewayOf,
  platformOf,
  readStoredGateway,
  run,
  start,
} from '../www/shell/boot.mjs'
import { ENDPOINT_FIELDS, REGISTRY_STORAGE_KEY } from '../www/shell/registry.mjs'

function fakeStorage(initial = {}) {
  const map = new Map(Object.entries(initial))
  return {
    map,
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, v),
    removeItem: (k) => map.delete(k),
  }
}

function fakeLocation() {
  const replaced = []
  return { replaced, replace: (url) => replaced.push(url) }
}

const stored = (storage) => JSON.parse(storage.map.get(REGISTRY_STORAGE_KEY))

test('connecting hands the WebView to the served companion', () => {
  const storage = fakeStorage()
  const location = fakeLocation()
  const result = connect({ raw: '192.168.1.10:10000', storage, location })

  assert.deepEqual(result, { ok: true, gatewayUrl: 'http://192.168.1.10:10000' })
  assert.deepEqual(location.replaced, ['http://192.168.1.10:10000/#/companion'])
})

test('the connect writes the registry endpoints.ts declares, under ITS key', () => {
  // The anti-second-contract assertion. A bespoke `personalclaw.gatewayUrl` would pass every
  // other test in this file and still be the thing endpoints.ts exists to prevent.
  const storage = fakeStorage()
  connect({ raw: '192.168.1.10:10000', storage, location: fakeLocation() })

  assert.deepEqual([...storage.map.keys()], [REGISTRY_STORAGE_KEY])
  const registry = stored(storage)
  assert.deepEqual(Object.keys(registry).sort(), ['active', 'endpoints'])
  assert.equal(registry.endpoints.length, 1)

  const row = registry.endpoints[0]
  assert.deepEqual(Object.keys(row).sort(), [...ENDPOINT_FIELDS].sort())
  assert.equal(registry.active, row.id)
  assert.match(row.id, /^ep_[a-z0-9]{12}$/)
  assert.equal(row.base_url, 'http://192.168.1.10:10000')
  assert.equal(row.kind, 'remote', 'a phone never owns a gateway`s lifecycle')
  assert.equal(row.device_session_ref, '')
})

test('the registry holds no credential — only a URL, a label and ids', () => {
  const storage = fakeStorage()
  connect({ raw: '10.0.0.4:10000', storage, location: fakeLocation() })
  const serialized = storage.map.get(REGISTRY_STORAGE_KEY)
  // The device session is an httponly `Set-Cookie` from `pair/complete`, so it lives in the
  // WebView cookie jar and is invisible to this script. Nothing token-shaped can be here.
  for (const smell of ['token', 'secret', 'cookie', 'pc_token', 'password']) {
    assert.ok(!serialized.toLowerCase().includes(smell), `${smell} must not be persisted`)
  }
})

test('a rejected address navigates NOWHERE and leaves no row', () => {
  const storage = fakeStorage()
  const location = fakeLocation()
  const result = connect({ raw: 'http://companion.example.com', storage, location })

  assert.equal(result.ok, false)
  assert.equal(result.code, 'PUBLIC_NEEDS_HTTPS')
  assert.match(result.message, /only over https\. Enter https:\/\/companion\.example\.com\./)
  assert.deepEqual(location.replaced, [], 'a refused gateway must not be navigated to')
  assert.equal(storage.map.size, 0)
})

test('relaunching the same gateway reuses its row rather than accumulating one per launch', () => {
  const storage = fakeStorage()
  connect({ raw: '192.168.1.10:10000', storage, location: fakeLocation() })
  const first = stored(storage).endpoints[0].id

  connect({ raw: 'http://192.168.1.10:10000/#/settings', storage, location: fakeLocation() })
  const registry = stored(storage)

  assert.equal(registry.endpoints.length, 1)
  assert.equal(registry.endpoints[0].id, first, 'the id is minted once at pair time, not per launch')
})

test('a scan sends the WebView to the gateway`s own /pair page, not to a native redemption', () => {
  const storage = fakeStorage()
  const location = fakeLocation()
  const result = connectFromScan({
    scanned: 'http://192.168.1.10:10000/pair?code=ABCD-2345',
    storage,
    location,
  })

  assert.deepEqual(result, { ok: true, gatewayUrl: 'http://192.168.1.10:10000' })
  assert.deepEqual(location.replaced, ['http://192.168.1.10:10000/pair?code=ABCD-2345'])
  assert.equal(stored(storage).endpoints[0].base_url, 'http://192.168.1.10:10000')
})

test('storage that throws costs the shortcut, not the session', () => {
  const hostile = {
    getItem() {
      throw new Error('storage denied')
    },
    setItem() {
      throw new Error('storage denied')
    },
    removeItem() {
      throw new Error('storage denied')
    },
  }
  assert.equal(readStoredGateway(hostile), '')

  const location = fakeLocation()
  // Still connects: the address was usable this launch even though it cannot be remembered.
  assert.equal(connect({ raw: '10.0.0.4:10000', storage: hostile, location }).ok, true)
  assert.deepEqual(location.replaced, ['http://10.0.0.4:10000/#/companion'])
})

// ── start(): the second-launch path ────────────────────────────────────────

function fakeDoc(elements = {}) {
  const listeners = new Map()
  const nodes = {
    shell: { style: {} },
    connect: {
      addEventListener: (event, handler) => listeners.set(event, handler),
    },
    gateway: { value: '' },
    status: { textContent: '', hidden: true },
    ...elements,
  }
  return { doc: { documentElement: {}, getElementById: (id) => nodes[id] ?? null }, nodes, listeners }
}

const view = { getComputedStyle: () => ({ getPropertyValue: () => '0px' }), addEventListener() {} }

/** A registry naming one active endpoint at `baseUrl`. */
function registryFor(baseUrl) {
  return {
    [REGISTRY_STORAGE_KEY]: JSON.stringify({
      active: 'ep_aaaaaaaaaaaa',
      endpoints: [
        {
          id: 'ep_aaaaaaaaaaaa',
          label: 'Studio',
          base_url: baseUrl,
          kind: 'remote',
          device_session_ref: '',
        },
      ],
    }),
  }
}

test('a remembered gateway goes straight through to the companion', () => {
  const { doc, nodes } = fakeDoc()
  const storage = fakeStorage(registryFor('http://192.168.1.10:10000'))
  const location = fakeLocation()

  start({ doc, view, storage, location })

  assert.deepEqual(location.replaced, ['http://192.168.1.10:10000/#/companion'])
  assert.equal(nodes.gateway.value, 'http://192.168.1.10:10000')
})

test('a remembered gateway that no longer validates is dropped, not left wedging the app', () => {
  const { doc, nodes } = fakeDoc()
  const storage = fakeStorage(registryFor('http://companion.example.com'))
  const location = fakeLocation()

  start({ doc, view, storage, location })

  assert.deepEqual(location.replaced, [])
  assert.deepEqual(stored(storage).endpoints, [], 'the stale row must be dropped')
  assert.equal(nodes.status.hidden, false)
  assert.match(nodes.status.textContent, /only over https/)
})

test('with nothing remembered the form drives the connect', () => {
  const { doc, nodes, listeners } = fakeDoc()
  const storage = fakeStorage()
  const location = fakeLocation()

  start({ doc, view, storage, location })
  assert.deepEqual(location.replaced, [], 'nothing remembered means nothing to navigate to yet')

  nodes.gateway.value = 'my-box.local:10000'
  let defaultPrevented = false
  listeners.get('submit')({ preventDefault: () => (defaultPrevented = true) })

  assert.ok(defaultPrevented, 'a form submit that reloads the shell loses the input')
  assert.deepEqual(location.replaced, ['http://my-box.local:10000/#/companion'])
})

test('safe areas are applied to the shell element during start', () => {
  const { doc, nodes } = fakeDoc()
  const insetView = {
    getComputedStyle: () => ({ getPropertyValue: (name) => (name === '--pc-safe-top' ? '47px' : '0px') }),
    addEventListener() {},
  }
  start({ doc, view: insetView, storage: fakeStorage(), location: fakeLocation() })
  assert.equal(nodes.shell.style.paddingTop, '47px')
})

// ── Android: a gateway the app opens outside itself ────────────────────────

const android = { ...view, Capacitor: { getPlatform: () => 'android' } }

test('on Android, an http gateway at an IP address is remembered but not handed off unasked', () => {
  const storage = fakeStorage()
  const location = fakeLocation()
  const result = connect({ raw: '192.168.1.10:10000', storage, location, platform: 'android' })

  assert.equal(result.ok, false)
  assert.equal(result.code, 'OPENS_OUTSIDE')
  assert.match(result.message, /^192\.168\.1\.10 is reached over http.*outside the app\.$/)
  assert.equal(result.target, 'http://192.168.1.10:10000/#/companion')
  assert.deepEqual(location.replaced, [], 'no silent hand-off')
  assert.equal(stored(storage).endpoints[0].base_url, 'http://192.168.1.10:10000')
})

test('on Android, a .local name over https goes straight through, and on iOS an IP does', () => {
  for (const [raw, platform] of [['https://my-box.local', 'android'], ['https://localhost:8443', 'android'],
    ['192.168.1.10:10000', 'ios'], ['my-box.local:10000', 'ios']]) {
    const location = fakeLocation()
    assert.equal(connect({ raw, storage: fakeStorage(), location, platform, keeper: true }).ok, true,
      `${raw} on ${platform}`)
    assert.equal(location.replaced.length, 1)
  }
})

// closest: on Android, a .local name over https goes straight through, and on iOS an IP does; not extended because
//   that table expects a hand-off, and these names open outside the app with a notice instead
test('on Android, a name the app would not keep says so first, naming no IP address', () => {
  // A .local name deeper than name.local, which Capacitor's label-for-label match leaves out, and
  // any Tailscale name, which anyone can publish with Funnel, so the app keeps none.
  for (const [raw, keeper, keeps] of [['https://box.home.local', true, false], ['https://box.home.local', true, true],
    ['https://box.tail1.ts.net', true, false], ['https://tail1.ts.net', true, false], ['https://box.tail1.ts.net', false, false]]) {
    const location = fakeLocation()
    const result = connect({ raw, storage: fakeStorage(), location, platform: 'android', keeper, keeps })
    assert.equal(result.code, 'OPENS_OUTSIDE', raw)
    assert.match(result.message, /is not a name the app keeps inside it on Android/, raw)
    assert.deepEqual(location.replaced, [], `${raw}: no silent hand-off`)
  }
})

// closest: on Android, an http gateway at an IP address is remembered but not handed off unasked; not extended because
//   that reads one IP address's sentence, and this a table of names whose sentence depends on the keeper
test('on Android, a .local or Tailscale name over http asks first, and says what keeps it in the app where something can', () => {
  for (const [raw, keeps, tail] of [
    ['my-box.local:10000', false, /outside the app\.$/],
    ['my-box.local:10000', true, / To keep it in the app, enter an https name it is served at, such as its Tailscale name, and confirm it\.$/],
    ['http://box.tail1.ts.net', true, / If it has an https address, enter that to keep it in the app\.$/],
    ['http://box.tail1.ts.net', false, /outside the app\.$/],
  ]) {
    const location = fakeLocation()
    const result = connect({ raw, storage: fakeStorage(), location, platform: 'android', keeper: keeps, keeps })
    assert.equal(result.code, 'OPENS_OUTSIDE', raw)
    assert.match(result.message, /is reached over http/, raw)
    assert.match(result.message, tail, `${raw}, keeps ${keeps}`)
    assert.deepEqual(location.replaced, [], `${raw}: no silent hand-off`)
  }
})

const TAILNET = 'https://box.tail1.ts.net'
const KEPT_HTTPS = 'PersonalClaw opens box.tail1.ts.net only at https://box.tail1.ts.net, the address you confirmed. ' +
  'Enter that address, or another https address to change it.'

// closest: a rejected address navigates NOWHERE and leaves no row; not extended because that
//   refuses an address outright, and this holds a name for the owner's confirm, then opens it
test('on Android, a Tailscale name or a public name a private glob catches is asked about first where the phone keeps one', () => {
  for (const raw of [TAILNET, 'https://tail1.ts.net:8443/x', 'https://10.example.com']) {
    const storage = fakeStorage()
    const location = fakeLocation()
    const result = connect({ raw, storage, location, platform: 'android', keeper: true, keeps: true })
    const url = new URL(raw)
    assert.equal(result.code, 'NEEDS_CONFIRM', raw)
    assert.equal(result.gatewayUrl, url.origin, raw)
    assert.equal(result.target, `${url.origin}/#/companion`, raw)
    assert.equal(result.message, `The app opens ${url.host} only once you confirm it is your own PersonalClaw.`, raw)
    assert.deepEqual(location.replaced, [], `${raw}: nothing opened before the confirm`)
    assert.equal(storage.map.has(REGISTRY_STORAGE_KEY), false, `${raw}: no row before the confirm`)
  }
  const confirmed = fakeLocation()
  assert.equal(connect({ raw: TAILNET, storage: fakeStorage(), location: confirmed, platform: 'android', keeper: true,
    keeps: true, owner: TAILNET }).ok, true, 'the confirmed name opens in the app')
  assert.deepEqual(confirmed.replaced, [`${TAILNET}/#/companion`])
  const bare = fakeLocation()
  assert.equal(connect({ raw: 'box.tail1.ts.net', storage: fakeStorage(), location: bare, platform: 'android', keeper: true,
    keeps: true, owner: TAILNET }).ok, true, 'the confirmed name typed bare means its https address')
  assert.deepEqual(bare.replaced, [`${TAILNET}/#/companion`])
  const overHttp = { storage: fakeStorage(), location: fakeLocation() }
  const refused = connect({ raw: 'http://box.tail1.ts.net', ...overHttp, platform: 'android', keeper: true, keeps: true,
    owner: TAILNET })
  assert.equal(refused.code, 'KEPT_HTTPS_ONLY', 'over http it opens nowhere: the keeper loads the confirmed name over https only')
  assert.equal(refused.message, KEPT_HTTPS)
  assert.deepEqual(overHttp.location.replaced, [], 'nothing opened, in the app or outside it')
  assert.equal(overHttp.storage.map.has(REGISTRY_STORAGE_KEY), false, 'nothing remembered')
  assert.equal(connect({ raw: TAILNET, storage: fakeStorage(), location: fakeLocation(), platform: 'ios', keeps: true }).ok,
    true, 'iOS keeps it in the app as before')
})

// closest: on Android, a scanned pairing link at an IP address asks first too; not extended because
//   that one opens outside the app, and this waits for a confirm: one name would hold two outcomes
test('on Android, a scanned pairing link at a Tailscale name is asked about first, and keeps its code', () => {
  const storage = fakeStorage()
  const location = fakeLocation()
  const result = connectFromScan({ scanned: `${TAILNET}/pair?code=ABCD-EFGH`, storage, location, platform: 'android',
    keeper: true, keeps: true })
  assert.equal(result.code, 'NEEDS_CONFIRM')
  assert.equal(result.gatewayUrl, TAILNET)
  assert.equal(result.target, `${TAILNET}/pair?code=ABCD-EFGH`)
  assert.deepEqual(location.replaced, [])
  assert.equal(storage.map.has(REGISTRY_STORAGE_KEY), false)
})

test('on Android, a scanned pairing link at an IP address asks first too', () => {
  const location = fakeLocation()
  const result = connectFromScan({
    scanned: 'http://10.0.0.4:10000/pair?code=ABCD-EFGH', storage: fakeStorage(), location, platform: 'android',
  })
  assert.equal(result.code, 'OPENS_OUTSIDE')
  assert.equal(result.target, 'http://10.0.0.4:10000/pair?code=ABCD-EFGH')
  assert.deepEqual(location.replaced, [])
})

test('on Android, a remembered IP gateway says why and opens only on Open in browser', () => {
  const clicks = new Map()
  const away = { hidden: true, addEventListener: (event, handler) => clicks.set(event, handler) }
  const { doc, nodes } = fakeDoc({ 'open-outside': away })
  const storage = fakeStorage(registryFor('http://192.168.1.10:10000'))
  const location = fakeLocation()

  start({ doc, view: android, storage, location })

  assert.deepEqual(location.replaced, [], 'a relaunch never opens it outside unasked')
  assert.equal(nodes.status.hidden, false)
  assert.match(nodes.status.textContent, /outside the app/)
  assert.equal(away.hidden, false)
  assert.equal(stored(storage).endpoints.length, 1, 'the gateway stays remembered')
  clicks.get('click')()
  assert.deepEqual(location.replaced, ['http://192.168.1.10:10000/#/companion'])
})

test('the platform is what Capacitor says, and web in a plain browser', () => {
  assert.equal(platformOf(android), 'android')
  assert.equal(platformOf(view), 'web')
  assert.equal(platformOf({ Capacitor: { getPlatform: () => { throw new Error('x') } } }), 'web')
})

// ── The owner's public gateway ─────────────────────────────────────────────

const OWNER = 'https://claw.example.com'

/**
 * Android with the native keeper (`OwnerGatewayPlugin.java`), as a page reaches it: through
 * `Capacitor.nativePromise`. `answers` is what its confirm dialog answers, in turn.
 */
function keeper({ saved = '', answers = [], refused = '', sent = '', from = '', keeps = true, saysKeeps = true } = {}) {
  const calls = []
  const state = { saved, words: 0, refused, sent, from }
  const Capacitor = {
    getPlatform: () => 'android',
    isPluginAvailable: (name) => name === 'OwnerGateway',
    nativePromise: async (plugin, method, options) => {
      calls.push([plugin, method, options])
      if (plugin !== 'OwnerGateway') throw new Error(`no plugin ${plugin}`)
      // The keeper gives the shell's page a word at each saved(), and shows the dialog only for the
      // latest one; the host it last stopped a page at is told once.
      if (method === 'saved') {
        const told = state.refused
        state.refused = ''
        const went = state.sent
        state.sent = ''
        const site = state.from
        state.from = ''
        const answer = { origin: state.saved, ask: `word-${++state.words}`, refused: told, sent: went, from: site }
        return saysKeeps ? { ...answer, keeps } : answer
      }
      if (method === 'confirm') {
        if (options.ask !== `word-${state.words}`) throw new Error("Only the app's own connect page may ask.")
        const yes = answers.shift() === true
        if (yes) state.saved = options.origin
        return { confirmed: yes, origin: yes ? options.origin : '' }
      }
      throw new Error(`no method ${method}`)
    },
  }
  return { view: { ...view, Capacitor }, calls, state }
}

/** Submit the form with `raw`, and wait for whatever the submit started. */
async function submit(listeners, nodes, raw) {
  nodes.gateway.value = raw
  await listeners.get('submit')({ preventDefault() {} })
}

// closest: a rejected address navigates NOWHERE and leaves no row; not extended because that
//   refuses a public address over http, and this asks about one over https, naming its origin
test('a public https gateway is asked about before anything is saved or opened', () => {
  const storage = fakeStorage()
  const location = fakeLocation()
  const result = connect({ raw: 'claw.example.com', storage, location, platform: 'android' })

  assert.equal(result.ok, false)
  assert.equal(result.code, 'NEEDS_CONFIRM')
  assert.equal(result.gatewayUrl, OWNER)
  assert.equal(result.target, `${OWNER}/#/companion`)
  assert.deepEqual(location.replaced, [])
  assert.equal(storage.map.has(REGISTRY_STORAGE_KEY), false, 'no row before the confirm')
})

// closest: connecting hands the WebView to the served companion; not extended because that connects
//   a private address with nothing to confirm, and this a confirmed public origin on Android
test('the confirmed public gateway opens in the app on Android and is remembered', () => {
  const storage = fakeStorage()
  const location = fakeLocation()
  const result = connect({ raw: OWNER, storage, location, platform: 'android', owner: OWNER, keeper: true })

  assert.equal(result.ok, true)
  assert.deepEqual(location.replaced, [`${OWNER}/#/companion`])
  assert.equal(stored(storage).endpoints[0].base_url, OWNER)
})

// closest: with nothing remembered the form drives the connect; not extended because that has no
//   keeper, and this goes through the keeper's native confirm, checking each call made to it
test('on Android, Connect on a public host shows the native confirm, and a yes opens it', async () => {
  const { doc, nodes, listeners } = fakeDoc()
  const { view: phone, calls, state } = keeper({ answers: [true] })
  const storage = fakeStorage()
  const location = fakeLocation()

  await start({ doc, view: phone, storage, location })
  await submit(listeners, nodes, 'https://claw.example.com/')

  assert.deepEqual(calls.map(([, method, options]) => [method, options]), [
    ['saved', {}],
    ['confirm', { origin: OWNER, ask: 'word-1' }],
  ])
  assert.equal(state.saved, OWNER)
  assert.deepEqual(location.replaced, [`${OWNER}/#/companion`])
  assert.equal(stored(storage).endpoints[0].base_url, OWNER)
})

// closest: a rejected address navigates NOWHERE and leaves no row; not extended because that
//   refuses an address the shell will not take, and this is the owner's no at the keeper's confirm
test('a no at the confirm saves nothing, opens nothing, and says so', async () => {
  const { doc, nodes, listeners } = fakeDoc()
  const { view: phone, state } = keeper({ answers: [false] })
  const storage = fakeStorage()
  const location = fakeLocation()

  await start({ doc, view: phone, storage, location })
  await submit(listeners, nodes, OWNER)

  assert.equal(state.saved, '')
  assert.deepEqual(location.replaced, [])
  assert.equal(storage.map.has(REGISTRY_STORAGE_KEY), false)
  assert.equal(nodes.status.hidden, false)
  assert.match(nodes.status.textContent, /^claw\.example\.com was not added, and nothing was saved\./)
})

// closest: a remembered gateway goes straight through to the companion; not extended because that
//   has no keeper, and this checks a public origin the keeper holds opens with no new confirm
test('the confirmed gateway goes straight through on the next launch', async () => {
  const { doc } = fakeDoc()
  const { view: phone, calls } = keeper({ saved: OWNER })
  const location = fakeLocation()

  await start({ doc, view: phone, storage: fakeStorage(registryFor(OWNER)), location })

  assert.deepEqual(location.replaced, [`${OWNER}/#/companion`])
  assert.deepEqual(calls.map(([, method]) => method), ['saved'], 'no confirm on a relaunch')
})

// closest: on Android, a remembered IP gateway says why and opens only on Open in browser; not extended because
//   that waits on an IP address, and this on a page the keeper stopped, and Connect opens it again
test('after the keeper stopped a page, the remembered gateway waits for a tap, and the shell says why', async () => {
  // A gateway whose page makes a load the keeper refuses would otherwise bounce the owner between
  // it and this page at every start.
  for (const remembered of [OWNER, 'https://my-box.local']) {
    const { doc, nodes, listeners } = fakeDoc()
    const { view: phone } = keeper({ saved: OWNER, refused: 'other.example.com' })
    const location = fakeLocation()

    await start({ doc, view: phone, storage: fakeStorage(registryFor(remembered)), location })

    assert.deepEqual(location.replaced, [], remembered)
    assert.equal(nodes.gateway.value, remembered)
    assert.equal(nodes.status.textContent, 'PersonalClaw stopped a page at other.example.com that it does not open ' +
      `in the app, so it did not open ${new URL(remembered).hostname} again. Press Connect to try again.`,
      'the page is what it does not open, not the host, which may serve pages it does')
    await submit(listeners, nodes, remembered)
    assert.deepEqual(location.replaced, [`${remembered}/#/companion`], `${remembered}: Connect opens it`)
  }
})

// closest: on Android, a remembered IP gateway says why and opens only on Open in browser; not extended because
//   that waits on an IP address, and this on a gateway that sent the app outside it last time
test('after the remembered gateway sent its connect to a sign-in outside the app, the next start waits for a tap, saying where it went', async () => {
  const TRY = 'Press Connect to try again.'
  const OWN = (host) => `If ${host} is your own gateway, enter its https address here; otherwise press Connect to try again.`
  const web = (host, next) => `Last time claw.example.com sent PersonalClaw to ${host}, outside the app, so it did not ` +
    `open claw.example.com again. A sign-in there does not sign the app in. ${next}`
  const cases = [
    ['login.example.com', true, web('login.example.com', OWN('login.example.com'))],
    ['my-box.tail1234.ts.net', true, web('my-box.tail1234.ts.net', OWN('my-box.tail1234.ts.net'))],
    ['login.example.com', false, web('login.example.com', TRY)],
    ['127.0.0.1', true, web('127.0.0.1', TRY)],
    ['localhost', true, web('localhost', TRY)],
    ['192.168.1.5', true, web('192.168.1.5', TRY)],
    ['my-box.local', true, web('my-box.local', TRY)],
    ['market:', true, `Last time claw.example.com sent PersonalClaw to an address for another app, so it did not open ` +
      `claw.example.com again. ${TRY}`],
  ]
  for (const [sent, keeps, said] of cases) {
    const { doc, nodes, listeners } = fakeDoc()
    const { view: phone } = keeper({ saved: keeps ? OWNER : '', sent, keeps })
    const location = fakeLocation()

    await start({ doc, view: phone, storage: fakeStorage(registryFor(OWNER)), location })

    assert.deepEqual(location.replaced, [], `${sent}: no connect into it again`)
    assert.equal(nodes.status.textContent, said,
      `${sent} (keeps ${keeps}): an https address is suggested only for a host this phone could keep`)
    await submit(listeners, nodes, OWNER)
    assert.deepEqual(location.replaced, keeps ? [`${OWNER}/#/companion`] : [], `${sent}: Connect tries it again`)
  }
})

// closest: a remembered gateway goes straight through to the companion; not extended because that
//   has no keeper record, and this holds a stop or redirect record to the gateway it came from
test('a stop or a redirect the keeper kept after a connect to another gateway is set aside, and the remembered one connects as usual', async () => {
  const records = [{ refused: 'other.example.com' }, { sent: 'login.example.com' }, { sent: 'market:' }]
  const elsewhere = ['https://claw2.example.com', 'https://claw.example.com:8443', 'http://claw.example.com', 'https://my-box.local:10000']
  for (const record of records) {
    for (const from of elsewhere) {
      const { doc, nodes } = fakeDoc()
      const { view: phone } = keeper({ saved: OWNER, ...record, from })
      const location = fakeLocation()

      await start({ doc, view: phone, storage: fakeStorage(registryFor(OWNER)), location })

      const why = `${JSON.stringify(record)} after a connect to ${from}`
      assert.deepEqual(location.replaced, [`${OWNER}/#/companion`], `${why}: the gateway saved since connects`)
      assert.notEqual(nodes.status.hidden, false, `${why}: nothing is said about another gateway`)
    }
    for (const from of [OWNER, `${OWNER}:443`, 'HTTPS://Claw.Example.com', `${OWNER}/x`, 'not an address', 'about:blank', '']) {
      const { doc, nodes } = fakeDoc()
      const { view: phone } = keeper({ saved: OWNER, ...record, from })
      const location = fakeLocation()

      await start({ doc, view: phone, storage: fakeStorage(registryFor(OWNER)), location })

      const why = `${JSON.stringify(record)} after a connect to ${JSON.stringify(from)}`
      assert.deepEqual(location.replaced, [], `${why}: a record from this gateway, or one that cannot be told apart, still holds`)
      assert.match(nodes.status.textContent, /did not open claw\.example\.com again/, why)
    }
  }
  const clicks = new Map()
  const away = { hidden: true, addEventListener: (event, handler) => clicks.set(event, handler) }
  const { doc, nodes } = fakeDoc({ 'open-outside': away })
  const { view: phone } = keeper({ saved: OWNER, sent: 'login.example.com', from: OWNER })
  const location = fakeLocation()

  await start({ doc, view: phone, storage: fakeStorage(registryFor('http://192.168.1.10:10000')), location })

  assert.deepEqual(location.replaced, [], 'a gateway saved since, which the app opens outside itself, still waits for a tap')
  assert.match(nodes.status.textContent, /outside the app/)
  assert.doesNotMatch(nodes.status.textContent, /Last time/, 'and no start names it for what the gateway before it did')
  assert.equal(away.hidden, false)
})

// closest: on Android, a remembered IP gateway says why and opens only on Open in browser; not extended because
//   that offers it for an IP address, and this for a public host when the keeper keeps none
test('where the phone cannot keep a public gateway, Connect on one offers the browser and asks nothing', async () => {
  // An old WebView, or the legacy bridge, would give a public page the app's bridge, so the keeper
  // says it keeps none, and refuses the dialog besides.
  for (const said of [{ keeps: false }, { keeps: 'true' }, { keeps: null }, { keeps: 1 }, { saysKeeps: false }]) {
    const keeps = JSON.stringify(said)
    const { doc, nodes, listeners } = fakeDoc({ 'open-outside': { hidden: true, addEventListener() {} } })
    const { view: phone, calls } = keeper(said)
    const storage = fakeStorage()
    const location = fakeLocation()

    await start({ doc, view: phone, storage, location })
    await submit(listeners, nodes, OWNER)

    assert.deepEqual(calls.map(([, method]) => method), ['saved'], `${keeps}: no dialog`)
    assert.deepEqual(location.replaced, [], `${keeps}: never handed off unasked`)
    assert.equal(nodes['open-outside'].hidden, false, `${keeps}: Open in browser is offered`)
    assert.match(nodes.status.textContent, /this app cannot keep a public gateway inside it/, String(keeps))
  }
})

// closest: with nothing remembered the form drives the connect; not extended because that has no
//   keeper, and this confirms a Tailscale name through it, then starts the app again
test('on Android, Connect on a Tailscale name shows the native confirm, a yes opens it, and the next launch goes straight through', async () => {
  const { doc, nodes, listeners } = fakeDoc()
  const { view: phone, calls, state } = keeper({ answers: [true] })
  const storage = fakeStorage()
  const location = fakeLocation()

  await start({ doc, view: phone, storage, location })
  await submit(listeners, nodes, TAILNET)

  assert.deepEqual(calls.map(([, method, options]) => [method, options]), [
    ['saved', {}],
    ['confirm', { origin: TAILNET, ask: 'word-1' }],
  ])
  assert.equal(state.saved, TAILNET)
  assert.deepEqual(location.replaced, [`${TAILNET}/#/companion`])
  assert.equal(stored(storage).endpoints[0].base_url, TAILNET)

  const again = keeper({ saved: TAILNET })
  const relaunched = fakeLocation()
  await start({ doc: fakeDoc().doc, view: again.view, storage, location: relaunched })
  assert.deepEqual(relaunched.replaced, [`${TAILNET}/#/companion`])
  assert.deepEqual(again.calls.map(([, method]) => method), ['saved'], 'no confirm on a relaunch')
})

// closest: on Android, a remembered IP gateway says why and opens only on Open in browser; not extended because
//   that offers the browser, and this waits for Connect, which asks for the keeper's confirm
test('a remembered Tailscale name the keeper does not hold waits for a tap, and Connect asks', async () => {
  const { doc, nodes, listeners } = fakeDoc()
  const { view: phone, calls } = keeper({ saved: OWNER, answers: [true] })
  const storage = fakeStorage(registryFor(TAILNET))
  const location = fakeLocation()

  await start({ doc, view: phone, storage, location })

  assert.deepEqual(location.replaced, [])
  assert.deepEqual(calls.map(([, method]) => method), ['saved'], 'no dialog the owner did not ask for')
  assert.equal(nodes.status.textContent,
    'The app opens box.tail1.ts.net only once you confirm it is your own PersonalClaw. Press Connect to confirm it.')
  assert.equal(stored(storage).endpoints[0].base_url, TAILNET, 'it stays remembered')
  await submit(listeners, nodes, TAILNET)
  assert.deepEqual(calls.map(([, method]) => method), ['saved', 'confirm'])
  assert.deepEqual(location.replaced, [`${TAILNET}/#/companion`])
})

// closest: a remembered gateway that no longer validates is dropped, not left wedging the app; not extended because
//   that row is refused anywhere, and this one only once the keeper holds the name over https
test('a remembered http address at the confirmed Tailscale name is dropped at start, saying where it opens', async () => {
  const { doc, nodes } = fakeDoc()
  const { view: phone, calls } = keeper({ saved: TAILNET })
  const storage = fakeStorage(registryFor('http://box.tail1.ts.net:10000'))
  const location = fakeLocation()

  await start({ doc, view: phone, storage, location })

  assert.deepEqual(location.replaced, [], 'nothing opened, in the app or outside it')
  assert.deepEqual(calls.map(([, method]) => method), ['saved'], 'no dialog the owner did not ask for')
  assert.equal(nodes.status.textContent, KEPT_HTTPS)
  assert.deepEqual(stored(storage).endpoints, [], 'the row that cannot open is dropped')
})

// closest: a remembered gateway goes straight through to the companion; not extended because that
//   has no keeper, and this feeds the keeper's stop record an empty or non-string host
test('a keeper answer with no host it stopped, or a host that is no string, connects as before', async () => {
  for (const refused of ['', 7, null]) {
    const { doc } = fakeDoc()
    const { view: phone } = keeper({ saved: OWNER, refused })
    const location = fakeLocation()
    await start({ doc, view: phone, storage: fakeStorage(registryFor(OWNER)), location })
    assert.deepEqual(location.replaced, [`${OWNER}/#/companion`], String(refused))
  }
})

// closest: on Android, a remembered IP gateway says why and opens only on Open in browser; not extended because
//   that offers it for an IP address, and this keeps a public row the keeper no longer holds
test('a remembered public gateway the keeper no longer holds waits for a tap, and is kept', async () => {
  const { doc, nodes } = fakeDoc()
  const { view: phone, calls } = keeper()
  const storage = fakeStorage(registryFor(OWNER))
  const location = fakeLocation()

  await start({ doc, view: phone, storage, location })

  assert.deepEqual(location.replaced, [])
  assert.deepEqual(calls.map(([, method]) => method), ['saved'], 'no dialog the owner did not ask for')
  assert.equal(stored(storage).endpoints[0].base_url, OWNER, 'the row stays')
  assert.equal(nodes.gateway.value, OWNER)
  assert.match(nodes.status.textContent, /claw\.example\.com is on the public internet.*Connect/)
})

// closest: on Android, a remembered IP gateway says why and opens only on Open in browser; not extended because
//   that is Android with an IP address, and this a public host typed on iOS, with no keeper
test('with no keeper (iOS, a browser) a public gateway is offered in the browser, never the app', async () => {
  const clicks = new Map()
  const away = { hidden: true, addEventListener: (event, handler) => clicks.set(event, handler) }
  const { doc, nodes, listeners } = fakeDoc({ 'open-outside': away })
  const ios = { ...view, Capacitor: { getPlatform: () => 'ios' } }
  const location = fakeLocation()

  await start({ doc, view: ios, storage: fakeStorage(), location })
  await submit(listeners, nodes, OWNER)

  assert.deepEqual(location.replaced, [], 'never handed off unasked')
  assert.match(nodes.status.textContent,
    /^claw\.example\.com is on the public internet, and this app cannot keep a public gateway inside it, so it opens claw\.example\.com in your browser\.$/)
  assert.equal(away.hidden, false)
  clicks.get('click')()
  assert.deepEqual(location.replaced, [`${OWNER}/#/companion`])
})

// closest: the platform is what Capacitor says, and web in a plain browser; not extended because
//   that reads the platform from Capacitor, and this the keeper plugin's answers, another function
test('a keeper that fails or answers for another origin admits nothing', async () => {
  assert.equal(ownerGatewayOf(view), null)
  assert.equal(ownerGatewayOf(android), null, 'Android without the plugin has no keeper')

  const broken = ownerGatewayOf({
    Capacitor: {
      isPluginAvailable: () => true,
      nativePromise: async () => {
        throw new Error('bridge gone')
      },
    },
  })
  assert.equal(await broken.saved(), '')
  assert.equal(await broken.confirm(OWNER), false)

  const other = ownerGatewayOf({
    Capacitor: {
      isPluginAvailable: () => true,
      nativePromise: async () => ({ confirmed: true, origin: 'https://evil.example.com' }),
    },
  })
  assert.equal(await other.confirm(OWNER), false)
})

// closest: with nothing remembered the form drives the connect; not extended because that has no
//   keeper to wait on, and this holds the form to work while the keeper never answers
test('a keeper that never answers holds nothing up: the form is wired at once, and Connect goes on without it', async () => {
  const { doc, nodes, listeners } = fakeDoc()
  const silent = {
    ...view,
    Capacitor: { getPlatform: () => 'android', isPluginAvailable: () => true, nativePromise: () => new Promise(() => {}) },
  }
  const location = fakeLocation()

  const started = start({ doc, view: silent, storage: fakeStorage(), location, keeperWait: 5 })
  assert.ok(listeners.has('submit'), 'the form is wired before the keeper answers')
  nodes.gateway.value = 'https://my-box.local'
  let prevented = false
  const submitted = listeners.get('submit')({ preventDefault: () => (prevented = true) })
  assert.ok(prevented, 'no form submit reloads the shell while it waits')
  await started
  await submitted

  assert.deepEqual(location.replaced, ['https://my-box.local/#/companion'])
})

// closest: with nothing remembered the form drives the connect; not extended because that has no
//   keeper, and this presses Connect while the keeper's first answer is still on its way
test('Connect pressed before the keeper answers waits for its answer, and then admits its origin', async () => {
  const { doc, nodes, listeners } = fakeDoc()
  let release
  const answered = new Promise((resolve) => (release = resolve))
  const calls = []
  const slow = {
    ...view,
    Capacitor: {
      getPlatform: () => 'android',
      isPluginAvailable: () => true,
      nativePromise: async (plugin, method) => {
        calls.push(method)
        await answered
        return { origin: OWNER, ask: 'word-1' }
      },
    },
  }
  const location = fakeLocation()

  const started = start({ doc, view: slow, storage: fakeStorage(), location })
  nodes.gateway.value = OWNER
  const submitted = listeners.get('submit')({ preventDefault() {} })
  assert.deepEqual(location.replaced, [], 'nothing opens before the keeper says what it keeps')
  release()
  await started
  await submitted

  assert.deepEqual(location.replaced, [`${OWNER}/#/companion`])
  assert.deepEqual(calls, ['saved'], 'the kept origin needs no dialog')
})

// closest: a bare host:port is what people actually read off `personalclaw status` (test/network.test.mjs); not extended because
//   that holds the parser, and this the page's input field, which as type=url would refuse one
test('the address field takes a bare host:port, as personalclaw status prints it', () => {
  // A type="url" field refuses `192.168.1.10:10000` and `claw.example.com` before the shell sees
  // them, so the field is text, with the URL keyboard.
  const html = readFileSync(new URL('../www/index.html', import.meta.url), 'utf8')
  const field = html.match(/<input\s[^>]*id="gateway"[^>]*>/s)?.[0] ?? ''
  assert.match(field, /\stype="text"\s/)
  assert.match(field, /\sinputmode="url"\s/)
  assert.doesNotMatch(field, /type="url"/)
})

// closest: storage that throws costs the shortcut, not the session; not extended because that
//   keeps the session when storage throws, and this checks run() logs a start that throws
test('a start that fails is written to the console, never left unhandled', async () => {
  const said = []
  const log = (...words) => said.push(words.join(' '))
  await run({ document: { getElementById() { throw new Error('no page') } }, localStorage: fakeStorage(),
    location: fakeLocation() }, log)
  await run({ document: {}, get localStorage() { throw new Error('storage is off') }, location: fakeLocation() }, log)
  assert.equal(said.length, 2)
  assert.match(said[0], /no page/)
  assert.match(said[1], /storage is off/)
})
