// The keeper (native/android/OwnerGatewayPlugin.java) run in a bridge and a WebView made of test
// stubs (test/keeper-stubs), which make for each kind of main-frame load the calls Android's WebView
// makes: a link, a form post, a redirect of either, a load from native code, Back, Forward and a
// reload are each held to the keeper's rules. Which calls a phone's WebView makes, and in what order,
// is the stubs' premise (keeper-stubs/android/webkit/WebView.java), and only a phone proves it.
// Capacitor's part is held to its own sources. Needs a JDK, as ownerGatewayRules.test.mjs does.
// closest: Android's list is exactly the shell's in-app hosts, and every rule of it is accepted (test/androidOriginRules.test.mjs); not extended because
// that runs the hook's androidNavigation over the config's list, and this runs the plugin in a bridge, with the calls a WebView makes for each load
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, readdirSync, readFileSync, rmSync, statSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import test, { after } from 'node:test'
import { fileURLToPath } from 'node:url'

import { ANDROID_IN_APP_PATTERNS } from '../www/shell/network.mjs'

const here = (path) => fileURLToPath(new URL(path, import.meta.url))
const PLUGIN = here('../native/android/OwnerGatewayPlugin.java')
const RULES = here('../native/android/OwnerGatewayRules.java')
const PROBE = here('./OwnerGatewayKeeperProbe.java')
const STUBS = here('./keeper-stubs')
const CAPACITOR = join(dirname(createRequire(import.meta.url).resolve('@capacitor/android/package.json')),
  'capacitor', 'src', 'main', 'java', 'com', 'getcapacitor')
const NODE_MODULES = dirname(dirname(dirname(createRequire(import.meta.url).resolve('@capacitor/android/package.json'))))

const APP = 'https://localhost'
const LIST = ANDROID_IN_APP_PATTERNS.join(',')
const OWNER = 'https://claw.example.com'

const javac = spawnSync('javac', ['-version'], { encoding: 'utf8' })
const noJdk = javac.error || javac.status !== 0
const skip = noJdk && !process.env.CI ? 'no javac on this machine (CI runs it)' : false

function javaFiles(folder) {
  return readdirSync(folder).flatMap((name) => {
    const path = join(folder, name)
    return statSync(path).isDirectory() ? javaFiles(path) : name.endsWith('.java') ? [path] : []
  }).sort()
}

let classes = ''
after(() => {
  if (classes) rmSync(classes, { recursive: true, force: true })
})

/** Runs one app session: each command (a list of fields) answered by the keeper's probe, one answer a command. */
function session(commands, { start = false } = {}) {
  assert.ok(!noJdk, 'javac is needed to run the keeper')
  if (!classes) {
    classes = mkdtempSync(join(tmpdir(), 'pc-keeper-'))
    const built = spawnSync('javac', ['-J-XX:-UsePerfData', '--release', '17', '-encoding', 'UTF-8', '-d', classes,
      ...javaFiles(STUBS), PLUGIN, RULES, join(CAPACITOR, 'util', 'HostMask.java'), PROBE], { encoding: 'utf8' })
    assert.equal(built.status, 0, built.stderr)
  }
  const lines = [['app', APP, LIST], ...commands]
  const run = spawnSync('java', ['-XX:-UsePerfData', '-cp', classes, 'dev.personalclaw.companion.OwnerGatewayKeeperProbe'],
    { input: lines.map((c) => c.join('\t')).join('\n') + '\n', encoding: 'utf8' })
  assert.equal(run.status, 0, run.stderr)
  const answers = run.stdout.split('\n').slice(0, -1)
  assert.equal(answers.length, lines.length, run.stdout)
  return start ? answers : answers.slice(1)
}

/** A load's answer as fields: `showing`, and `sent`, `shown`, `finished`, `browser`, `said` as lists. */
function parsed(answer) {
  const fields = Object.fromEntries(answer.split(' | ').map((part) => {
    const at = part.indexOf('=')
    return [part.slice(0, at), part.slice(at + 1)]
  }))
  const list = (text, by) => (text ? text.split(by) : [])
  return {
    showing: fields.showing,
    sent: list(fields.sent, ', '),
    shown: list(fields.shown, ', '),
    finished: list(fields.finished, ', '),
    browser: list(fields.browser, ', '),
    said: list(fields.said, ' / '),
    behind: Number(fields.behind),
  }
}

/** The answer to a load made from a private gateway's page, with the owner's origin kept. */
function fromGateway(command) {
  const [, , load] = session([
    ['keep', OWNER],
    ['link', 'https://my-box.local:10000/#/companion'],
    command,
  ])
  return parsed(load)
}

const PRIVATE = 'https://my-box.local:10000/#/companion'
// Each target: may it show in the app, and where a link to it goes when it may not.
const TARGETS = [
  ['https://my-box.local:10000/x', true],
  ['https://127.0.0.1:10000/x', true],
  [`${OWNER}/#/companion`, true],
  ['http://my-box.local:10000/x', false, 'browser'],
  ['http://127.0.0.1:10000/x', false, 'browser'],
  ['http://claw.example.com/x', false, 'nowhere'],
  ['https://claw.example.com:8443/x', false, 'nowhere'],
  ['https://other.example.com/x', false, 'browser'],
  ['https://192.168.1.10:10000/x', false, 'browser'],
  // Anyone can publish a Tailscale name with Funnel, so the app keeps none.
  ['https://box.tail1234.ts.net/x', false, 'browser'],
  ['https://tail1234.ts.net/x', false, 'browser'],
  [`${APP}/_capacitor_content_/provider/x.html`, false, 'files'],
  ['https://my-box.local:10000/_capacitor_file_/data/x.html', false, 'files'],
]
const NOWHERE = `PersonalClaw opens claw.example.com only at ${OWNER}, the address you confirmed. Enter another ` +
  'on the connect page to change it.'
const FILES = 'PersonalClaw does not open this address: it is one the app uses for its own files.'

