// closest: test/androidDevIdentity.test.mjs; not extended because that hook writes the app's id and
//   name, and this one copies the keeper's Java in, sets the manifest and reads the Java it ships
import assert from 'node:assert/strict'
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import test, { after } from 'node:test'
import { fileURLToPath } from 'node:url'

import { generatedActivity, inPackage, installOwnerGateway, KEEPER_FILES } from '../scripts/androidOwnerGateway.mjs'

const CONFIG = JSON.parse(readFileSync(new URL('../capacitor.config.json', import.meta.url), 'utf8'))
const PACKAGE = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'))
const native = (name) => readFileSync(new URL(`../native/android/${name}`, import.meta.url), 'utf8')
const PLUGIN = native('OwnerGatewayPlugin.java')
const ACTIVITY = native('MainActivity.java')
const SOURCES = Object.fromEntries([...KEEPER_FILES, 'MainActivity.java'].map((name) => [name, native(name)]))

const CAPACITOR = join(dirname(createRequire(import.meta.url).resolve('@capacitor/android/package.json')),
  'capacitor', 'src', 'main', 'java', 'com', 'getcapacitor')
const capacitor = (path) => readFileSync(join(CAPACITOR, path), 'utf8')
const PUSH = join(dirname(createRequire(import.meta.url).resolve('@capacitor/push-notifications/package.json')),
  'android', 'src', 'main', 'java')

/**
 * Every Java source the app ships: Capacitor's Android library, the push plugin and the app's own,
 * as `[name, source]`, with a floor on what was read so an empty read fails.
 */
function shippedJava() {
  const library = [CAPACITOR, PUSH].flatMap((root) => readdirSync(root, { recursive: true })
    .filter((name) => name.endsWith('.java')).map((name) => [name, readFileSync(join(root, name), 'utf8')]))
  const names = library.map(([name]) => name)
  assert.ok(names.includes('Bridge.java') && names.some((name) => name.endsWith('PushNotificationsPlugin.java')) &&
    library.length > 20, `read ${library.length} library sources`)
  return [...library, ...Object.entries(SOURCES)]
}

const roots = []
after(() => {
  for (const root of roots) rmSync(root, { recursive: true, force: true })
})

/** The app's manifest as Capacitor 8.6's `cap add` writes it, its activity cut to two lines. */
const ADDED_MANIFEST = `<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android">

    <application
        android:allowBackup="true"
        android:icon="@mipmap/ic_launcher"
        android:label="@string/app_name"
        android:roundIcon="@mipmap/ic_launcher_round"
        android:supportsRtl="true"
        android:theme="@style/AppTheme">

        <activity
            android:name=".MainActivity"
            android:exported="true">
        </activity>
    </application>

    <!-- Permissions -->

    <uses-permission android:name="android.permission.INTERNET" />
</manifest>
`
/** What every copy sets on the app's `<application>`. */
const OFF = 'android:usesCleartextTraffic="false"'

/** An `android/` as `cap add` leaves it for *appId*: its activity and its manifest. */
function addedProject(appId, activity = generatedActivity(appId), manifest = ADDED_MANIFEST) {
  const root = mkdtempSync(join(tmpdir(), 'pc-cap-'))
  roots.push(root)
  const main = join(root, 'android', 'app', 'src', 'main')
  const java = join(main, 'java', ...appId.split('.'))
  mkdirSync(java, { recursive: true })
  if (activity !== null) writeFileSync(join(java, 'MainActivity.java'), activity)
  const manifestFile = join(main, 'AndroidManifest.xml')
  if (manifest !== null) writeFileSync(manifestFile, manifest)
  return { root, java, manifestFile }
}

const env = (root, platform = 'android', config = CONFIG) => ({
  CAPACITOR_PLATFORM_NAME: platform,
  CAPACITOR_ROOT_DIR: root,
  CAPACITOR_CONFIG: JSON.stringify(config),
})

/**
 * *source*, Java or JavaScript, with its comments taken out and nothing else: a `//` or `/*` in a
 * string, a text block or a character literal, such as `"https://"`, stays, with the rest of its
 * line, so a check of the code reads all of it.
 */
