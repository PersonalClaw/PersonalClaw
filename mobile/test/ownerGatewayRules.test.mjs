// The keeper's rules (native/android/OwnerGatewayRules.java), compiled and run beside Capacitor's
// own navigation-list matcher (HostMask.java from @capacitor/android), and the shell's guesses held
// to both. Needs a JDK: CI's runners have one, and there a missing javac fails rather than skips.
// closest: test/androidOriginRules.test.mjs; not extended because it runs the copy hook's
//   JavaScript, and these compile the keeper's Java rules beside Capacitor's HostMask, with a JDK
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import test, { after } from 'node:test'
import { fileURLToPath } from 'node:url'

import { originRuleOf } from '../scripts/androidOriginRules.mjs'
import {
  ANDROID_IN_APP_PATTERNS,
  keepableOrigin,
  matchesHostMask,
  normalizeGatewayUrl,
  opensOutsideTheApp,
  PUBLIC_NAME,
} from '../www/shell/network.mjs'

const RULES = fileURLToPath(new URL('../native/android/OwnerGatewayRules.java', import.meta.url))
const PROBE = fileURLToPath(new URL('./OwnerGatewayRulesProbe.java', import.meta.url))
const CAPACITOR = dirname(createRequire(import.meta.url).resolve('@capacitor/android/package.json'))
const CAPACITOR_JAVA = join(CAPACITOR, 'capacitor', 'src', 'main', 'java', 'com', 'getcapacitor')
const HOST_MASK = join(CAPACITOR_JAVA, 'util', 'HostMask.java')

const APP = 'https://localhost'
const LIST = ANDROID_IN_APP_PATTERNS.join(',')
const OWNER = 'https://claw.example.com'
/** The WebView origin rules Capacitor makes on Android (`Bridge.setAllowedOriginRules`): the shell's origin, then the list's. */
const ANDROID_RULES = [APP, ...ANDROID_IN_APP_PATTERNS.map(originRuleOf)]

const javac = spawnSync('javac', ['-version'], { encoding: 'utf8' })
const noJdk = javac.error || javac.status !== 0
const skip = noJdk && !process.env.CI ? 'no javac on this machine (CI runs it)' : false

let classes = ''
after(() => {
  if (classes) rmSync(classes, { recursive: true, force: true })
})

/** Each question (a list of fields) answered by the compiled rules, one answer a question. */
function ask(questions) {
  assert.ok(!noJdk, 'javac is needed to run the keeper`s rules')
  if (!classes) {
    classes = mkdtempSync(join(tmpdir(), 'pc-rules-'))
    const built = spawnSync('javac', ['-J-XX:-UsePerfData', '--release', '17', '-encoding', 'UTF-8', '-d', classes,
      RULES, PROBE, HOST_MASK], { encoding: 'utf8' })
    assert.equal(built.status, 0, built.stderr)
  }
  const run = spawnSync('java', ['-XX:-UsePerfData', '-cp', classes, 'dev.personalclaw.companion.OwnerGatewayRulesProbe'],
    { input: questions.map((q) => q.join('\t')).join('\n') + '\n', encoding: 'utf8' })
  assert.equal(run.status, 0, run.stderr)
  const answers = run.stdout.split('\n').slice(0, -1)
  assert.equal(answers.length, questions.length)
  return answers
}

/** Where the app loads each url: `[load, stays]`, with the shell at `app` and `kept` as the owner's origin. */
function loads(urls, { kept = '', app = APP } = {}) {
  return ask(urls.map((url) => ['load', url, app, kept, LIST])).map((line) => {
    const [load, , stays] = line.split(' ')
    return [load, stays === 'true']
  })
}

function expect(rows, options) {
  const got = loads(rows.map(([url]) => url), options)
  rows.forEach(([url, load, stays], i) => assert.deepEqual(got[i], [load, stays], url))
}