test('a link the page follows shows a page the keeper keeps, and sends any other to the browser or nowhere', { skip }, () => {
  for (const [url, stays, otherwise] of TARGETS) {
    const got = fromGateway(['link', url])
    if (stays) {
      assert.equal(got.showing, url, url)
      assert.deepEqual(got.sent, url.startsWith(APP) ? [] : [`GET ${url}`], url)
      assert.deepEqual(got.browser, [], url)
      assert.deepEqual(got.finished, [url], url)
      continue
    }
    assert.equal(got.showing, PRIVATE, url)
    assert.deepEqual(got.sent, [], url)
    assert.deepEqual([got.shown, got.finished], [[], []], url)
    if (otherwise === 'browser') assert.equal(got.browser.length, 1, url)
    else assert.deepEqual(got.said, [otherwise === 'files' ? FILES : NOWHERE], url)
  }
})

test('a form post, a load from native code and a 302 or 303 redirect of either send nothing the keeper would not keep', { skip }, () => {
  for (const [url, stays] of TARGETS) {
    const loads = [
      ['post', url],
      ['load', url],
      ['link', 'https://my-box.local:10000/go', `302 ${url}`],
      ['post', 'https://my-box.local:10000/go', `303 ${url}`],
    ]
    for (const command of loads) {
      const got = fromGateway(command)
      const what = command.join(' ')
      if (stays) {
        assert.equal(got.showing, url, what)
        continue
      }
      assert.ok(!got.sent.some((line) => line.endsWith(` ${url}`)), `${what}: sent ${got.sent}`)
      assert.ok(!got.shown.includes(`${url} network`), `${what}: shown ${got.shown}`)
      assert.ok(!got.finished.includes(url), `${what}: finished ${got.finished}`)
      assert.notEqual(got.showing, url, what)
      assert.ok([APP + '/', APP, PRIVATE].includes(got.showing), `${what}: showing ${got.showing}`)
    }
  }
})

test('a refused request never reaches the network, and the app says so once and goes back to its page', { skip }, () => {
  const got = fromGateway(['post', 'http://my-box.local:10000/login'])
  assert.deepEqual(got.sent, [])
  assert.deepEqual(got.shown, ['http://my-box.local:10000/login refused', `${APP} app`])
  assert.deepEqual(got.finished, [APP])
  assert.equal(got.showing, APP)
  assert.deepEqual(got.said, ['PersonalClaw does not open my-box.local in the app. Open it in your browser.'])
})

test('each refusal says what opens the address in the app, and only where something can', { skip }, () => {
  const keepable = (host) => `PersonalClaw does not open ${host} in the app. To open your own gateway there, enter its ` +
    'https address on the connect page.'
  const browser = (host) => `PersonalClaw does not open ${host} in the app. Open it in your browser.`
  for (const [load, said] of [
    [['load', 'https://other.example.com/x'], keepable('other.example.com')],
    [['load', 'https://box.tail1234.ts.net/x'], keepable('box.tail1234.ts.net')],
    [['post', 'http://box.tail1234.ts.net/x'], 'PersonalClaw does not open box.tail1234.ts.net over http. If it has an ' +
      'https address, enter that on the connect page to open it in the app.'],
    [['load', 'https://192.168.1.10:10000/x'], browser('192.168.1.10')],
    [['post', 'http://192.168.1.10:10000/x'], browser('192.168.1.10')],
    [['load', 'https://box.home.local/x'], browser('box.home.local')],
    [['load', 'https://a_b.example.com/x'], 'PersonalClaw does not open this address: it cannot read the host name in it.'],
  ]) {
    assert.deepEqual(fromGateway(load).said, [said], load.join(' '))
  }
  const [, , old] = session([['webview', 'old'], ['link', PRIVATE], ['load', 'https://other.example.com/x']])
  assert.deepEqual(parsed(old).said, [browser('other.example.com')], 'a phone that keeps no public host')
})

