// The dev identity hook (scripts/androidDevIdentity.mjs): every Android build is a dev build,
// with its own id and a Dev name, until the release stamp gives it the release's.
// closest: test/androidOriginRules.test.mjs; not extended because that hook rewrites the copied
// capacitor.config.json, and this one writes the Android project's build.gradle and strings.xml
import assert from 'node:assert/strict'
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'

import {
  DEV_ID_SUFFIX,
  DEV_NAME_SUFFIX,
  RELEASE_MARK,
  devIdentity,
  identities,
  xmlName,
} from '../scripts/androidDevIdentity.mjs'

const CONFIG = JSON.parse(readFileSync(new URL('../capacitor.config.json', import.meta.url), 'utf8'))
const PACKAGE = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'))
const STAMP = readFileSync(new URL('../../scripts/stamp_android.py', import.meta.url), 'utf8')

/** `app/build.gradle` and `res/values/strings.xml` as `cap add` writes them for *config*. */
function added(config) {
  const name = xmlName(config.appName)
  return {
    gradle: [
      "apply plugin: 'com.android.application'",
      '',
      'android {',
      `    namespace = "${config.appId}"`,
      '    defaultConfig {',
      `        applicationId "${config.appId}"`,
      '        versionCode 1',
      '        versionName "1.0"',
      '    }',
      '}',
      '',
    ].join('\n'),
    strings: [
      "<?xml version='1.0' encoding='utf-8'?>",
      '<resources>',
      `    <string name="app_name">${name}</string>`,
      `    <string name="title_activity_main">${name}</string>`,
      `    <string name="package_name">${config.appId}</string>`,
      `    <string name="custom_url_scheme">${config.appId}</string>`,
      '</resources>',
      '',
    ].join('\n'),
  }
}

function project(config = CONFIG, files = added(config)) {
  const root = mkdtempSync(join(tmpdir(), 'pc-cap-'))
  const app = join(root, 'android', 'app')
  const values = join(app, 'src', 'main', 'res', 'values')
  mkdirSync(values, { recursive: true })
  writeFileSync(join(app, 'build.gradle'), files.gradle)
  writeFileSync(join(values, 'strings.xml'), files.strings)
  return {
    root,
    gradle: () => readFileSync(join(app, 'build.gradle'), 'utf8'),
    strings: () => readFileSync(join(values, 'strings.xml'), 'utf8'),
  }
}

const env = (root, platform = 'android', config = CONFIG) => ({
  CAPACITOR_PLATFORM_NAME: platform,
  CAPACITOR_ROOT_DIR: root,
  CAPACITOR_CONFIG: JSON.stringify(config),
})

test('a dev build is the release app with .dev on its id and Dev on its name', () => {
  const { release, dev } = identities(CONFIG)
  assert.deepEqual(release, { id: 'dev.personalclaw.companion', name: 'PersonalClaw' })
  assert.deepEqual(dev, { id: 'dev.personalclaw.companion.dev', name: 'PersonalClaw Dev' })
  assert.equal(DEV_ID_SUFFIX, '.dev')
  assert.equal(DEV_NAME_SUFFIX, ' Dev')
  assert.throws(() => identities({ appId: 'x' }), /appId and appName/)
  // Capacitor writes a backslash into strings.xml as it is, and Android reads it as an escape.
  assert.throws(() => identities({ appId: 'x.y', appName: 'Claw\\Box' }), /backslash/)
})

test("after cap add, Android's project is a dev build: its own id and a Dev name", () => {
  const p = project()
  const said = []
  assert.deepEqual(devIdentity(env(p.root), (line) => said.push(line)), { changed: true, stamped: false })

  const gradle = p.gradle()
  assert.ok(gradle.includes('        applicationId "dev.personalclaw.companion.dev"\n'), gradle)
  assert.ok(!gradle.includes('applicationId "dev.personalclaw.companion"'), gradle)
  // The namespace is the app's code, not its identity on a phone: it stays.
  assert.ok(gradle.includes('    namespace = "dev.personalclaw.companion"\n'), gradle)
  const strings = p.strings()
  for (const line of [
    '<string name="app_name">PersonalClaw Dev</string>',
    '<string name="title_activity_main">PersonalClaw Dev</string>',
    '<string name="package_name">dev.personalclaw.companion.dev</string>',
    '<string name="custom_url_scheme">dev.personalclaw.companion.dev</string>',
  ]) {
    assert.ok(strings.includes(line), `${line} in\n${strings}`)
  }
  assert.ok(said.length === 1 && said[0].includes('dev.personalclaw.companion.dev'), said)
})