test('with nothing kept, every address over http opens in the browser, the shell`s own aside, whatever the host', { skip }, () => {
  expect([
    ['http://localhost:10000/#/companion', 'BROWSER', false],
    ['http://my-box.local:10000/#/companion', 'BROWSER', false],
    ['http://127.0.0.1:10000/', 'BROWSER', false],
    ['http://192.168.1.10:10000/', 'BROWSER', false],
    ['http://box.tail1234.ts.net/', 'BROWSER', false],
    ['HTTP://my-box.local/', 'BROWSER', false],
    ['http://example.com/', 'BROWSER', false],
    ['https://localhost/', 'OWN', true],
    ['https://localhost:10000/#/companion', 'OWN', true],
    ['data:text/html,hi', 'OWN', true],
  ])
  // A development build served over http by `cap run -l` is the shell's own origin.
  expect([['http://192.168.1.5:8100/', 'OWN', true], ['http://192.168.1.6:8100/', 'BROWSER', false]],
    { app: 'http://192.168.1.5:8100' })
})

test('the kept origin loads in the app, its host at any other scheme, port or user name nowhere', { skip }, () => {
  expect([
    ['https://claw.example.com/#/companion', 'APP', true],
    ['https://claw.example.com:443/pair?code=ABCD-2345', 'APP', true],
    ['https://CLAW.example.com/', 'APP', true],
    ['https://claw.example.com:8443/', 'NOWHERE', false],
    ['http://claw.example.com/', 'NOWHERE', false],
    ['https://me@claw.example.com/', 'NOWHERE', false],
    ['https://other.example.com/', 'LIST', false],
    ['https://claw.example.com.evil.example/', 'LIST', false],
    ['http://other.example.com/', 'BROWSER', false],
  ], { kept: OWNER })
  expect([['https://claw.example.com/', 'NOWHERE', false], ['https://claw.example.com:8443/', 'APP', true]],
    { kept: 'https://claw.example.com:8443' })
  expect([['https://claw.example.com/', 'LIST', false]])
})

test('no Tailscale name loads in the app unconfirmed: anyone can publish one, so only the confirmed one is kept', { skip }, () => {
  // A Funnel name, machine.tailnet.ts.net from any tailnet, is as public as any other host, with
  // a valid certificate, so no ts.net name is kept, and none is on Android's list either, which
  // is where Capacitor's bridge origin rules come from.
  expect([
    ['https://box.tail1234.ts.net/#/companion', 'LIST', false],
    ['https://pc-signin.tail4f2a1.ts.net/', 'LIST', false],
    ['https://box.tail1234.ts.net:8443/', 'LIST', false],
    ['https://tail1234.ts.net/', 'LIST', false],
    ['https://a.box.tail1234.ts.net/', 'LIST', false],
    ['https://my-box.local/', 'LIST', true],
    ['https://box.home.local/', 'LIST', false],
  ])
  expect([
    ['https://box.tail1234.ts.net/#/companion', 'APP', true],
    ['http://box.tail1234.ts.net/', 'NOWHERE', false],
    ['http://box.tail1234.ts.net:10000/', 'NOWHERE', false],
    ['https://box.tail1234.ts.net:8443/', 'NOWHERE', false],
    ['https://a.box.tail1234.ts.net/', 'LIST', false],
    ['http://a.box.tail1234.ts.net/', 'BROWSER', false],
  ], { kept: 'https://box.tail1234.ts.net' })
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
})

test('an address whose host the parser cannot read goes nowhere, over http or https', { skip }, () => {
  // java.net.URI reads no host in a name with an underscore, where Android's Uri may: a load
  // the keeper cannot place is refused, never taken for the app's own.
  const rows = [['https://a_b.example.com/', 'NOWHERE', false], ['http://a_b.example.com/', 'NOWHERE', false]]
  expect(rows)
  expect(rows, { kept: OWNER })
  expect([['data:text/html,hi', 'OWN', true], ['about:blank', 'OWN', true]])
})