test('a page at one of Capacitor`s own paths is refused, and would not pass for the shell if it showed', { skip }, () => {
  const PAGE = `${APP}/_capacitor_content_/provider/x.html`
  const answers = session([
    ['keep', OWNER],
    ['link', `${OWNER}/#/companion`],
    ['link', PAGE],
    ['load', `${APP}/`],
    ['saved'],
    ['at', PAGE],
    ['confirm', 'https://evil.example.com', 'last'],
    ['saved'],
    ['load', `${APP}/`],
    ['saved'],
  ])
  const link = parsed(answers[2])
  assert.deepEqual([link.showing, link.sent, link.said], [`${OWNER}/#/companion`, [], [FILES]])
  assert.match(answers[4], /^resolved \{ask=[0-9a-f-]{36}, /)
  assert.equal(answers[6], REFUSED, 'the word the shell was given does not ask from that page')
  assert.equal(answers[7], REFUSED)
  assert.match(answers[9], /^resolved \{ask=[0-9a-f-]{36}, from=, keeps=true, origin=https:\/\/claw\.example\.com, refused=, sent=\}$/)
})

test('a frame or a request at Capacitor`s own paths is refused at any host and from any page, the app`s own included', { skip }, () => {
  const answers = session([
    ['keep', OWNER],
    ['link', `${OWNER}/#/companion`],
    ['frame', `${APP}/_capacitor_file_/data/user/0/x.html`],
    ['frame', `${APP}/_Capacitor_Content_/provider/x.html`],
    ['frame', 'https://127.0.0.1/_capacitor_file_/x'],
    ['frame', 'https://my-box.local:10000/_capacitor_http_interceptor_?u=x'],
    ['frame', `${APP}/shell/boot.mjs`],
    ['frame', 'https://cdn.example.com/x.js'],
    ['link', PRIVATE],
    ['frame', `${APP}/_capacitor_file_/x`],
    ['load', `${APP}/`],
    ['frame', `${APP}/_capacitor_file_/x`],
  ])
  assert.deepEqual(answers.slice(2, 6), Array(4).fill('frame refused'), 'from the kept public page')
  assert.deepEqual(answers.slice(6, 8), ['frame app', 'frame sent'], 'any other request is Capacitor`s as before')
  assert.equal(answers[9], 'frame refused', 'from a private gateway`s page')
  assert.equal(answers[11], 'frame refused', 'from the app`s own page, which asks for none of them')
})

test('a frame that a redirect sends to another app gets no page-redirect notice, and the shell`s next start is told nothing, on a gateway`s page or the app`s own', { skip }, () => {
  const EMBED = 'https://my-box.local:10000/embed'
  const [, , mailto, intent, , next] = session([
    ['keep', OWNER],
    ['link', PRIVATE],
    ['framelink', EMBED, '302 mailto:owner@example.com'],
    ['framelink', EMBED, '302 intent://scan/#Intent;scheme=zxing;end'],
    ['restart'],
    ['saved'],
  ])
  const [, , own, told] = session([
    ['keep', OWNER],
    ['load', `${APP}/`],
    ['framelink', EMBED, '302 mailto:owner@example.com'],
    ['saved'],
  ])
  const nothing = /^resolved \{ask=[0-9a-f-]{36}, from=, keeps=true, origin=https:\/\/claw\.example\.com, refused=, sent=\}$/
  assert.match(told, nothing, 'a frame`s redirect on the app`s own page, where the shell`s own would be kept, is not kept for its next start')
  assert.match(next, nothing, 'nor one on a gateway`s page, after a restart')
  for (const [answer, where] of [[parsed(mailto), 'mailto:'], [parsed(intent), 'intent:']]) {
    assert.equal(answer.showing, PRIVATE, `the gateway's page stays showing: ${where}`)
    assert.deepEqual(answer.said, [], `the redirect of a frame, not of a page, says nothing: ${where}`)
    assert.deepEqual([answer.shown, answer.sent], [[], []], `and starts no page: ${where}`)
    assert.equal(answer.browser.length, 1, `Capacitor's own client hands it to the other app: ${where}`)
  }
  assert.deepEqual([parsed(own).said, parsed(own).browser.length], [[], 1],
    'vacuity floor: on the app`s own page, which on a phone holds no frame, the frame`s redirect goes to the other app and says nothing')
})

test('a request at Capacitor`s paths is refused whichever page Android has said started, in any order of its calls', { skip }, () => {
  const FILE = `${APP}/_capacitor_file_/x`
  const OWN = `${APP}/shell/boot.mjs`
  const answers = session([
    ['keep', OWNER],
    ['frame', FILE],
    ['frame', OWN],
    ['begin', `${OWNER}/#/companion`],
    ['begin', `${APP}/`],
    ['frame', FILE],
    ['frame', OWN],
    ['link', `${OWNER}/#/companion`],
    ['begin', `${APP}/`],
    ['frame', FILE],
    ['load', `${APP}/`],
    ['frame', FILE],
  ])
  assert.deepEqual([answers[2], answers[6]], ['frame app', 'frame app'], 'vacuity floor: the app`s own files are served')
  assert.equal(answers[1], 'frame refused', 'from the app`s own page')
  assert.deepEqual([answers[3], answers[4]], ['begin sent', 'begin app'])
  assert.equal(answers[5], 'frame refused', 'a page that asked for the kept page and then the app`s own, neither started')
  assert.equal(answers[9], 'frame refused', 'the kept page, with the app`s page asked for and not started yet')
  assert.equal(answers[11], 'frame refused', 'the app`s own page once it has started')
})

test('a page that pushes a Capacitor path while the app loads its page again gets no word and no dialog', { skip }, () => {
  const answers = session([
    ['saved'],
    ['push', `${APP}/_capacitor_file_/x`],
    ['at', `${APP}/`],
    ['confirm', 'https://evil.example.com', 'last'],
    ['saved'],
    ['confirms'],
  ])
  assert.match(answers[0], /^resolved \{ask=[0-9a-f-]{36}, /)
  assert.equal(answers[1], `pushed ${APP}/_capacitor_file_/x | said=${FILES}`)
  assert.equal(answers[3], REFUSED, 'the URL of the load to come is not the page showing')
  assert.equal(answers[4], REFUSED)
  assert.equal(answers[5], `${REFUSED} | showing=0`)
})

test('a redirect of a page to an address the app does not open goes outside the app, and the app says why', { skip }, () => {
  const SIGN_IN = (host) => `A page sent the app to an address at ${host} that it does not open, so it asked the ` +
    'phone to open it outside the app. A sign-in there does not sign the app in.'
  for (const hop of ['302 https://login.example.com/sso?next=x', '303 http://login.example.com/sso']) {
    const [, sent] = session([['keep', OWNER], ['link', `${OWNER}/#/companion`, hop]])
    const got = parsed(sent)
    assert.deepEqual([got.showing, got.sent, got.shown], [APP, [`GET ${OWNER}/#/companion`], []], hop)
    assert.equal(got.browser.length, 1, hop)
    assert.deepEqual(got.said, [SIGN_IN('login.example.com')], hop)
  }
  const [, lan] = session([['keep', OWNER], ['link', `${OWNER}/#/companion`, '302 http://my-box.local:10000/']])
  assert.deepEqual(parsed(lan).said, [SIGN_IN('my-box.local')],
    'a host the app opens over https is not said to be one it does not open, only that address')
  const [, port] = session([['keep', OWNER], ['link', `${OWNER}/#/companion`, '302 https://claw.example.com:8443/']])
  assert.deepEqual(parsed(port).said, [NOWHERE], 'a refusal is said once')
  const [, , plain] = session([['keep', OWNER], ['link', PRIVATE], ['link', 'https://other.example.com/x']])
  assert.deepEqual([parsed(plain).browser.length, parsed(plain).said], [1, []], 'a link the page follows says nothing')
  const APP_OPENS = 'A page sent the app to an address for another app, so it asked the phone to open it ' +
    'outside the app.'
  for (const hop of ['302 mailto:owner@example.com', '302 market://details?id=x']) {
    const [, other] = session([['keep', OWNER], ['link', `${OWNER}/#/companion`, hop]])
    assert.deepEqual(parsed(other).said, [APP_OPENS], `${hop}: an address for another app is named as what it is`)
  }
})

test('after a redirect of the app`s own connect to a sign-in elsewhere, its next start is told where it went, so it need not go again', { skip }, () => {
  const answers = session([
    ['keep', OWNER],
    ['link', `${OWNER}/#/companion`, '302 https://login.example.com/sso?next=x'],
    ['restart'],
    ['saved'],
    ['saved'],
    ['restart'],
    ['saved'],
  ])
  assert.equal(parsed(answers[1]).browser.length, 1)
  assert.match(answers[3],
    /^resolved \{ask=[0-9a-f-]{36}, from=https:\/\/claw\.example\.com, keeps=true, origin=https:\/\/claw\.example\.com, refused=, sent=login\.example\.com\}$/,
    'where it went is kept with the site of the connect it came from')
  assert.match(answers[4], /from=, keeps=true, origin=https:\/\/claw\.example\.com, refused=, sent=\}$/, 'told once')
  assert.match(answers[6], /from=, keeps=true, origin=https:\/\/claw\.example\.com, refused=, sent=\}$/, 'and not again after a start')
  const market = session([['keep', OWNER], ['link', `${OWNER}/#/companion`, '302 market://details?id=x'], ['saved']])
  assert.match(market[2], /refused=, sent=market:\}$/, 'an address for another app is kept as its scheme')
})

