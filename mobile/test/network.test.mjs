import assert from 'node:assert/strict'
import test from 'node:test'

import {
  ANDROID_IN_APP_PATTERNS,
  companionUrl,
  COMPANION_ROUTE,
  GatewayUrlError,
  isPrivateGatewayHost,
  keepableOrigin,
  matchesHostMask,
  matchesHostPattern,
  normalizeGatewayUrl,
  opensOutsideTheApp,
  outsideTheAppNotice,
  pairingTargetFromScan,
  PAIR_ROUTE,
  PRIVATE_HOST_PATTERNS,
  publicOutsideNotice,
} from '../www/shell/network.mjs'

test('the shell points at the SERVED companion route, not a local copy', () => {
  // The load-bearing assertion of this change. `#/companion` is what `web/src/app/App.tsx`
  // registers; if this drifts, the shell opens a gateway page that does not exist and the
  // "no forked UI" property has nothing left holding it up.
  assert.equal(COMPANION_ROUTE, '#/companion')
  assert.equal(companionUrl('http://192.168.1.10:10000'), 'http://192.168.1.10:10000/#/companion')
})

test('a bare host:port is what people actually read off `personalclaw status`', () => {
  assert.equal(normalizeGatewayUrl('192.168.1.10:10000'), 'http://192.168.1.10:10000')
  assert.equal(normalizeGatewayUrl('  my-box.local:10000  '), 'http://my-box.local:10000')
  assert.equal(normalizeGatewayUrl('https://box.tail1234.ts.net'), 'https://box.tail1234.ts.net')
})

test('only the origin survives — the shell picks the route, the input does not', () => {
  assert.equal(normalizeGatewayUrl('http://localhost:10000/#/settings?x=1'), 'http://localhost:10000')
  assert.equal(companionUrl('http://localhost:10000/pair?code=AAAA-BBBB'), 'http://localhost:10000/#/companion')
})

test('every rejection carries a code a UI can turn into a sentence', () => {
  const cases = [
    ['', 'EMPTY'],
    ['   ', 'EMPTY'],
    ['ftp://192.168.1.10', 'BAD_SCHEME'],
    ['file:///etc/passwd', 'BAD_SCHEME'],
    ['http://companion.example.com', 'PUBLIC_NEEDS_HTTPS'],
    ['http://8.8.8.8:10000', 'PUBLIC_NEEDS_NAME'],
    ['https://companion.example.com', 'NEEDS_CONFIRM'],
  ]
  for (const [input, code] of cases) {
    assert.throws(
      () => normalizeGatewayUrl(input),
      (err) => err instanceof GatewayUrlError && err.code === code,
      `${input || '(empty)'} should be rejected as ${code}`,
    )
  }
})

test('the private-network rail admits RFC1918 and MagicDNS and nothing wider', () => {
  for (const host of [
    'localhost',
    '127.0.0.1',
    'my-box.local',
    '10.0.0.4',
    '192.168.1.10',
    '172.16.0.1',
    '172.31.255.254',
    'box.tail1234.ts.net',
  ]) {
    assert.ok(isPrivateGatewayHost(host), `${host} should be on the rail`)
  }
  for (const host of [
    'example.com',
    '8.8.8.8',
    '172.15.0.1', // one below the RFC1918 block
    '172.32.0.1', // one above it
    '100.64.0.1', // Tailscale CGNAT is reached by MagicDNS name, not by address
    'localhost.evil.com',
    'notlocalhost',
    'ts.net.evil.com',
  ]) {
    assert.ok(!isPrivateGatewayHost(host), `${host} must NOT be on the rail`)
  }
})

test('host globs are anchored at both ends', () => {
  assert.ok(matchesHostPattern('anything.local', '*.local'))
  assert.ok(!matchesHostPattern('anything.local.evil.com', '*.local'))
  assert.ok(!matchesHostPattern('x10.0.0.1', '10.*'))
  // A dot in a pattern is a literal dot, not "any character".
  assert.ok(!matchesHostPattern('127a0.0.1', '127.0.0.1'))
})