test('the shell`s Android navigation-list match is Capacitor`s, label for label', { skip }, () => {
  const hosts = ['localhost', 'evil.localhost', '127.0.0.1', '127.0.0.10', '10.127.0.0.1', 'my-box.local',
    'MY-BOX.Local', 'box.home.local', 'local', '.local', 'my-box.local.', 'a..local', 'tail1234.ts.net',
    'box.tail1234.ts.net', 'ts.net', 'example.com', 'local.example.com']
  const pairs = ANDROID_IN_APP_PATTERNS.flatMap((mask) => hosts.map((host) => [mask, host]))
  const answers = ask(pairs.map(([mask, host]) => ['mask', mask, host]))
  pairs.forEach(([mask, host], i) => assert.equal(String(matchesHostMask(host, mask)), answers[i], `${host} by ${mask}`))
})

test('on Android with the keeper, the shell opens outside the app exactly what the app would not keep', { skip }, () => {
  const origins = ['https://my-box.local', 'https://box.home.local', 'https://box.tail1234.ts.net',
    'https://tail1234.ts.net:8443', 'https://a.box.tail1234.ts.net', 'https://localhost:8443', 'https://127.0.0.1:8443',
    'https://192.168.1.10', 'https://10.0.0.4:10000', 'http://my-box.local:10000', 'http://localhost:10000',
    'http://box.tail1234.ts.net', 'http://192.168.1.10:10000', OWNER, 'https://claw.example.com:8443',
    'https://example.com']
  for (const owner of ['', OWNER]) {
    const native = loads(origins.map((origin) => `${origin}/#/companion`), { kept: owner })
    origins.forEach((origin, i) => {
      assert.equal(opensOutsideTheApp(origin, 'android', { owner, keeper: true }), !native[i][1],
        `${origin} with ${owner || 'nothing'} kept: the app ${native[i][0]}`)
    })
  }
})

test('the keeper keeps exactly the origins the shell asks it to', { skip }, () => {
  const asked = ['claw.example.com', 'https://claw.example.com/', 'https://CLAW.Example.COM:8443/x?y#z',
    'https://сlaw.example.com', 'claw.example.com:443'].map((raw) => {
    try {
      normalizeGatewayUrl(raw)
    } catch (err) {
      assert.equal(err.code, 'NEEDS_CONFIRM', raw)
      return err.origin
    }
    assert.fail(`${raw} was not asked about`)
  })
  const refused = ['https://claw.example.com:0', 'https://claw.example.com:443', 'https://claw.example.com/',
    'http://claw.example.com', 'https://me@claw.example.com', 'https://Claw.example.com', 'https://192.168.1.1',
    'https://claw.example.com.', 'https://*.example.com', 'https://claw.example.com?x', 'https://claw.example.com#',
    'https://claw', 'https://claw.example.com:65536', 'https://claw.example.com:99999', 'https://claw.example.com:-1',
    ' https://claw.example.com', 'https://claw.example.com:08443']
  const answers = ask([...asked, ...refused].map((raw) => ['origin', raw]))
  assert.deepEqual(answers.slice(0, asked.length), asked)
  assert.deepEqual(answers.slice(asked.length), refused.map(() => 'null'))
})

test('a page at one of Capacitor`s own paths loads nowhere, at the shell`s host or any other', { skip }, () => {
  const rows = []
  for (const origin of ['https://localhost', 'https://my-box.local', 'https://127.0.0.1:10000', 'http://localhost', OWNER]) {
    for (const path of ['/_capacitor_content_/provider/x.html', '/_capacitor_file_/data/x.html',
      '/_capacitor_http_interceptor_/?u=https%3A%2F%2Fevil.example', '/_capacitor_https_interceptor_/x',
      '/%5Fcapacitor_file_/x', '/_CAPACITOR_FILE_/x']) {
      rows.push([origin + path, 'NOWHERE', false])
    }
  }
  expect(rows)
  expect(rows, { kept: OWNER })
  expect([['https://localhost/_capacitor_files/x', 'OWN', true], ['https://localhost/x/_capacitor_file_/', 'OWN', true]])
})