test('the site a record is kept with is the scheme, host and port of the app`s connect alone, never its path or code', { skip }, () => {
  const login = '302 https://login.example.com/sso'
  const pair = session([['link', 'https://my-box.local:10000/pair?code=ABCD-EFGH#x', login], ['saved']])
  assert.equal(parsed(pair[0]).browser.length, 1, 'vacuity floor: the redirect opened outside the app')
  assert.match(pair[1], /from=https:\/\/my-box\.local:10000, keeps=true, origin=, refused=, sent=login\.example\.com\}$/)
  assert.doesNotMatch(pair[1], /ABCD|pair|#/, 'no pairing code, path or fragment is kept')
  const port = session([['keep', OWNER], ['link', 'https://claw.example.com:443/#/companion', login], ['saved']])
  assert.match(port[2], /from=https:\/\/claw\.example\.com:443, /,
    'a port is kept as the request names it; Chromium drops a default one first, and the shell reads either form as one origin')
  const later = session([
    ['keep', OWNER],
    ['link', `${OWNER}/#/companion`, login],
    ['link', 'https://my-box.local:10000/#/companion', login],
    ['saved'],
  ])
  assert.match(later[3], /from=https:\/\/my-box\.local:10000, .*sent=login\.example\.com\}$/, 'the later connect`s site replaces the earlier one')
  const stopped = session([
    ['keep', OWNER],
    ['link', PRIVATE],
    ['post', 'https://my-box.local:10000/go', '307 https://other.example.com/x'],
    ['saved'],
  ])
  assert.match(stopped[3], /from=https:\/\/my-box\.local:10000, .*refused=other\.example\.com, sent=\}$/,
    'a page a gateway`s own page loads, and the app stops, is kept with the site of the connect to that gateway')
  const early = session([
    ['keep', OWNER],
    ['link', PRIVATE],
    ['load', `${APP}/`],
    ['at', PRIVATE],
    ['link', 'https://127.0.0.1:10000/#/companion'],
    ['post', 'https://127.0.0.1:10000/go', '307 https://other.example.com/x'],
    ['saved'],
  ])
  assert.equal(early[3], `at ${PRIVATE}`, 'vacuity floor: a page has committed whose start Android has not yet reported')
  assert.equal(parsed(early[4]).showing, 'https://127.0.0.1:10000/#/companion', 'vacuity floor: that page`s own load showed in the app')
  assert.match(early[6], /from=https:\/\/my-box\.local:10000, .*refused=other\.example\.com, sent=\}$/,
    'a load a page starts before Android has said it started is not taken for the shell`s connect')
  const unasked = session([['load', 'https://other.example.com/x'], ['saved']])
  assert.match(unasked[1], /from=, .*refused=other\.example\.com, sent=\}$/,
    'a stop before the app`s page has connected anywhere is kept with no site, which the shell reads as its own gateway`s')
})

test('a redirect to a sign-in from a gateway`s own page is not taken for the app`s connect, and its next start connects', { skip }, () => {
  const answers = session([
    ['keep', OWNER],
    ['link', `${OWNER}/#/companion`],
    ['link', `${OWNER}/connect/google`, '302 https://accounts.google.com/o/oauth2/auth?x=1'],
    ['restart'],
    ['saved'],
  ])
  assert.equal(parsed(answers[1]).showing, `${OWNER}/#/companion`, 'vacuity floor: the kept page shows')
  assert.equal(parsed(answers[2]).browser.length, 1, 'the sign-in opens in the browser')
  assert.match(answers[4], /, refused=, sent=\}$/, 'nothing was stopped, and the shell`s own connect went nowhere else')
})

test('once another page shows in the app, what the shell`s next start would be told is dropped, so it connects as usual', { skip }, () => {
  const WWW = 'https://www.claw.example.com'
  const went = ['link', `${OWNER}/#/companion`, `302 ${WWW}/`]
  const kept = session([['keep', OWNER], went, ['keep', WWW], ['load', `${WWW}/#/companion`], ['restart'], ['saved']])
  assert.equal(parsed(kept[3]).showing, `${WWW}/#/companion`, 'vacuity floor: the host the connect went to, once kept, shows')
  assert.match(kept[5], /, refused=, sent=\}$/, 'a page shown in the app drops it, however it came to show')
  const shell = session([['keep', OWNER], went, ['load', `${APP}/`], ['saved']])
  assert.match(shell[3], /, refused=, sent=www\.claw\.example\.com\}$/, 'the app`s own page showing again keeps it')
  const stopped = session([
    ['keep', OWNER],
    ['link', PRIVATE],
    ['post', 'https://my-box.local:10000/go', '307 https://other.example.com/x'],
    ['load', PRIVATE],
    ['restart'],
    ['saved'],
  ])
  assert.equal(parsed(stopped[2]).showing, APP, 'vacuity floor: the page was stopped and the app went back to its page')
  assert.equal(parsed(stopped[3]).showing, PRIVATE)
  assert.match(stopped[5], /, refused=, sent=\}$/, 'a stopped host is dropped as well once another page shows')
})

