/**
 * Every Android build but a release's is a dev build, with an id and a name of its own.
 *
 * Android installs an update over an installed app only when both are signed by the same key. A
 * build made from a checkout is signed by whatever key its machine holds, most often a debug key,
 * so one that took the release's id would sit on a phone where no release could update it: the
 * phone refuses the release until that build is uninstalled. So `android/` is generated as a dev
 * build. Its applicationId is the release's with `.dev` after it, and its name, on the launcher
 * and on the app's screen, is the release's with ` Dev` after it, so it installs beside the
 * release app and never in its place. Only a release build takes the release's id and name back:
 * the release stamp (`scripts/stamp_android.py`) writes them, and leaves `RELEASE_MARK` in
 * `app/build.gradle`, so a later copy leaves them as they are.
 *
 * Run by the Capacitor CLI as the `capacitor:copy:after` hook (`package.json`), after
 * `androidOriginRules.mjs`. `cap add` writes the release's id and name into `app/build.gradle` and
 * `res/values/strings.xml`, then copies, so the hook runs on every new `android/`; a later copy
 * finds a dev build and changes nothing. It fails, writing nothing, when either file is not where
 * `cap add` writes it or holds neither identity. On any other platform it does nothing.
 */

import { readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

import { androidFolder } from './androidOriginRules.mjs'

/** Added to the release's id and name; `scripts/stamp_android.py` takes the same two off. */
export const DEV_ID_SUFFIX = '.dev'
export const DEV_NAME_SUFFIX = ' Dev'
/** The line the release stamp leaves in `app/build.gradle` (`scripts/stamp_android.py`). */
export const RELEASE_MARK = '// The release identity, written by scripts/stamp_android.py'

/**
 * *name* as Capacitor writes it into `strings.xml` (`editProjectSettingsAndroid`), which escapes
 * `&`, `<` and both quotes. Capacitor leaves a backslash as it is, which Android reads as an
 * escape, so {@link identities} refuses a name with one; it is escaped first here all the same, so
 * the quotes' escapes stay escapes whatever the name.
 */
export function xmlName(name) {
  return String(name)
    .replace(/\\/g, '\\\\')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/"/g, '\\"')
    .replace(/'/g, "\\'")
}

/** The release's identity, from the app's config, and the dev build's. */
export function identities(config) {
  const { appId, appName } = config ?? {}
  if (typeof appId !== 'string' || !appId || typeof appName !== 'string' || !appName) {
    throw new Error('the config names no appId and appName')
  }
  if (appName.includes('\\')) {
    throw new Error('the appName has a backslash, which strings.xml reads as an escape')
  }
  return {
    release: { id: appId, name: appName },
    dev: { id: appId + DEV_ID_SUFFIX, name: appName + DEV_NAME_SUFFIX },
  }
}

/** The `strings.xml` lines an identity sets, as `cap add` writes them. */
function stringLines({ id, name }) {
  return [
    ['app_name', xmlName(name)],
    ['title_activity_main', xmlName(name)],
    ['package_name', id],
    ['custom_url_scheme', id],
  ].map(([key, value]) => `<string name="${key}">${value}</string>`)
}

const count = (text, part) => text.split(part).length - 1

/** *text* with its one *from* made *to*; as it is when it holds one *to* and no *from*. */
function once(text, from, to, file) {
  const [froms, tos] = [count(text, from), count(text, to)]
  if (froms === 1 && tos === 0) return text.replace(from, () => to)
  if (froms === 0 && tos === 1) return text
  throw new Error(`${file}: expected one ${from} or one ${to}, found ${froms} and ${tos}`)
}

/**
 * The hook: on Android, give the project the dev build's id and name, unless the release stamp
 * marked it. Throws, having written nothing, when the project is not as `cap add` writes it.
 */
export function devIdentity(env = process.env, log = console.log) {
  if (env.CAPACITOR_PLATFORM_NAME !== 'android') return { changed: false }
  const root = env.CAPACITOR_ROOT_DIR || process.cwd()
  const config = env.CAPACITOR_CONFIG ? JSON.parse(env.CAPACITOR_CONFIG) : {}
  const { release, dev } = identities(config)
  const app = join(root, androidFolder(config), 'app')
  const gradleFile = join(app, 'build.gradle')
  const stringsFile = join(app, 'src', 'main', 'res', 'values', 'strings.xml')
  const gradle = readFileSync(gradleFile, 'utf8')
  const strings = readFileSync(stringsFile, 'utf8')
  if (gradle.includes(RELEASE_MARK)) {
    // A project the release stamp wrote keeps the release identity, so a build from it signed
    // by this machine's key would stand in the release's way again: say so on every copy.
    log(
      `android: ${gradleFile} holds the release identity (${release.id}), written by the release` +
        ' stamp, so this copy keeps it. A build from it signed by any key but the release key' +
        ' blocks the release app on a phone: regenerate android/ (npm run add:android) for a dev build',
    )
    return { changed: false, stamped: true }
  }

  const devGradle = once(gradle, `applicationId "${release.id}"`, `applicationId "${dev.id}"`, gradleFile)
  const [from, to] = [stringLines(release), stringLines(dev)]
  const devStrings = from.reduce((text, line, i) => once(text, line, to[i], stringsFile), strings)
  const changed = devGradle !== gradle || devStrings !== strings
  if (devGradle !== gradle) writeFileSync(gradleFile, devGradle)
  if (devStrings !== strings) writeFileSync(stringsFile, devStrings)
  if (changed) {
    log(
      `android: a dev build, ${dev.id} ("${dev.name}"), so it installs beside the release app;` +
        ' only the release stamp (scripts/stamp_android.py) gives it the release identity',
    )
  }
  return { changed, stamped: false }
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  try {
    devIdentity()
  } catch (err) {
    console.error(`android: could not make this a dev build: ${err.message}`)
    process.exit(1)
  }
}