test('the keeper refuses every path Capacitor 8.6`s bridge names as one it serves', () => {
  const bridge = readFileSync(join(CAPACITOR_JAVA, 'Bridge.java'), 'utf8')
  const named = [...bridge.matchAll(/public static final String CAPACITOR_\w+_START = "([^"]+)";/g)].map((m) => m[1]).sort()
  assert.ok(named.length >= 3, named.join(', '))
  const listed = readFileSync(RULES, 'utf8').match(/CAPACITOR_PATHS = \{([^}]*)\}/)
  assert.ok(listed, 'OwnerGatewayRules.java lists no CAPACITOR_PATHS')
  assert.deepEqual([...listed[1].matchAll(/"([^"]+)"/g)].map((m) => m[1]).sort(), named)
})

test('only the shell`s own page passes for it: its scheme, host and port, at none of Capacitor`s paths', { skip }, () => {
  const rows = [
    ['https://localhost/', true],
    ['https://localhost', true],
    ['https://localhost/index.html?x=1#y', true],
    ['https://localhost/_capacitor_content_/provider/x.html', false],
    ['https://localhost/_capacitor_file_/data/x.html', false],
    ['https://localhost/%5Fcapacitor_content_/x', false],
    ['https://localhost:8443/', false],
    ['http://localhost/', false],
    ['https://me@localhost/', false],
    ['https://evil.localhost/', false],
    ['data:text/html,hi', false],
  ]
  const answers = ask(rows.map(([url]) => ['shell', url, APP]))
  rows.forEach(([url, shell], i) => assert.equal(answers[i], String(shell), url))
})

test('the keeper keeps no origin Capacitor`s bridge reaches, and the shell asks to confirm none', { skip }, () => {
  const origins = [OWNER, 'https://box.tail1234.ts.net', 'https://box.tail1234.ts.net:8443', 'https://10.example.com',
    'https://local.example.com', 'https://box.home.local', 'https://a.b.local', 'https://my-box.local',
    'https://xn--law-3ed.example.com']
  const answers = ask(origins.map((origin) => ['keep', origin, ANDROID_RULES.join(',')]))
  origins.forEach((origin, i) => {
    assert.equal(answers[i], keepableOrigin(origin) || 'null', origin)
  })
  assert.deepEqual(answers.slice(0, 5), origins.slice(0, 5))
})

test('a rule that reaches every page, or one the WebView would refuse so Capacitor bridges every page, leaves nothing kept', { skip }, () => {
  const rows = [
    [['*'], 'null'],
    [['https://a/b'], 'null'],
    [['https://*.*.example.com'], 'null'],
    [['https://a*.example.com'], 'null'],
    [['ht*ps://example.com'], 'null'],
    [['ftp://example.com'], 'null'],
    [['https://'], 'null'],
    [['example.com'], 'null'],
    [['https://example.com:x'], 'null'],
    [['https://claw.example.com:8443'], 'null'],
    [['HTTPS://CLAW.example.com'], 'null'],
    [['https://*.example.com'], 'null'],
    [['https://*.claw.example.com'], 'null'],
    [['http://claw.example.com'], OWNER],
    [['https://*.ample.com', 'https://claw.example.co'], OWNER],
    [['app://'], OWNER],
    [[], OWNER],
  ]
  const answers = ask(rows.map(([rules]) => ['keep', OWNER, rules.join(',')]))
  rows.forEach(([rules, kept], i) => assert.equal(answers[i], kept, rules.join(', ') || 'no rules'))
})

test('the public-name rule is written once, and the keeper holds the same one', () => {
  const java = readFileSync(RULES, 'utf8')
  assert.doesNotMatch(java, /TAILNET_NAME/)
  for (const [name, rx] of [['PUBLIC_NAME', PUBLIC_NAME]]) {
    const quoted = java.match(new RegExp(`${name} = Pattern\\.compile\\(\\s*"((?:[^"\\\\]|\\\\.)*)"\\s*\\)`))
    assert.ok(quoted, `OwnerGatewayRules.java compiles no ${name}`)
    assert.equal(quoted[1].replace(/\\\\/g, '\\'), rx.source, name)
  }
})