test('a new connect from the app`s own page drops what an earlier one left for its next start, wherever the new one goes', { skip }, () => {
  const WWW = 'https://www.claw.example.com'
  const went = ['link', `${OWNER}/#/companion`, `302 ${WWW}/`]
  const lan = 'http://192.168.1.5:10000/#/companion'
  const browser = session([['keep', OWNER], went, ['link', lan], ['restart'], ['saved']])
  assert.deepEqual([parsed(browser[2]).showing, parsed(browser[2]).browser.length], [APP, 1],
    'vacuity floor: a gateway over http opens in the browser, and the app`s page stays')
  assert.match(browser[4], /, refused=, sent=\}$/,
    'a connect to a gateway that opens outside the app drops it, so no start names the gateway from before')
  const local = session([['keep', OWNER], went, ['link', PRIVATE], ['restart'], ['saved']])
  assert.equal(parsed(local[2]).showing, PRIVATE)
  assert.match(local[4], /from=, keeps=true, origin=https:\/\/claw\.example\.com, refused=, sent=\}$/,
    'a connect to a gateway that shows in the app drops it, and the site of the connect it came after')
  const nowhere = session([['keep', OWNER], went, ['link', 'https://claw.example.com:8443/#/companion'], ['restart'], ['saved']])
  assert.deepEqual(parsed(nowhere[2]).said, [NOWHERE], 'vacuity floor: the app opens that address nowhere')
  assert.match(nowhere[4], /, refused=, sent=\}$/, 'a connect the app refuses drops it too')
  const again = session([['keep', OWNER], went, went, ['restart'], ['saved']])
  assert.match(again[4], /, refused=, sent=www\.claw\.example\.com\}$/, 'a connect redirected again keeps where it went this time')
  const stop = session([
    ['keep', OWNER],
    ['link', PRIVATE],
    ['post', 'https://my-box.local:10000/go', '307 https://other.example.com/x'],
    ['link', lan],
    ['restart'],
    ['saved'],
  ])
  assert.equal(parsed(stop[3]).browser.length, 1)
  assert.match(stop[5], /, refused=, sent=\}$/, 'a stopped host is dropped by a new connect as well')
})

test('a stopped page`s own next change of address keeps the stop it caused, so the app does not bounce back into it', { skip }, () => {
  const answers = session([
    ['keep', OWNER],
    ['link', `${OWNER}/#/companion`],
    ['push', `${OWNER}/_capacitor_file_/x`],
    ['push', `${OWNER}/#/companion`],
    ['restart'],
    ['saved'],
  ])
  assert.equal(answers[2], `pushed ${OWNER}/_capacitor_file_/x | said=${FILES}`, 'vacuity floor: the push was stopped')
  assert.match(answers[5], /, refused=claw\.example\.com, sent=\}$/,
    'the page`s change of address before the app is back does not drop the stop, so the next start does not reconnect')
  const link = session([
    ['keep', OWNER],
    ['link', `${OWNER}/#/companion`],
    ['push', `${OWNER}/_capacitor_file_/x`],
    ['link', `${OWNER}/#/companion`],
    ['restart'],
    ['saved'],
  ])
  assert.deepEqual(parsed(link[3]).shown, [`${OWNER}/#/companion network`, `${APP} app`],
    'vacuity floor: the stopped page`s load showed, so the keeper held it, and only then did the app`s page come back')
  assert.match(link[5], /, refused=claw\.example\.com, sent=\}$/, 'nor does a load the stopped page starts before the app is back')
  for (const other of ['about:blank', `blob:${OWNER}/0f5c`]) {
    const kept = session([
      ['keep', OWNER],
      ['link', `${OWNER}/#/companion`],
      ['push', `${OWNER}/_capacitor_file_/x`],
      ['push', other],
      ['push', `${OWNER}/#/companion`],
      ['restart'],
      ['saved'],
    ])
    assert.match(kept[6], /, refused=claw\.example\.com, sent=\}$/,
      `${other}: only the app's own page ends the way back from a stop, not another page the app keeps`)
  }
  const back = session([
    ['keep', OWNER],
    ['link', `${OWNER}/#/companion`],
    ['push', `${OWNER}/_capacitor_file_/x`],
    ['load', `${APP}/`],
    ['load', `${OWNER}/#/companion`],
    ['restart'],
    ['saved'],
  ])
  assert.equal(parsed(back[4]).showing, `${OWNER}/#/companion`)
  assert.match(back[6], /, refused=, sent=\}$/, 'once the app is back on its page, a page that shows drops the stop again')
})

test('a post redirected with 307 or 308 to a page the keeper would not keep is sent with its body, then stopped', { skip }, () => {
  // Android passes a redirect's request to no client call, and a 307 or 308 keeps a post a post, so
  // the redirected post leaves the phone, body and all; Android 9 and later refuse it over http
  // themselves. Its page is held once it shows, and the app goes back to its own.
  for (const code of ['307', '308']) {
    for (const [url] of TARGETS.filter(([, s]) => !s)) {
      const got = fromGateway(['post', 'https://my-box.local:10000/go', `${code} ${url}`])
      const what = `${code} ${url}`
      assert.deepEqual(got.sent, ['POST https://my-box.local:10000/go', `POST ${url}`], what)
      assert.deepEqual(got.shown, [`${url} network`, `${APP} app`], what)
      assert.deepEqual(got.finished, [APP], what)
      assert.equal(got.showing, APP, what)
      assert.equal(got.said.length, 1, what)
    }
  }
})