test('the rail spells out all sixteen RFC1918 172.x octets', () => {
  // Vacuity floor: a `172.*` shortcut would hand the shell most of a public /8, and a rail
  // built by a loop is exactly the kind that silently ends up empty.
  for (let octet = 16; octet <= 31; octet += 1) {
    assert.ok(PRIVATE_HOST_PATTERNS.includes(`172.${octet}.*`), `172.${octet}.* missing`)
  }
  assert.ok(!PRIVATE_HOST_PATTERNS.includes('*'))
  assert.ok(!PRIVATE_HOST_PATTERNS.includes('172.*'))
  assert.equal(PRIVATE_HOST_PATTERNS.length, 22)
})

test('a scanned pairing QR configures the gateway AND carries the code', () => {
  // The payload shape is `pair/start`'s: `<base>/pair?code=XXXX-XXXX`, where `base` was
  // resolved server-side so the phone gets the LAN address rather than 127.0.0.1.
  const { gatewayUrl, target } = pairingTargetFromScan('http://192.168.1.10:10000/pair?code=ABCD-2345')
  assert.equal(gatewayUrl, 'http://192.168.1.10:10000')
  assert.equal(target, 'http://192.168.1.10:10000/pair?code=ABCD-2345')
  assert.equal(PAIR_ROUTE, '/pair')
})

test('a QR that is not a pairing link is refused', () => {
  const cases = [
    ['', 'EMPTY'],
    ['not a url', 'BAD_URL'],
    ['http://192.168.1.10:10000/', 'NOT_PAIRING'],
    ['http://192.168.1.10:10000/settings?code=ABCD-2345', 'NOT_PAIRING'],
    ['http://192.168.1.10:10000/pair', 'NO_CODE'],
    ['http://192.168.1.10:10000/pair?code=', 'NO_CODE'],
    ['http://evil.example.com/pair?code=ABCD-2345', 'PUBLIC_NEEDS_HTTPS'],
    ['https://evil.example.com/pair?code=ABCD-2345', 'NEEDS_CONFIRM'],
  ]
  for (const [input, code] of cases) {
    assert.throws(
      () => pairingTargetFromScan(input),
      (err) => err instanceof GatewayUrlError && err.code === code,
      `${input || '(empty)'} should be rejected as ${code}`,
    )
  }
})

// ── The owner's public gateway ─────────────────────────────────────────────

const OWNER = 'https://claw.example.com'

/** The coded error `fn` throws, or a failure naming what it returned. */
function refusal(fn) {
  try {
    return assert.fail(`returned ${JSON.stringify(fn())}`)
  } catch (err) {
    if (!(err instanceof GatewayUrlError)) throw err
    return err
  }
}

// closest: every rejection carries a code a UI can turn into a sentence; not extended because that
//   holds each code alone, and this the origin the confirm is for and the sentence that asks
test('a public https host is asked about first, by its exact origin, and saved nowhere', () => {
  const err = refusal(() => normalizeGatewayUrl('https://claw.example.com/#/settings'))
  assert.equal(err.code, 'NEEDS_CONFIRM')
  assert.equal(err.origin, OWNER)
  assert.match(err.message, /^claw\.example\.com is on the public internet\. .*confirm/)
})

// closest: a bare host:port is what people actually read off `personalclaw status`; not extended because
//   that holds bare private addresses to http, and this bare public names to https
test('a public name typed with no scheme means https, never http', () => {
  assert.equal(refusal(() => normalizeGatewayUrl('claw.example.com')).origin, OWNER)
  assert.equal(
    refusal(() => normalizeGatewayUrl('claw.example.com:8443')).origin,
    'https://claw.example.com:8443',
  )
  // A private host typed bare still means http, as `personalclaw status` prints it.
  assert.equal(normalizeGatewayUrl('my-box.local:10000'), 'http://my-box.local:10000')
})

