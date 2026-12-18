/**
 * Puts the keeper of the owner's public gateway into the Android project.
 *
 * `android/` is generated and never committed (`androidOriginRules.mjs` says why), so the plugin's
 * source lives in `native/android/` and this hook writes it into each copy: the keeper's files
 * ({@link KEEPER_FILES}) beside the app's `MainActivity.java`, and that activity as
 * `native/android/MainActivity.java`, which registers the plugin. All take the app id as their
 * package, the package `cap add` gave the activity.
 *
 * It replaces the activity only when the activity is the one `cap add` writes, or already this
 * one: an activity someone changed by hand is not overwritten, and the hook fails naming it, so a
 * build never goes out without the keeper or without the change.
 *
 * It also turns cleartext traffic off on the app's `<application>` in `AndroidManifest.xml`
 * ({@link CLEARTEXT_OFF}). Android 7.0 to 8.1 let an app send http unless its manifest says
 * otherwise, a redirected form post included, before the keeper hears of it; WebView honours the
 * attribute for an app that targets API level 26 or later. A manifest that already names
 * `usesCleartextTraffic`, or a network security config (which Android would read in its place),
 * fails the hook. A library manifest that allows cleartext traffic, as `cap run -l` writes for its
 * development server, then fails the build's manifest merge: the app loads nothing over http.
 *
 * Run by the Capacitor CLI as part of the `capacitor:copy:after` hook (`package.json`), with
 * `CAPACITOR_PLATFORM_NAME`, `CAPACITOR_ROOT_DIR` and `CAPACITOR_CONFIG` set. On any other platform
 * it does nothing.
 */

import { existsSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

import { androidFolder } from './androidOriginRules.mjs'

const NATIVE = new URL('../native/android/', import.meta.url)

/** The keeper's files, written beside the activity: the plugin, and the rules it decides by. */
export const KEEPER_FILES = Object.freeze(['OwnerGatewayRules.java', 'OwnerGatewayPlugin.java'])

/** The activity `cap add` writes for *appId*. */
export function generatedActivity(appId) {
  return (
    `package ${appId};\n\n` +
    'import com.getcapacitor.BridgeActivity;\n\n' +
    'public class MainActivity extends BridgeActivity {}\n'
  )
}

/** What every copy sets on the app's `<application>`. */
export const CLEARTEXT_OFF = 'android:usesCleartextTraffic="false"'

/**
 * *manifest* (the app's `AndroidManifest.xml`, at *name*) with {@link CLEARTEXT_OFF} on its one
 * `<application>`, unchanged if it is there already. Throws when it has no such element or two,
 * names `usesCleartextTraffic` any other way, or names a network security config.
 */
export function withCleartextOff(manifest, name) {
  const tags = manifest.match(/<application\b[^>]*>/g) ?? []
  if (tags.length !== 1) throw new Error(`${name} has ${tags.length} <application> elements, not one`)
  const [tag] = tags
  if (/networkSecurityConfig/.test(tag)) {
    throw new Error(`${name} names a network security config, which Android would read in place of ` +
      `${CLEARTEXT_OFF}: the app sets none`)
  }
  const mentions = tag.split('usesCleartextTraffic').length - 1
  if (mentions === 1 && tag.includes(CLEARTEXT_OFF)) return manifest
  if (mentions > 0) {
    throw new Error(`${name} sets usesCleartextTraffic another way than ${CLEARTEXT_OFF}, so it is ` +
      'left as it is: the app sends no cleartext traffic')
  }
  return manifest.replace(tag, tag.replace(/^<application\b/, `<application\n        ${CLEARTEXT_OFF}`))
}

/** *source* with its one `package` line naming *appId*; throws if it has none, or two. */
export function inPackage(source, appId, name) {
  const lines = source.match(/^package [^;\n]+;$/gm) ?? []
  if (lines.length !== 1) throw new Error(`${name} has ${lines.length} package lines, not one`)
  return source.replace(/^package [^;\n]+;$/m, `package ${appId};`)
}

/**
 * The hook: on Android, write the keeper and the activity that registers it, and turn cleartext
 * traffic off in the app's manifest. Returns the files written; throws, writing nothing, when the
 * activity is not one it may replace or the manifest not one it may change.
 */
export function installOwnerGateway(env = process.env, log = console.log) {
  if (env.CAPACITOR_PLATFORM_NAME !== 'android') return { written: [] }
  const root = env.CAPACITOR_ROOT_DIR || process.cwd()
  const config = env.CAPACITOR_CONFIG ? JSON.parse(env.CAPACITOR_CONFIG) : {}
  const appId = config?.appId
  if (typeof appId !== 'string' || !/^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$/.test(appId)) {
    throw new Error('the config names no app id that is a Java package')
  }
  const main = join(root, androidFolder(config), 'app', 'src', 'main')
  const java = join(main, 'java', ...appId.split('.'))
  const activityFile = join(java, 'MainActivity.java')
  const manifestFile = join(main, 'AndroidManifest.xml')
  for (const file of [activityFile, manifestFile]) {
    if (!existsSync(file)) throw new Error(`${file} is not there: is this a cap add copy?`)
  }
  const manifest = withCleartextOff(readFileSync(manifestFile, 'utf8'), manifestFile)

  const source = (name) => inPackage(readFileSync(new URL(name, NATIVE), 'utf8'), appId, name)
  const activity = source('MainActivity.java')
  const current = readFileSync(activityFile, 'utf8')
  if (current !== activity && current !== generatedActivity(appId)) {
    throw new Error(
      `${activityFile} is neither the activity cap add writes nor native/android/MainActivity.java, ` +
        'so it is left as it is: put the change in native/android/MainActivity.java',
    )
  }
  const written = []
  for (const [file, text] of [
    ...KEEPER_FILES.map((name) => [join(java, name), source(name)]),
    [activityFile, activity],
    [manifestFile, manifest],
  ]) {
    if (!existsSync(file) || readFileSync(file, 'utf8') !== text) {
      writeFileSync(file, text)
      written.push(file)
    }
  }
  if (written.some((file) => file !== manifestFile)) {
    log(`android: the owner's public gateway keeper is in ${java}`)
  }
  if (written.includes(manifestFile)) log(`android: cleartext traffic is off in ${manifestFile}`)
  return { written }
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  try {
    installOwnerGateway()
  } catch (err) {
    console.error(`android: could not add the owner's public gateway keeper: ${err.message}`)
    process.exit(1)
  }
}