test('Back, Forward and a reload show a page again from the history, and every one is held', { skip }, () => {
  const OTHER = 'https://127.0.0.1:10000/x'
  const [, , back, forward, reload] = session([
    ['link', PRIVATE],
    ['link', OTHER],
    ['back'],
    ['forward'],
    ['reload'],
  ]).map(parsed)
  assert.deepEqual([back.showing, back.sent, back.shown], [PRIVATE, [], [`${PRIVATE} network`]])
  assert.deepEqual([forward.showing, forward.sent], [OTHER, []])
  assert.deepEqual([reload.showing, reload.sent], [OTHER, [`GET ${OTHER}`]])
})

test('Back, Forward and a reload to an entry the keeper no longer keeps are held, and the app goes back to its page', { skip }, () => {
  const OLD = `${OWNER}/#/companion`
  for (const change of [['keep', 'https://claw2.example.com'], ['webview', 'old']]) {
    const what = change.join(' ')
    const [, , , , , back] = session([['keep', OWNER], ['link', PRIVATE], ['link', OLD], ['link', PRIVATE], change, ['back']])
      .map((answer) => (answer.startsWith('showing=') ? parsed(answer) : answer))
    assert.deepEqual([back.showing, back.finished, back.behind, back.sent], [APP, [APP], 0, []], `Back, ${what}`)
    assert.equal(back.said.length, 1, `Back, ${what}`)
    const [, , , , forward] = session([['keep', OWNER], ['link', OLD], ['back'], change, ['forward']])
      .map((answer) => (answer.startsWith('showing=') ? parsed(answer) : answer))
    assert.deepEqual([forward.showing, forward.finished, forward.behind], [APP, [APP], 0], `Forward, ${what}`)
    const [, , , reload] = session([['keep', OWNER], ['link', OLD], change, ['reload']])
      .map((answer) => (answer.startsWith('showing=') ? parsed(answer) : answer))
    assert.deepEqual([reload.showing, reload.sent, reload.finished], [APP, [], [APP]], `reload, ${what}`)
    assert.deepEqual(reload.shown, [`${OLD} refused`, `${APP} app`], `reload, ${what}`)
  }
})

test('after a refusal the history holds the app`s page alone, so Back reopens nothing and leaves the app', { skip }, () => {
  const loads = [
    ['post', 'http://my-box.local:10000/login'],
    ['post', 'https://my-box.local:10000/go', '307 https://other.example.com/x'],
    ['load', 'https://claw.example.com:8443/'],
  ]
  for (const load of loads) {
    const [, , refused, back, forward] = session([['keep', OWNER], ['link', PRIVATE], load, ['back'], ['forward']]).map(parsed)
    assert.deepEqual([refused.showing, refused.behind, refused.finished], [APP, 0, [APP]], load.join(' '))
    assert.deepEqual([back.showing, back.shown, back.sent], [APP, [], []], load.join(' '))
    assert.deepEqual([forward.showing, forward.shown], [APP, []], load.join(' '))
  }
})

test('after a refusal the app`s page is told once which host was stopped, so it need not reconnect into it', { skip }, () => {
  // A remembered gateway whose page makes a refused load by itself would otherwise bounce the
  // owner between it and the app's page, which connects to it again at every start.
  const answers = session([
    ['keep', OWNER],
    ['link', PRIVATE],
    ['post', 'https://my-box.local:10000/go', '307 https://other.example.com/x'],
    ['saved'],
    ['saved'],
    ['link', PRIVATE],
    ['post', 'https://my-box.local:10000/go', '307 https://other.example.com/x'],
    ['restart'],
    ['saved'],
  ])
  assert.match(answers[3],
    /^resolved \{ask=[0-9a-f-]{36}, from=https:\/\/my-box\.local:10000, keeps=true, origin=https:\/\/claw\.example\.com, refused=other\.example\.com, sent=\}$/)
  assert.match(answers[4], /^resolved \{ask=[0-9a-f-]{36}, from=, keeps=true, origin=https:\/\/claw\.example\.com, refused=, sent=\}$/)
  assert.match(answers[8], /from=https:\/\/my-box\.local:10000, .*refused=other\.example\.com, sent=\}$/, 'the next start of the app is told too')
})

test('without the web message listener, or with the legacy bridge, the keeper keeps no public origin', { skip }, () => {
  // Capacitor then adds its bridge to every page (addJavascriptInterface), the public one
  // included, so the owner's origin opens in the browser like any other public host.
  const [saved] = session([['keep', OWNER], ['saved']]).slice(1)
  assert.match(saved, /, keeps=true, origin=https:\/\/claw\.example\.com, /, 'the control keeps it')
  for (const old of [['webview', 'old'], ['bridge', 'legacy']]) {
    const [, , said, asked, , owner, port] = session([
      ['keep', OWNER],
      old,
      ['saved'],
      ['confirm', OWNER, 'last'],
      ['link', PRIVATE],
      ['link', `${OWNER}/#/companion`],
      ['link', 'https://claw.example.com:8443/x'],
    ])
    assert.match(said, /, keeps=false, origin=, refused=, sent=\}$/, old.join(' '))
    assert.equal(asked, "rejected This phone's WebView would give a public page the app's bridge, so the app keeps none.")
    for (const got of [parsed(owner), parsed(port)]) {
      assert.equal(got.showing, PRIVATE, old.join(' '))
      assert.equal(got.browser.length, 1, old.join(' '))
      assert.deepEqual([got.sent, got.said], [[], []], old.join(' '))
    }
  }
})

test('the keeper is the WebView`s client from the app`s first load', { skip }, () => {
  const [first, client] = session([['client']], { start: true })
  assert.deepEqual([parsed(first).showing, parsed(first).shown], [APP, [`${APP} app`]])
  assert.equal(client, 'dev.personalclaw.companion.OwnerGatewayPlugin$Keeper')
})

const REFUSED = 'rejected Only the app\'s own connect page may ask.'