// closest: the private-network rail admits RFC1918 and MagicDNS and nothing wider; not extended because
//   that holds the private rail by host, and this the confirmed origin, by scheme, host and port
test('the owner-confirmed origin is admitted, and only that exact origin', () => {
  assert.equal(normalizeGatewayUrl('https://claw.example.com', { owner: OWNER }), OWNER)
  assert.equal(normalizeGatewayUrl('HTTPS://CLAW.Example.COM:443/x?y#z', { owner: OWNER }), OWNER)
  assert.equal(normalizeGatewayUrl('claw.example.com', { owner: OWNER }), OWNER)
  for (const other of [
    'https://claw.example.com:8443', // another port is another origin
    'https://evil.claw.example.com', // a subdomain is another host: no wildcard reaches it
    'https://claw.example.com.evil.com',
    'https://example.com',
  ]) {
    assert.equal(refusal(() => normalizeGatewayUrl(other, { owner: OWNER })).code, 'NEEDS_CONFIRM', other)
  }
  assert.equal(refusal(() => normalizeGatewayUrl('http://claw.example.com', { owner: OWNER })).code,
    'PUBLIC_NEEDS_HTTPS', 'the owner host over http is refused, not downgraded')
})

// closest: a bare host:port is what people actually read off `personalclaw status`; not extended because
//   that has nothing confirmed, and this a confirmed Tailscale name, where http is refused
test('the confirmed Tailscale name is reached only at its confirmed address: bare means https, and http is refused', () => {
  const kept = 'https://box.tail1234.ts.net'
  assert.equal(normalizeGatewayUrl('box.tail1234.ts.net', { owner: kept }), kept)
  assert.equal(normalizeGatewayUrl('BOX.tail1234.ts.net/pair', { owner: kept }), kept)
  assert.equal(normalizeGatewayUrl('box.tail1234.ts.net:8443', { owner: kept }), 'https://box.tail1234.ts.net:8443',
    'another port typed bare is https too, and goes to the confirm as another address')
  for (const raw of ['http://box.tail1234.ts.net', 'http://box.tail1234.ts.net:10000', 'HTTP://BOX.tail1234.ts.net/x',
    'http://me@box.tail1234.ts.net']) {
    const err = refusal(() => normalizeGatewayUrl(raw, { owner: kept }))
    assert.equal(err.code, 'KEPT_HTTPS_ONLY', raw)
    assert.equal(err.message, 'PersonalClaw opens box.tail1234.ts.net only at https://box.tail1234.ts.net, the address ' +
      'you confirmed. Enter that address, or another https address to change it.', raw)
    assert.equal(err.origin, '', `${raw} names no origin to confirm`)
  }
  assert.equal(normalizeGatewayUrl('http://box.tail1234.ts.net'), 'http://box.tail1234.ts.net',
    'with nothing confirmed, an http Tailscale name is a private address as before')
  assert.equal(normalizeGatewayUrl('http://other.tail1234.ts.net', { owner: kept }), 'http://other.tail1234.ts.net',
    'another name is not the confirmed one')
  assert.equal(normalizeGatewayUrl('box.tail1234.ts.net', { owner: OWNER }), 'http://box.tail1234.ts.net',
    'typed bare, a name that is not the confirmed one still means http')
})