function code(source) {
  let out = ''
  let i = 0
  while (i < source.length) {
    const two = source.slice(i, i + 2)
    if (two === '//') {
      const end = source.indexOf('\n', i)
      i = end === -1 ? source.length : end
    } else if (two === '/*') {
      const end = source.indexOf('*/', i + 2)
      i = end === -1 ? source.length : end + 2
    } else if (source.startsWith('"""', i)) {
      const end = source.indexOf('"""', i + 3)
      const stop = end === -1 ? source.length : end + 3
      out += source.slice(i, stop)
      i = stop
    } else if (source[i] === '"' || source[i] === "'" || source[i] === '`') {
      const quote = source[i]
      let j = i + 1
      while (j < source.length && source[j] !== quote && (quote === '`' || source[j] !== '\n')) j += source[j] === '\\' ? 2 : 1
      out += source.slice(i, j + 1)
      i = j + 1
    } else {
      out += source[i]
      i += 1
    }
  }
  return out
}

test('after a copy the keeper is beside the activity, which registers it, all in the app id`s package', () => {
  const { root, java, manifestFile } = addedProject(CONFIG.appId)
  const said = []
  const { written } = installOwnerGateway(env(root), (line) => said.push(line))

  assert.deepEqual(KEEPER_FILES, ['OwnerGatewayRules.java', 'OwnerGatewayPlugin.java'])
  assert.deepEqual(written,
    [...[...KEEPER_FILES, 'MainActivity.java'].map((name) => join(java, name)), manifestFile])
  for (const [name, source] of Object.entries(SOURCES)) {
    assert.equal(readFileSync(join(java, name), 'utf8'), source, name)
  }
  assert.match(said.join('\n'), /public gateway keeper is in/)
})

test('after a copy the app`s manifest turns cleartext traffic off, and nothing else in it changes', () => {
  // Android 7.0 to 8.1 let an app send http unless its manifest says otherwise, and WebView
  // honours the attribute for an app that targets API level 26 or later, as this one does.
  const { root, manifestFile } = addedProject(CONFIG.appId)
  const said = []
  installOwnerGateway(env(root), (line) => said.push(line))

  assert.equal(readFileSync(manifestFile, 'utf8'),
    ADDED_MANIFEST.replace('    <application\n', `    <application\n        ${OFF}\n`))
  assert.match(said.join('\n'), /cleartext traffic is off in .*AndroidManifest\.xml/)
})

test('a manifest that sets cleartext traffic itself, or a network security config, or not one application, fails the hook, and nothing is written', () => {
  const cases = [
    [ADDED_MANIFEST.replace('android:allowBackup="true"', 'android:usesCleartextTraffic="true"'),
      /sets usesCleartextTraffic another way/],
    [ADDED_MANIFEST.replace('android:allowBackup="true"',
      `${OFF}\n        tools:replace="android:usesCleartextTraffic"`), /sets usesCleartextTraffic another way/],
    [ADDED_MANIFEST.replace('android:allowBackup="true"',
      'android:networkSecurityConfig="@xml/network_security_config"'), /network security config/],
    [ADDED_MANIFEST.replace(/ {4}<application[\s\S]*<\/application>\n/, ''), /0 <application> elements/],
    [ADDED_MANIFEST.replace('</manifest>', '<application></application>\n</manifest>'),
      /2 <application> elements/],
  ]
  for (const [manifest, said] of cases) {
    const { root, java, manifestFile } = addedProject(CONFIG.appId, undefined, manifest)
    assert.throws(() => installOwnerGateway(env(root), () => {}), said, String(said))
    assert.equal(readFileSync(manifestFile, 'utf8'), manifest, String(said))
    for (const name of KEEPER_FILES) assert.equal(existsSync(join(java, name)), false, name)
  }
  const { root } = addedProject(CONFIG.appId, undefined, null)
  assert.throws(() => installOwnerGateway(env(root), () => {}), /AndroidManifest\.xml is not there/)
})