test('by the origin rules Capacitor makes, the keeper keeps a public origin, and none the bridge reaches', { skip }, () => {
  const answers = session([['saved'], ['keep', 'https://box.home.local'], ['saved'], ['confirm', 'https://box.home.local', 'last'],
    ['confirm', 'https://box.tail1234.ts.net', 'last']])
  assert.match(answers[0], /, keeps=true, origin=, /)
  assert.match(answers[2], /, keeps=true, origin=, refused=, sent=\}$/, 'a kept origin the bridge reaches is kept no more')
  assert.equal(answers[3], 'rejected Capacitor\'s bridge would reach box.home.local, so the app does not keep it.')
  assert.equal(answers[4], 'dialog Open box.tail1234.ts.net in the app?')
})

test('where a rule reaches every page, or the WebView would refuse one, the keeper keeps no public origin', { skip }, () => {
  for (const rules of ['*', 'https://localhost,https://*.local,https://a/b', 'https://localhost,https://*.*.local']) {
    const [, , said, asked, , owner] = session([
      ['keep', OWNER],
      ['rules', rules],
      ['saved'],
      ['confirm', OWNER, 'last'],
      ['link', PRIVATE],
      ['link', `${OWNER}/#/companion`],
    ])
    assert.match(said, /, keeps=false, origin=, refused=, sent=\}$/, rules)
    assert.equal(asked, "rejected This phone's WebView would give a public page the app's bridge, so the app keeps none.", rules)
    assert.deepEqual([parsed(owner).showing, parsed(owner).browser.length], [PRIVATE, 1], rules)
  }
  const [, , control] = session([['keep', OWNER], ['rules', 'https://localhost,https://*.local'], ['saved']])
  assert.match(control, /, keeps=true, origin=https:\/\/claw\.example\.com, /, 'the control keeps it')
})

test('only the app`s own page gets the word, and any page that starts drops it and closes the dialog', { skip }, () => {
  const answers = session([
    ['link', PRIVATE],
    ['saved'],
    ['link', `${APP}/`],
    ['saved'],
    ['confirm', OWNER, 'last'],
    ['link', PRIVATE],
    ['confirms'],
    ['link', `${APP}/`],
    ['confirm', OWNER, 'last'],
  ])
  assert.equal(answers[1], REFUSED)
  assert.match(answers[3], /^resolved \{ask=[0-9a-f-]{36}, from=, keeps=true, origin=, refused=, sent=\}$/)
  assert.equal(answers[4], 'dialog Open claw.example.com in the app?')
  assert.equal(answers[6], 'resolved {confirmed=false, origin=} | showing=0')
  assert.equal(answers[8], REFUSED)
})

test('the dialog keeps the origin only on a yes, for the word the app`s page was given', { skip }, () => {
  const answers = session([
    ['saved'],
    ['confirm', OWNER, 'not-the-word'],
    ['confirm', OWNER, 'last'],
    ['press', 'no'],
    ['saved'],
    ['confirm', OWNER, 'last'],
    ['press', 'yes'],
  ])
  assert.equal(answers[1], REFUSED)
  assert.equal(answers[2], 'dialog Open claw.example.com in the app?')
  assert.equal(answers[3], 'resolved {confirmed=false, origin=} | kept=')
  assert.equal(answers[6], `resolved {confirmed=true, origin=${OWNER}} | kept=${OWNER}`)
})

test('a yes keeps nothing once the app`s page has a newer word', { skip }, () => {
  const answers = session([
    ['saved'],
    ['confirm', OWNER, 'last'],
    ['saved'],
    ['press', 'yes'],
  ])
  assert.equal(answers[3], 'resolved {confirmed=false, origin=} | kept=')
})

test('a second ask closes the first dialog, which answers no, and only the second can keep', { skip }, () => {
  const answers = session([
    ['saved'],
    ['confirm', OWNER, 'last'],
    ['confirm', 'https://claw2.example.com', 'last'],
    ['press', 'yes'],
    ['confirms'],
  ])
  assert.equal(answers[3], 'resolved {confirmed=true, origin=https://claw2.example.com} | kept=https://claw2.example.com')
  assert.equal(answers[4], 'resolved {confirmed=false, origin=} ; resolved {confirmed=true, origin=https://claw2.example.com} | showing=0')
})

test('a page other than the app`s own cannot ask, even with a word it was given before', { skip }, () => {
  const answers = session([
    ['saved'],
    ['link', PRIVATE],
    ['confirm', OWNER, 'last'],
  ])
  assert.equal(answers[2], REFUSED)
})