test('a later copy of a dev build changes nothing', () => {
  const p = project()
  devIdentity(env(p.root), () => {})
  const [gradle, strings] = [p.gradle(), p.strings()]
  const said = []
  assert.deepEqual(devIdentity(env(p.root), (line) => said.push(line)), { changed: false, stamped: false })
  assert.equal(p.gradle(), gradle)
  assert.equal(p.strings(), strings)
  assert.deepEqual(said, [])
})

test('a copy after the release stamp keeps the release identity, and says how to get a dev build', () => {
  const files = added(CONFIG)
  const gradle = files.gradle.replace(
    '        applicationId',
    `        ${RELEASE_MARK}\n        applicationId`,
  )
  const p = project(CONFIG, { ...files, gradle })
  const said = []
  assert.deepEqual(devIdentity(env(p.root), (line) => said.push(line)), { changed: false, stamped: true })
  assert.equal(p.gradle(), gradle)
  assert.equal(p.strings(), files.strings)
  assert.equal(said.length, 1)
  assert.match(said[0], /holds the release identity \(dev\.personalclaw\.companion\).*npm run add:android/)
})

test('the release stamp writes the mark this hook reads, and the same suffixes', () => {
  assert.ok(STAMP.includes(`RELEASE_MARK = "${RELEASE_MARK}"`), 'scripts/stamp_android.py RELEASE_MARK')
  assert.ok(STAMP.includes(`DEV_ID_SUFFIX = "${DEV_ID_SUFFIX}"`), 'scripts/stamp_android.py DEV_ID_SUFFIX')
  assert.ok(STAMP.includes(`DEV_NAME_SUFFIX = "${DEV_NAME_SUFFIX}"`), 'scripts/stamp_android.py DEV_NAME_SUFFIX')
})

test('a name is written as Capacitor escapes it in strings.xml', () => {
  const config = { ...CONFIG, appName: `Tom & Jerry's "<App>"` }
  assert.equal(xmlName(config.appName), `Tom &amp; Jerry\\'s \\"&lt;App>\\"`)
  // A backslash is escaped before the quotes are, so a quote's escape stays one.
  assert.equal(xmlName('a\\"b'), 'a\\\\\\"b')
  const p = project(config)
  devIdentity(env(p.root, 'android', config), () => {})
  const line = `<string name="app_name">Tom &amp; Jerry\\'s \\"&lt;App>\\" Dev</string>`
  assert.ok(p.strings().includes(line), p.strings())
})

test('a project that holds neither identity fails the hook, and writes nothing', () => {
  for (const change of [
    (f) => ({ ...f, gradle: f.gradle.replace('applicationId "dev.personalclaw.companion"', 'applicationId "com.getcapacitor.app"') }),
    (f) => ({ ...f, gradle: f.gradle.replace('    defaultConfig {', '    defaultConfig {\n        applicationId "dev.personalclaw.companion"') }),
    (f) => ({ ...f, strings: f.strings.replace('PersonalClaw</string>\n    <string name="title', 'My App</string>\n    <string name="title') }),
  ]) {
    const files = change(added(CONFIG))
    const p = project(CONFIG, files)
    assert.throws(() => devIdentity(env(p.root), () => {}), /expected one/)
    assert.equal(p.gradle(), files.gradle)
    assert.equal(p.strings(), files.strings)
  }
})

test('a copy that wrote no Android project fails the hook, loudly', () => {
  const root = mkdtempSync(join(tmpdir(), 'pc-cap-'))
  assert.throws(() => devIdentity(env(root), () => {}), /ENOENT/)
})

test('on iOS the project is left as written', () => {
  const p = project()
  const [gradle, strings] = [p.gradle(), p.strings()]
  assert.deepEqual(devIdentity(env(p.root, 'ios'), () => {}), { changed: false })
  assert.equal(p.gradle(), gradle)
  assert.equal(p.strings(), strings)
})

test('every copy runs the dev identity hook, after the origin rules', () => {
  const hook = PACKAGE.scripts['capacitor:copy:after']
  const steps = hook.split('&&').map((s) => s.trim())
  assert.deepEqual(steps.slice(0, 2), ['node scripts/androidOriginRules.mjs', 'node scripts/androidDevIdentity.mjs'], hook)
  assert.ok(!/;|\|\|/.test(hook), 'every step`s failure fails the copy')
})