test('another app id takes the files into its own package, and nothing else in them changes', () => {
  const appId = 'org.example.other'
  const { root, java } = addedProject(appId)
  installOwnerGateway(env(root, 'android', { ...CONFIG, appId }), () => {})

  for (const [name, source] of Object.entries(SOURCES)) {
    const text = readFileSync(join(java, name), 'utf8')
    assert.match(text, /^package org\.example\.other;$/m, name)
    assert.equal(text.replace('package org.example.other;', `package ${CONFIG.appId};`), source, name)
  }
})

test('a second copy finds them all in place and writes nothing', () => {
  const { root } = addedProject(CONFIG.appId)
  installOwnerGateway(env(root), () => {})
  const said = []
  assert.deepEqual(installOwnerGateway(env(root), (line) => said.push(line)).written, [])
  assert.deepEqual(said, [])
})

test('an activity changed by hand fails the hook, and nothing is written', () => {
  const changed = generatedActivity(CONFIG.appId).replace('{}', '{ /* mine */ }')
  const { root, java, manifestFile } = addedProject(CONFIG.appId, changed)

  assert.throws(() => installOwnerGateway(env(root), () => {}), /neither the activity cap add writes nor/)
  assert.equal(readFileSync(join(java, 'MainActivity.java'), 'utf8'), changed)
  assert.equal(readFileSync(manifestFile, 'utf8'), ADDED_MANIFEST)
  for (const name of KEEPER_FILES) assert.equal(existsSync(join(java, name)), false, name)
})

test('a copy with no activity, or a config with no Java package, fails the hook', () => {
  const { root } = addedProject(CONFIG.appId, null)
  assert.throws(() => installOwnerGateway(env(root), () => {}), /MainActivity\.java is not there/)
  for (const appId of [undefined, '', 'nodots', 'a..b', '1a.b', 'a.b-c']) {
    assert.throws(() => installOwnerGateway(env(root, 'android', { ...CONFIG, appId }), () => {}),
      /no app id that is a Java package/, String(appId))
  }
})

test('on iOS the hook does nothing', () => {
  const { root, java } = addedProject(CONFIG.appId)
  assert.deepEqual(installOwnerGateway(env(root, 'ios'), () => {}).written, [])
  for (const name of KEEPER_FILES) assert.equal(existsSync(join(java, name)), false, name)
})

test('a source must have exactly one package line to be moved', () => {
  assert.equal(inPackage('package a.b;\nclass X {}\n', 'c.d', 'X'), 'package c.d;\nclass X {}\n')
  assert.throws(() => inPackage('class X {}\n', 'c.d', 'X'), /0 package lines/)
  assert.throws(() => inPackage('package a;\npackage b;\n', 'c.d', 'X'), /2 package lines/)
})

test('the copy runs the keeper hook after the origin rules, and fails when it fails', () => {
  const hook = PACKAGE.scripts['capacitor:copy:after']
  const steps = hook.split('&&').map((s) => s.trim())
  assert.ok(steps.includes('node scripts/androidOwnerGateway.mjs'), hook)
  assert.ok(steps.indexOf('node scripts/androidOriginRules.mjs') <
    steps.indexOf('node scripts/androidOwnerGateway.mjs'), hook)
  assert.ok(!/;|\|\|/.test(hook), 'every step`s failure fails the copy')
})

// ── what the native code says beside Capacitor's own: its rules run in ownerGatewayRules.test.mjs,
// and it compiles on a build ──────────────────────────────────────────────────────────────────────