test('the stub bridge decides as Capacitor 8.6`s does, and loads its plugins before it hands the WebView its client', () => {
  const bridge = readFileSync(join(CAPACITOR, 'Bridge.java'), 'utf8')
  const stub = readFileSync(join(STUBS, 'com', 'getcapacitor', 'Bridge.java'), 'utf8')
  const tail = (text) => {
    const start = text.indexOf('if (url.getScheme().equals("data")')
    const end = text.indexOf('return false;\n    }', start)
    return text.slice(start, end).replace(/\s+/g, ' ')
  }
  assert.ok(tail(bridge).length > 200)
  assert.equal(tail(stub), tail(bridge))
  assert.match(bridge, /Boolean shouldOverrideLoad = plugin\.shouldOverrideLoad\(url\);\s*if \(shouldOverrideLoad != null\) \{\s*return shouldOverrideLoad;/)
  const made = bridge.indexOf('this.webViewClient = new BridgeWebViewClient(this);')
  const plugins = bridge.indexOf('this.registerAllPlugins();')
  const loaded = bridge.indexOf('this.loadWebView();')
  assert.ok(made > 0 && made < plugins && plugins < loaded)
  assert.match(bridge, /public void setWebViewClient\(BridgeWebViewClient client\) \{\s*this\.webViewClient = client;\s*webView\.setWebViewClient\(client\);/)
  // loadWebView gives the WebView its client before it loads the app's page, and nothing else in
  // the bridge, Builder.create included, sets one.
  const from = bridge.indexOf('private void loadWebView() {')
  const loading = bridge.slice(from, bridge.indexOf('\n    }\n', from))
  const given = loading.indexOf('webView.setWebViewClient(this.webViewClient);')
  assert.ok(from > 0 && given > 0 && given < loading.indexOf('webView.loadUrl(appUrl);'), 'client before the app`s page')
  const setters = bridge.split('\n').filter((line) => line.includes('setWebViewClient(')).map((line) => line.trim())
  assert.deepEqual(setters, ['webView.setWebViewClient(this.webViewClient);',
    'public void setWebViewClient(BridgeWebViewClient client) {', 'webView.setWebViewClient(client);'])
  const create = bridge.slice(bridge.indexOf('public Bridge create() {'))
  assert.doesNotMatch(create.slice(0, create.indexOf('\n        }\n')), /WebViewClient/)
  const client = readFileSync(join(CAPACITOR, 'BridgeWebViewClient.java'), 'utf8')
  assert.match(client, /public boolean shouldOverrideUrlLoading\(WebView view, WebResourceRequest request\) \{\s*Uri url = request\.getUrl\(\);\s*return bridge\.launchIntent\(url\);/)
  assert.doesNotMatch(client, /doUpdateVisitedHistory|shouldOverrideUrlLoading\(WebView view, String/)
})

test('Capacitor 8.6 gives a page its bridge by the shell`s origin and the origin rules alone, as the keeper reads it', () => {
  const squash = (text) => text.replace(/\s+/g, ' ')
  const handler = readFileSync(join(CAPACITOR, 'MessageHandler.java'), 'utf8')
  const made = squash(handler.slice(handler.indexOf('public MessageHandler('), handler.indexOf('@JavascriptInterface')))
  assert.match(made, /if \(WebViewFeature\.isFeatureSupported\(WebViewFeature\.WEB_MESSAGE_LISTENER\) && !bridge\.getConfig\(\)\.isUsingLegacyBridge\(\)\) \{/)
  assert.match(made, /try \{ WebViewCompat\.addWebMessageListener\(webView, "androidBridge", bridge\.getAllowedOriginRules\(\), capListener\); \} catch \(Exception ex\) \{ webView\.addJavascriptInterface\(this, "androidBridge"\); \} \} else \{ webView\.addJavascriptInterface\(this, "androidBridge"\); \}/)
  assert.equal(made.match(/addJavascriptInterface|addWebMessageListener/g).length, 3)
  const bridge = squash(readFileSync(join(CAPACITOR, 'Bridge.java'), 'utf8'))
  assert.match(bridge, /String allowedOrigin = Uri\.parse\(appUrl\)\.buildUpon\(\)\.path\(null\)\.fragment\(null\)\.clearQuery\(\)\.build\(\)\.toString\(\); try \{ WebViewCompat\.addDocumentStartJavaScript\(webView, injector\.getScriptString\(\), Collections\.singleton\(allowedOrigin\)\); injector = null;/)
  assert.equal(bridge.match(/addDocumentStartJavaScript\(/g).length, 1)
  assert.match(bridge, /allowedOriginRules\.add\(scheme \+ ":\/\/" \+ authority\); if \(this\.getServerUrl\(\) != null\) \{ allowedOriginRules\.add\(this\.getServerUrl\(\)\); \}/)
  const rules = (text) => {
    const from = text.indexOf('for (String allowNavigation : appAllowNavigationConfig) {')
    return text.slice(from, text.indexOf('}', text.indexOf('} else {', from) + 8) + 1)
  }
  const stub = squash(readFileSync(join(STUBS, 'com', 'getcapacitor', 'Bridge.java'), 'utf8'))
  assert.ok(rules(bridge).length > 100)
  assert.equal(rules(stub), rules(bridge), 'the stub makes the list`s rules as Capacitor does')
  assert.match(bridge, /authorities\.addAll\(Arrays\.asList\(appAllowNavigationConfig\)\);/)
  const server = squash(readFileSync(join(CAPACITOR, 'WebViewLocalServer.java'), 'utf8'))
  assert.match(server, /handler = \(PathHandler\) uriMatcher\.match\(request\.getUrl\(\)\); \} if \(handler == null\) \{ return null; \} if \(isLocalFile\(loadingUrl\) \|\| isMainUrl\(loadingUrl\) \|\| !isAllowedUrl\(loadingUrl\) \|\| isErrorUrl\(loadingUrl\)\) \{/)
  assert.match(server, /for \(String authority : authorities\) \{ registerUriForScheme\(Bridge\.CAPACITOR_HTTP_SCHEME, handler, authority\); registerUriForScheme\(Bridge\.CAPACITOR_HTTPS_SCHEME, handler, authority\);/)
  assert.equal(server.match(/uriMatcher\.addURI\(/g).length, 1)
})

test('no plugin the app ships but the keeper answers for a load or sets the WebView`s client', () => {
  const found = []
  const walk = (folder) => {
    for (const name of readdirSync(folder)) {
      const path = join(folder, name)
      if (statSync(path).isDirectory()) walk(path)
      else if (name.endsWith('.java') && /shouldOverrideLoad|setWebViewClient/.test(readFileSync(path, 'utf8'))) found.push(path)
    }
  }
  // Capacitor's runtime, every plugin the app depends on, found as Capacitor's CLI finds one (by
  // the `capacitor.android.src` its package.json names), and the app's own native code.
  const manifest = JSON.parse(readFileSync(here('../package.json'), 'utf8'))
  const plugins = Object.keys(manifest.dependencies).flatMap((name) => {
    const src = JSON.parse(readFileSync(join(NODE_MODULES, name, 'package.json'), 'utf8')).capacitor?.android?.src
    return src ? [join(NODE_MODULES, name, src)] : []
  })
  assert.ok(plugins.some((folder) => folder.includes('push-notifications')), plugins.join(', '))
  for (const folder of [join(NODE_MODULES, '@capacitor', 'android', 'capacitor', 'src'), ...plugins, here('../native/android')]) {
    walk(folder)
  }
  assert.deepEqual(found.map((p) => p.slice(p.lastIndexOf('/') + 1)).sort(),
    ['Bridge.java', 'OwnerGatewayPlugin.java', 'Plugin.java'])
})