// closest: every rejection carries a code a UI can turn into a sentence; not extended because that
//   holds the code alone, and this each public refusal's sentence, which names no origin to confirm
test('a public host the app will not keep is refused in a sentence that says how to add it', () => {
  const cases = [
    ['http://claw.example.com', 'PUBLIC_NEEDS_HTTPS', /claw\.example\.com is on the public internet.*only over https\. Enter https:\/\/claw\.example\.com\./],
    ['http://claw.example.com:8080', 'PUBLIC_NEEDS_HTTPS', /Enter https:\/\/claw\.example\.com\./],
    ['https://8.8.8.8', 'PUBLIC_NEEDS_NAME', /8\.8\.8\.8 is a public IP address\..*by its exact name over https/],
    ['8.8.8.8:10000', 'PUBLIC_NEEDS_NAME', /public IP address/],
    ['https://[2001:4860::8888]', 'PUBLIC_NEEDS_NAME', /public IP address/],
    ['https://0x8.8.8.8', 'PUBLIC_NEEDS_NAME', /public IP address/],
    ['https://*.example.com', 'PUBLIC_NOT_EXACT', /is not one exact host name\. Enter your gateway's own address/],
    ['https://claw.example.com.', 'PUBLIC_NOT_EXACT', /not one exact host name/],
    ['https://claw', 'PUBLIC_NOT_EXACT', /not one exact host name/],
    ['https://claw_box.example.com', 'PUBLIC_NOT_EXACT', /not one exact host name/],
    ['https://me:secret@claw.example.com', 'PUBLIC_CREDENTIALS', /^Enter claw\.example\.com without a user name or password/],
    // The keeper refuses port 0, so the shell does too, before any dialog is asked for.
    ['https://claw.example.com:0', 'PUBLIC_NOT_EXACT', /^claw\.example\.com cannot be reached at port 0\. Enter its address/],
  ]
  for (const [input, code, sentence] of cases) {
    const err = refusal(() => normalizeGatewayUrl(input))
    assert.equal(err.code, code, input)
    assert.match(err.message, sentence, input)
    assert.equal(err.origin, '', `${input} names no origin to confirm`)
  }
})

// closest: host globs are anchored at both ends; not extended because that keeps look-alike hosts
//   from matching a glob, and this shows a public look-alike in the confirm by its punycode name
test('the confirm step names the host as the address bar would, so a look-alike shows as one', () => {
  const err = refusal(() => normalizeGatewayUrl('https://сlaw.example.com')) // a Cyrillic с
  assert.equal(err.code, 'NEEDS_CONFIRM')
  assert.equal(err.origin, 'https://xn--law-3ed.example.com')
  assert.match(err.message, /^xn--law-3ed\.example\.com is on the public internet/)
})

// closest: a scanned pairing QR configures the gateway AND carries the code; not extended because
//   that scans a private address, which needs no confirm, and this a public one, asked about first
test('a scanned pairing link from the public gateway asks first, and keeps its code', () => {
  const err = refusal(() => pairingTargetFromScan('https://claw.example.com/pair?code=ABCD-2345'))
  assert.equal(err.code, 'NEEDS_CONFIRM')
  assert.equal(err.origin, OWNER)
  assert.equal(err.target, 'https://claw.example.com/pair?code=ABCD-2345')
  assert.deepEqual(pairingTargetFromScan('https://claw.example.com/pair?code=ABCD-2345', { owner: OWNER }), {
    gatewayUrl: OWNER,
    target: 'https://claw.example.com/pair?code=ABCD-2345',
  })
})

// closest: Android's list is exactly the shell's in-app hosts, and every rule of it is accepted (test/androidOriginRules.test.mjs); not extended because
//   that holds the hosts the list keeps in the app, and this the origin only the keeper holds
test('on Android the confirmed public gateway opens inside the app, and nothing else public does', () => {
  const kept = { owner: OWNER, keeper: true }
  assert.equal(opensOutsideTheApp(OWNER, 'android', kept), false)
  assert.equal(opensOutsideTheApp('https://claw.example.com:8443', 'android', kept), true)
  assert.equal(opensOutsideTheApp('https://example.com', 'android', kept), true)
  assert.equal(opensOutsideTheApp(OWNER, 'android', { keeper: true }), true)
  assert.equal(opensOutsideTheApp(OWNER, 'android'), true)
})

// closest: on Android, a remembered IP gateway says why and opens only on Open in browser (test/boot.test.mjs); not extended because
//   that matches part of an IP address notice, and this the whole sentence for a public host
test('where the app cannot keep a public gateway, the notice says it opens in the browser, naming no platform', () => {
  assert.equal(publicOutsideNotice(OWNER),
    'claw.example.com is on the public internet, and this app cannot keep a public gateway inside it, so it ' +
    'opens claw.example.com in your browser.')
})

// closest: on Android, a .local name over https goes straight through, and on iOS an IP does (test/boot.test.mjs); not extended because
//   that connects through boot.mjs, and this asks the rule itself about each http host on each platform
test('on Android a gateway loads inside the app over https only: every http gateway opens outside', () => {
  // The keeper sends every load over http to the browser (OwnerGatewayRules.java), so the shell
  // says so first rather than handing off to a page that never loads in the app.
  for (const origin of ['http://my-box.local:10000', 'http://box.tail1234.ts.net', 'http://localhost:10000',
    'http://127.0.0.1:10000', 'http://192.168.1.10:10000']) {
    assert.equal(opensOutsideTheApp(origin, 'android', { keeper: true }), true, origin)
    assert.equal(opensOutsideTheApp(origin, 'android'), true, `${origin} without the keeper`)
    assert.equal(opensOutsideTheApp(origin, 'ios'), false, `${origin} on iOS`)
    assert.equal(opensOutsideTheApp(origin, 'web'), false, `${origin} in a browser`)
  }
  for (const origin of ['https://my-box.local', 'https://localhost:8443', 'https://127.0.0.1:8443']) {
    assert.equal(opensOutsideTheApp(origin, 'android', { keeper: true }), false, origin)
  }
  assert.equal(opensOutsideTheApp('https://192.168.1.10', 'android', { keeper: true }), true, 'an IP address, over https too')
})

// closest: host globs are anchored at both ends; not extended because that holds the shell's glob,
//   and this Capacitor's label-for-label match, which differs from it for a deeper .local name
test('on Android a name is kept in the app as Capacitor matches it, label for label, not as a glob', () => {
  // `*.local` is one label before .local, so a deeper name opens outside the app.
  assert.equal(matchesHostMask('my-box.local', '*.local'), true)
  assert.equal(matchesHostMask('box.home.local', '*.local'), false)
  assert.equal(opensOutsideTheApp('https://box.home.local', 'android', { keeper: true }), true)
})

// closest: Android's list is exactly the shell's in-app hosts, and every rule of it is accepted (test/androidOriginRules.test.mjs); not extended because
//   that runs the hook's androidNavigation over the config's list, and this asks the shell's own rule about Tailscale names, kept owner or not
test('on Android no Tailscale name is on the in-app list, as anyone can publish one: only a confirmed one stays in the app', () => {
  // Funnel serves any tailnet's machine.tailnet.ts.net to the public internet, so a ts.net name
  // is no private address, and none is on Android's list, where the bridge's origin rules come from.
  const lastTwoLabels = (mask) => {
    let host
    try {
      host = decodeURIComponent(mask)
    } catch {
      host = mask
    }
    host = host.normalize('NFKC').replace(/\s/g, '').replace(/\u3002/g, '.').toUpperCase()
    return host.replace(/:\d*$/, '').replace(/\.+$/, '').split('.').slice(-2).join('.')
  }
  const readings = (mask) => {
    try {
      return [mask, new URL(mask.includes('://') ? mask : `https://${mask}`).hostname]
    } catch {
      return [mask]
    }
  }
  assert.deepEqual(ANDROID_IN_APP_PATTERNS.filter((mask) => readings(mask).some((host) => lastTwoLabels(host) === 'TS.NET')), [])
  for (const origin of ['https://box.tail1234.ts.net', 'https://tail1234.ts.net', 'https://a.box.tail1234.ts.net',
    'https://box.tail1234.ts.net:8443']) {
    assert.equal(opensOutsideTheApp(origin, 'android', { keeper: true }), true, origin)
    assert.equal(opensOutsideTheApp(origin, 'android', { keeper: true, owner: OWNER }), true, `${origin}, ${OWNER} kept`)
    assert.equal(opensOutsideTheApp(origin, 'android'), true, `${origin} without the keeper`)
  }
  const kept = { keeper: true, owner: 'https://box.tail1234.ts.net' }
  assert.equal(opensOutsideTheApp('https://box.tail1234.ts.net', 'android', kept), false, 'the confirmed one')
  assert.equal(opensOutsideTheApp('https://box.tail1234.ts.net:8443', 'android', kept), true, 'at another port')
  assert.equal(opensOutsideTheApp('http://box.tail1234.ts.net', 'android', kept), true, 'over http')
})

// closest: the private-network rail admits RFC1918 and MagicDNS and nothing wider; not extended because
//   that asks which hosts are private, and this which origins the keeper may hold, another function
test('on Android a Tailscale name, or a public name a private glob catches, can be the confirmed host, and no .local name', () => {
  for (const origin of ['https://box.tail1234.ts.net', 'https://box.tail1234.ts.net:8443', 'https://tail1234.ts.net',
    'https://10.example.com', 'https://192.168.example.com', 'https://local.example.com', OWNER]) {
    assert.equal(keepableOrigin(origin), origin, origin)
  }
  for (const origin of ['http://box.tail1234.ts.net', 'http://claw.example.com', 'https://192.168.1.10',
    'https://[::1]', 'https://box.home.local', 'https://my-box.local', 'https://a.b.local', 'https://localhost',
    'https://127.0.0.1', 'https://claw', 'https://claw.example.com:0', 'not an address', '']) {
    assert.equal(keepableOrigin(origin), '', origin)
  }
})

// closest: on Android, a remembered IP gateway says why and opens only on Open in browser (test/boot.test.mjs); not extended because
//   that matches a few words of one notice, and this each notice's sentence by host and by keeper
test('the notice says why it opens outside, and what keeps it in the app only where that can work', () => {
  const http = (host) =>
    `${host} is reached over http, and on Android the app opens a gateway over http in your browser, outside the app.`
  const https = ' If it has an https address, enter that to keep it in the app.'
  const confirm = ' To keep it in the app, enter an https name it is served at, such as its Tailscale name, and confirm it.'
  for (const [origin, keeps, tail] of [
    ['http://my-box.local:10000', false, ''],
    ['http://my-box.local:10000', true, confirm],
    ['http://localhost:10000', true, confirm],
    ['http://box.tail1234.ts.net', true, https],
    ['http://box.tail1234.ts.net', false, ''],
    ['http://192.168.1.10:10000', true, confirm],
    ['http://192.168.1.10:10000', false, ''],
    ['http://box.home.local', true, confirm],
  ]) {
    assert.equal(outsideTheAppNotice(origin, { keeps }), http(new URL(origin).hostname) + tail, `${origin}, keeps ${keeps}`)
  }
  for (const [keeps, tail] of [[true, confirm], [false, '']]) {
    assert.equal(outsideTheAppNotice('https://192.168.1.10', { keeps }),
      '192.168.1.10 is an IP address, and on Android the app opens a gateway at an IP address in your browser, ' +
      `outside the app.${tail}`)
    assert.equal(outsideTheAppNotice('https://box.home.local', { keeps }),
      `box.home.local is not a name the app keeps inside it on Android, so it opens in your browser, outside the app.${tail}`)
  }
  assert.equal(outsideTheAppNotice('https://box.tail1234.ts.net'),
    'box.tail1234.ts.net is not a name the app keeps inside it on Android, so it opens in your browser, outside the app.')
  for (const origin of ['http://my-box.local:10000', 'http://localhost:10000', 'http://192.168.1.10:10000',
    'https://192.168.1.10', 'https://box.home.local']) {
    for (const keeps of [true, false]) {
      assert.doesNotMatch(outsideTheAppNotice(origin, { keeps }), /If it has an https address/,
        `${origin}: the app trusts no certificate a .local or loopback name can get, so no notice sends the owner to one`)
    }
  }
})