/** The core plugins Capacitor's bridge registers before the app's, as `[id, source]`. */
function corePlugins() {
  const bridge = capacitor('Bridge.java')
  const body = bridge.slice(bridge.indexOf('private void registerAllPlugins()'))
  const core = [...body.slice(0, body.indexOf('initialPlugins')).matchAll(
    /this\.registerPlugin\(com\.getcapacitor\.plugin\.(\w+)\.class\)/g)].map((m) => m[1])
  assert.ok(core.length >= 4, `read ${core.length} core plugins from Bridge.java`)
  return core.map((name) => {
    const source = capacitor(`plugin/${name}.java`)
    const named = source.match(/@CapacitorPlugin\(\s*name\s*=\s*"(\w+)"/)
    return [named ? named[1] : name, source]
  })
}

test('every core plugin of Capacitor`s the app does not use is replaced by one with no methods', () => {
  const kept = ['SystemBars'] // the safe areas the shell lays its page out by; it reaches no other site
  const core = corePlugins().map(([id]) => id)
  const standIns = [...ACTIVITY.matchAll(/@CapacitorPlugin\(name = "(\w+)"\)\s*public static class (\w+) extends Plugin/g)]
  assert.deepEqual(standIns.map((m) => m[1]).sort(), core.filter((id) => !kept.includes(id)).sort(),
    'a core plugin Capacitor added since is either replaced here or named as kept, with why')
  assert.ok(!/@PluginMethod/.test(ACTIVITY), 'the stand-ins answer no call')
  const onCreate = ACTIVITY.indexOf('super.onCreate(savedInstanceState);')
  for (const [, , cls] of standIns) {
    const at = ACTIVITY.indexOf(`registerPlugin(${cls}.class);`)
    assert.ok(at > 0 && at < onCreate, `${cls} is registered before Capacitor starts`)
  }
})

test('what each replaced plugin`s load added is undone: its JavaScript interface, and the shared cookie jar', () => {
  for (const [id, source] of corePlugins()) {
    const interfaces = [...source.matchAll(/addJavascriptInterface\(this, "(\w+)"\)/g)].map((m) => m[1])
    if (id === 'SystemBars') {
      assert.deepEqual(interfaces, [], 'the kept plugin adds no JavaScript interface')
      continue
    }
    for (const name of interfaces) {
      assert.ok(ACTIVITY.includes(`removeJavascriptInterface("${name}")`), `${id}'s ${name} is removed`)
    }
    if (/CookieHandler\.setDefault\(/.test(source)) {
      assert.match(ACTIVITY, /CookieHandler\.setDefault\(null\);/, `${id} set the cookie jar native requests use`)
    }
  }
})

test('the activity registers the keeper before Capacitor starts', () => {
  const register = ACTIVITY.indexOf('registerPlugin(OwnerGatewayPlugin.class);')
  assert.ok(register > 0)
  assert.ok(register < ACTIVITY.indexOf('super.onCreate(savedInstanceState);'))
})

test('the keeper answers each navigation by its rules alone, and sends http to the browser itself', () => {
  const body = PLUGIN.slice(PLUGIN.indexOf('public Boolean shouldOverrideLoad'))
  const method = code(body.slice(0, body.indexOf('\n    }\n') + 6))
  assert.match(method, /switch \(decide\(url\)\)/)
  assert.match(method, /case APP:\s*return Boolean\.FALSE;/)
  assert.match(method, /case NOWHERE:\s*say\([^;]*\);\s*return Boolean\.TRUE;/)
  assert.match(method, /case BROWSER:\s*openInBrowser\(url\);\s*return Boolean\.TRUE;/)
  assert.match(method, /default:\s*return null;/)
  // A load Android does not ask about is held to the same rules, by Capacitor's own list, in the
  // WebView client the keeper puts in Capacitor's place before the app's first load.
  const plugin = code(PLUGIN)
  assert.match(plugin, /OwnerGatewayRules\.mayStay\(decide\(url\), listed\)/)
  assert.match(plugin, /HostMask\.Parser\.parse\(bridge\.getConfig\(\)\.getAllowNavigation\(\)\)/)
  assert.match(plugin, /public void load\(\) \{\s*bridge\.setWebViewClient\(new Keeper\(bridge\)\);\s*\}/)
  assert.match(plugin, /private final class Keeper extends BridgeWebViewClient \{/)
  assert.match(plugin, /shouldInterceptRequest\(WebView view, WebResourceRequest request\) \{\s*Uri url = request\.getUrl\(\);\s*if \(OwnerGatewayRules\.capacitorPath\(url\.getPath\(\)\)\) return notSent\(\);\s*if \(request\.isForMainFrame\(\) && !mayStay\(url\)\) return notSent\(\);\s*return super\.shouldInterceptRequest\(view, request\);/,
    'any request at Capacitor`s paths, from any page, and a refused main-frame request, are answered before they are sent')
  assert.match(plugin, /onPageStarted\(WebView view, String url, Bitmap favicon\) \{[^}]*?committed = url;\s*if \(url != null\) hold\(view, url, false\);/)
  assert.match(plugin, /doUpdateVisitedHistory\(WebView view, String url, boolean isReload\) \{\s*committed = url;\s*if \(url != null\) hold\(view, url, true\);/)
})

test('the keeper shows its dialog only to the shell`s own page, for its word, and keeps one origin', () => {
  const plugin = code(PLUGIN)
  assert.match(plugin, /if \(!fromShell\(\)\) \{\s*call\.reject\("Only the app's own connect page may ask\."\);/,
    'saved() gives a word only to the shell')
  assert.match(plugin, /if \(word == null \|\| !word\.equals\(ask\) \|\| !fromShell\(\)\) \{/)
  assert.match(plugin, /public void onPageStarted\(WebView view, String url, Bitmap favicon\) \{\s*ask = null;\s*if \(dialog != null\) dialog\.cancel\(\);/,
    'any page that starts drops the word and closes the dialog')
  assert.match(plugin, /boolean still = word\.equals\(ask\) && fromShell\(\);/, 'a yes is checked again when pressed')
  assert.equal(plugin.match(/\.putString\(/g)?.length, 5,
    'five writes: the confirmed origin, and the host a page was stopped at or where the shell`s connect was sent, each with that connect`s site')
  assert.match(plugin, /if \(still\) preferences\(\)\.edit\(\)\.putString\(ORIGIN, origin\)\.apply\(\);/)
  assert.match(plugin, /private void stop\(String host\) \{\s*preferences\(\)\.edit\(\)\.putString\(REFUSED, host\)\.putString\(FROM, connecting == null \? "" : connecting\)\.apply\(\);\s*\}/)
  assert.match(plugin, /private void sent\(String to\) \{\s*preferences\(\)\.edit\(\)\.putString\(SENT, to\)\.putString\(FROM, connecting == null \? "" : connecting\)\.apply\(\);\s*\}/)
  assert.match(plugin, /if \(isShellPage\(committed\)\) sent\(web \? host : scheme \+ ":"\);/,
    'only a redirect of the shell`s own connect is kept')
  assert.equal(plugin.match(/\.remove\(/g)?.length, 6,
    'two edits drop the stopped host, where the connect went and that connect`s site: once told, and once forgotten')
  assert.match(plugin, /preferences\(\)\.edit\(\)\.remove\(REFUSED\)\.remove\(SENT\)\.remove\(FROM\)\.apply\(\);/)
  assert.match(plugin, /private void forget\(\) \{\s*SharedPreferences kept = preferences\(\);\s*if \(kept\.getString\(REFUSED, null\) == null && kept\.getString\(SENT, null\) == null\) return;\s*kept\.edit\(\)\.remove\(REFUSED\)\.remove\(SENT\)\.remove\(FROM\)\.apply\(\);\s*\}/)
  assert.equal(plugin.match(/\bforget\(\);/g)?.length, 2, 'two places forget: a page that shows, and a new connect')
  assert.match(plugin, /if \(mayStay\(page\)\) \{\s*if \(!isShellPage\(url\) && !backToApp\) forget\(\);/,
    'a page that may show and is not the shell`s own drops them, unless the app is going back from a stop')
  assert.match(plugin, /if \(inHistory && backToApp && isShellPage\(url\)\) \{\s*backToApp = false;/,
    'only the shell`s own page, entering the history, ends the way back from a stop')
  assert.match(plugin, /public boolean shouldOverrideUrlLoading\(WebView view, WebResourceRequest request\) \{\s*if \(request\.isForMainFrame\(\) && !request\.isRedirect\(\) && fromShell\(\)\) \{\s*forget\(\);\s*connecting = siteOf\(request\.getUrl\(\)\);\s*\}\s*boolean elsewhere = super\.shouldOverrideUrlLoading\(view, request\);/,
    'a load the shell`s page starts drops them, and its site is kept for the next, before it goes anywhere')
  assert.equal(plugin.match(/\bconnecting = /g)?.length, 1, 'only the shell`s own connect sets the site a record is kept with')
  assert.match(plugin, /if \(elsewhere && request\.isForMainFrame\(\) && request\.isRedirect\(\) && decide\(url\) != OwnerGatewayRules\.Load\.NOWHERE\) \{/,
    'only a redirect of a page, not of a frame in it, says where the app sent it')
})

test('the comment reader takes out comments and keeps every string whole, so a check of the code reads each line', () => {
  const java = 'a("https://x"); // b\nc = \'/\'; /* d */ e = """\n  // f\n""";\n'
  assert.equal(code(java), 'a("https://x"); \nc = \'/\';  e = """\n  // f\n""";\n')
  assert.equal(code('x = `a//b` // c\ny = "\\"//" + 1'), 'x = `a//b` \ny = "\\"//" + 1')
  assert.equal(code('/** a */ b /* c'), ' b ')
  assert.ok(/"https:\/\/" \+ host/.test(code(PLUGIN)), 'vacuity floor: a line of the keeper holding "https://" is read whole')
})

test('a service worker`s requests never reach Capacitor`s own server, which would answer them past the keeper', () => {
  assert.equal(CONFIG.android.resolveServiceWorkerRequests, false,
    'a gateway page`s service worker would otherwise fetch the shell`s files and Capacitor`s paths with no keeper in the way')
  assert.match(capacitor('Bridge.java'),
    /if \(config\.isResolveServiceWorkerRequests\(\)\) \{\s*ServiceWorkerController swController = ServiceWorkerController\.getInstance\(\);\s*swController\.setServiceWorkerClient\(/,
    'Capacitor still hands service-worker requests to its own server only when this key is on')
  assert.match(capacitor('CapConfig.java'),
    /resolveServiceWorkerRequests = JSONUtils\.getBoolean\(configJSON, "android\.resolveServiceWorkerRequests", true\);/,
    'Capacitor still reads the key from the Android block, on unless it is set')
  const clients = shippedJava().filter(([, source]) => /setServiceWorkerClient\(/.test(source))
  assert.deepEqual(clients.map(([name, source]) => [name, source.match(/setServiceWorkerClient\(/g).length]),
    [['Bridge.java', 1]], 'the gated call is the only service-worker client Capacitor, its push plugin or the app sets')
  for (const [name, source] of Object.entries(SOURCES)) {
    assert.ok(!/ServiceWorker/.test(code(source)), `${name}: the app's own code sets nothing of a service worker's`)
  }
})

test('the shell asks for none of Capacitor`s paths, which the keeper refuses from every page', () => {
  const root = fileURLToPath(new URL('../www/', import.meta.url))
  const files = readdirSync(root, { recursive: true }).map((name) => join(root, name)).filter((path) => statSync(path).isFile())
  assert.ok(files.some((path) => path.endsWith(join('shell', 'boot.mjs'))) && files.includes(join(root, 'index.html')),
    `read ${files.length} files`)
  for (const path of files) {
    assert.ok(!/_capacitor_|convertFileSrc/i.test(readFileSync(path, 'utf8')),
      `${path} asks for one; a gateway's web app is held to the same in its own suite (web/src/app/asksForNoneOfCapacitorsPaths.test.ts)`)
  }
})

test('neither the app nor Capacitor turns on the back/forward cache, which would run a page before the keeper hears of it', () => {
  for (const [name, source] of shippedJava()) {
    assert.ok(!/BackForwardCache/.test(source), name)
  }
})

test('the native code widens nothing: no navigation list, no new bridge, no mixed content, no TLS override', () => {
  for (const [name, source] of Object.entries(SOURCES)) {
    assert.ok(!/allowNavigation\s*=|addJavascriptInterface|setMixedContentMode|onReceivedSslError|usesCleartextTraffic|setAllowFileAccess|setAllowUniversalAccessFromFileURLs|"http:/.test(code(source)),
      name)
  }
})
