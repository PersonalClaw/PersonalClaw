# Mobile release runbook (TestFlight + Play internal track)

How to take a clean checkout to an installable **iOS TestFlight build** and an
**Android Play internal-track build** of the companion shell (`mobile/`).
Written like the [release runbook](release-runbook.md): where a number, path, or
flag appears here it came from running the tool or reading its source, not from
memory. Steps that need Xcode, an Android SDK, or a store console could not be
run where this page was written and are marked **(not exercised)** — walk them
with the page open and fix the page where reality disagrees.

Steps marked **OWNER** need the owner's store accounts: the enrollments,
the console clicking, and the review answers. Everything else any maintainer
can do.

## What a mobile release actually is

The store builds have no CI job and no tag trigger: both stores require locally
signed uploads, so they are a maintainer-machine procedure. The one exception is
the Android APK every release can carry, which CI builds and signs
([A release's APK](#a-releases-apk)). The committed inputs are small and the
native projects are **regenerated, never committed** (`mobile/.gitignore`):

| Committed | Generated per release |
|---|---|
| `mobile/capacitor.config.json`, `mobile/www/` — the shell itself | `mobile/ios/`, `mobile/android/` — via `cap add` |
| `mobile/assets/` — the five images `@capacitor/assets` consumes, built by `mobile/scripts/generate_store_assets.py` from the brand assets | every AppIcon slot, adaptive-icon layer, and splash density — via `@capacitor/assets generate` |
| `mobile/store/PrivacyInfo.xcprivacy`, `mobile/store/play-data-safety.md` — the truthful no-data-collection declarations | — |
| `mobile/assets/android/res/` — the Android icon set `@capacitor/assets` wrote, for the release APK | — |

The consequence of "regenerated, never committed": every manual step you
perform inside `ios/` or `android/` (privacy manifest, push capability, version
stamp, `google-services.json`) **repeats on every regeneration**. They are kept
deliberately few and are the checklists below.

## A release's APK

`.github/workflows/android-apk.yml` builds the companion shell as a release APK and signs it
with one release key, so a phone can install a release straight from its GitHub page and every
later release installs over it in place.

- **On a release.** `release-artifacts.yml` calls it for every release and every weekly
  rehearsal. Its `build` job holds no secret. It regenerates `mobile/android` (`cap add`),
  copies the committed icon set over it, stamps the version
  (`scripts/stamp_android.py`), and runs `./gradlew assembleRelease` unsigned. The
  `sign` job runs only on a `v*` tag once the repository variable `ANDROID_APK` is `on`. It
  runs in the `android-signing` environment, behind the owner's approval, the one place the
  key lives. It signs (APK Signature Scheme v2 and v3), requires the certificate's SHA-256 to
  equal the `ANDROID_CERT_SHA256` variable, refuses a debug certificate, and checks the signed
  APK holds the same files as the unsigned one. It removes the key in an always() step. The
  release manifest stages `PersonalClaw-<version>.apk`, its `.sha256` and its SBOM. The GitHub
  Release attaches them, and `attest-apk` gives the APK build provenance after the release's
  approval.
- **It updates the app a phone has.** Android installs an update over an installed app only
  when the update is signed by the same key and its versionCode is larger; a phone refuses any
  other, and only an uninstall, which loses the app's data, gets past it. So the sign job pins
  the release key's certificate (`PINNED_CERT_SHA256`, the key that signed v0.4.5's APK): a
  variable naming any other certificate signs nothing. The build job reads the APK it made for
  the release's app id and name, the version and its versionCode, not debuggable, and a built
  manifest that sets `usesCleartextTraffic` to false on its `<application>` (the copy hook
  writes it) and names no network security config, on every rehearsal too. Before anything publishes, the release manifest reads the staged APK for all of
  that and one signer with the pinned certificate, then downloads, from its release page, the
  APK of the highest release below this one that published one, and requires the same app id, a
  lower versionCode and the pinned certificate on it too (`scripts/check_android_release.py`;
  `tests/rails/test_a_release_apk_updates_the_installed_app_tree.py`). A run again of a release
  leaves its own tag out and compares with the release before. A higher release, such as a
  later line's when a back-patch is cut, is passed over with a warning: phones that installed it
  take no update from the back-patch. A release after 0.4.5, the first to publish an APK, that
  finds no APK below it stops, since the release list was misread.
- **A dev build beside the release.** Every `mobile/android` that `cap add` makes is a dev build:
  its copy hook (`mobile/scripts/androidDevIdentity.mjs`, after `androidOriginRules.mjs`) gives
  it the release's app id with `.dev` after it and the name PersonalClaw Dev, so a build made
  from a checkout, signed by its machine's key, installs beside the release app and never stands
  in the way of its update. Only the stamp gives a build the release identity back
  (`dev.personalclaw.companion`, PersonalClaw), from the config the copy wrote, and it marks
  `app/build.gradle` so a later `cap sync` keeps it. A test build installed before 0.4.5, or a
  build made from a checkout before 0.4.6, has the release's id and another key, and has to be
  uninstalled once.
- **No key, no APK.** Without the key, the `sign` job says so in a notice and signs nothing. The
  manifest notes the release has no APK, and the release goes on without one. Nothing unsigned
  or debug-signed is ever uploaded under the signed name, and
  `tests/rails/test_ci_contract.py` holds the workflow to that.
- **A failed APK never stops a release.** On a release, `build` and `sign` go on past their own
  failure (`continue-on-error` on a `v*` tag ref alone), each ending with a `No Android APK`
  error that names it, and the release publishes everything else without the APK. `sign` runs
  only once this run's build uploaded its unsigned APK, so no one is asked to approve a signing
  that can only fail. A rehearsal, on main, fails loudly instead, so a broken build shows there
  first. While `ANDROID_APK` is off a release doesn't run the Android build at all, so no Gradle
  download runs in it. The manifest takes `android` skipped, and still needs every other job to
  succeed.
- **A release's APK, by hand.** `gh workflow run android-apk.yml -R PersonalClaw/PersonalClaw
  --ref v0.4.3` builds that tag as it is checked out, with no input choosing the code, and asks
  for the same approval. It uploads the signed APK as the run's `android-apk` artifact alone, and
  touches no release. On a branch the tag parser refuses the ref at the first step. The first
  tag that holds this workflow is v0.4.3: an older one has no stamp or icon set to build from.
- **Off a tag, no release key.** The `sign` job runs only on a `v*` tag ref, so `release.yml`
  dispatched on main and the weekly rehearsal skip it by its `if`. The environment, which admits
  `v*` tags alone, is never reached, so no approval is asked and the rehearsal stays green. While
  the key is on the runner the job checks nothing out and runs none of the repository's code:
  the one file it checks out, the build-record tool, runs after the key is removed.
- **Every rehearsal signs.** Off a `v*` tag, `sign-rehearsal` makes a throwaway key on its runner
  and runs `sign`'s own signing and checks with it, line for line, with no environment and no
  secret, and uploads nothing, so each rehearsal runs the check on the runner's apksigner before a
  release does. v0.4.4's release was the check's first run, and the runner's build-tools 37
  printed the signer in a form the check did not read. The check now
  finds the one signer's certificate SHA-256 whatever label apksigner gives it, and prints what
  apksigner said
  (`tests/rails/test_the_sign_check_reads_each_apksigner_output_tree.py`).
- **versionCode.** `((major × 1000 + minor) × 1000 + patch) × 100 + stage`. The stage is 99
  for a release, and `alpha.N` 0+N, `beta.N` 33+N, `rc.N` 66+N, where a bare `-rc` is the
  stage's first and N runs from 1 to 32, so 0.4.3 is 400399 and every prerelease of a version
  sits below it. A tag outside that scheme (a minor or patch over 999, a prerelease number of 0
  or over 32, any other suffix) stops the build rather than take a code out of order or share
  one: `tests/test_android_release_stamp.py`.
- **What it holds the downloads to.** The npm side comes from the root lockfile
  (`npm ci --workspace mobile`, no install scripts), and the Gradle wrapper is held to the
  checksum Gradle publishes for its distribution. Every library and plugin Gradle resolves, from
  Google's Maven repository, Maven Central and the Gradle plugin portal, is held to its sha256 in
  `mobile/gradle-verification/verification-metadata.xml`, as the npm side is to the lockfile's
  hashes. The build copies the record in after the regeneration and runs Gradle with
  `--dependency-verification strict`, so a changed download, or one the record doesn't hold,
  stops the build (`tests/rails/test_the_android_dependencies_are_verified_tree.py`). No
  publisher's key is trusted in place of a pin. The SBOM lists the npm side alone.
- **Refreshing the Gradle record.** A Capacitor or Android Gradle plugin upgrade changes what
  Gradle resolves, and the build then stops on the first download the record doesn't hold. On a
  scratch branch, run the release build once with `--write-verification-metadata sha256` in
  place of the strict flag and without the record copied in, and upload the
  `mobile/android/gradle/verification-metadata.xml` it writes. Before committing it, check it
  from a second network:
  `python3 -I mobile/scripts/check_gradle_record.py verification-metadata.xml downloads.log`,
  run with no token in its environment, streams every pinned artifact from the public
  repositories, hashes it, and logs every request in `downloads.log`. Nothing it fetches is
  written to disk. A record that signs instead of pins, trusting a key, fails the rail.
- **Push.** The release APK carries no `google-services.json`, so it has no push. Everything
  else in the companion works while the app is open. Turning on phone notifications ends in a
  named error instead **(not exercised on a handset)**. Push needs the owner's Firebase project
  ([Android → Play internal track](#android--play-internal-track)).
- **The icon set** under `mobile/assets/android/res/` was generated once from `mobile/assets/`
  with `@capacitor/assets` 4.0.0, so no image tool runs in CI.
  `tests/rails/test_the_android_icon_set_is_committed_tree.py` fails if a density's file is
  missing. To change it, regenerate (`npm run add:android` and `npm run assets:android`, both
  `--workspace mobile`), copy the files the assets step wrote over the folder, and get the
  owner's OK for the new icon.

### Setting up the key (once)

The owner makes the key, and no one else sees it or its password. Keep a backup of the
keystore file and its password somewhere safe and offline (a password manager holds both).
**Losing either means no release can ever update an installed copy in place again**: every
phone would have to uninstall and reinstall.

**The environment** (any admin): `android-signing`, with the owner as its required reviewer,
deploying from `v*` tags alone.

```bash
uid=$(gh api users/keyurgolani --jq .id)
gh api -X PUT repos/PersonalClaw/PersonalClaw/environments/android-signing --input - <<EOF
{"wait_timer": 0, "prevent_self_review": false,
 "reviewers": [{"type": "User", "id": $uid}],
 "deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}}
EOF
gh api -X POST repos/PersonalClaw/PersonalClaw/environments/android-signing/deployment-branch-policies -f name='v*' -f type=tag
```

**The key** (the owner). Every secret and the certificate's digest go into the environment, and
only there: never at repository or organization level, where a secret reaches every workflow a
branch runs.

0. A folder of its own, never inside a project folder, and kept out of any cloud sync that does
   not encrypt it. The steps after it run there:

   ```bash
   mkdir -p ~/PersonalClaw-signing && cd ~/PersonalClaw-signing
   ```

1. The keystore. keytool asks for the password twice and puts it on no command line. A PKCS12
   keystore keeps one password for the store and the key:

   ```bash
   keytool -genkeypair -v -keystore personalclaw-release.p12 -storetype PKCS12 \
     -alias personalclaw -keyalg RSA -keysize 4096 -validity 10000 -dname "CN=PersonalClaw"
   chmod 600 personalclaw-release.p12
   ```

2. The key into the environment, read from stdin:

   ```bash
   base64 < personalclaw-release.p12 | tr -d '\n' | gh secret set ANDROID_KEYSTORE_B64 --env android-signing -R PersonalClaw/PersonalClaw
   ```

3. Its password, which gh asks for without echoing it:

   ```bash
   gh secret set ANDROID_KEYSTORE_PASSWORD --env android-signing -R PersonalClaw/PersonalClaw
   ```

4. The certificate's SHA-256, an environment variable beside the key. Piped, keytool cannot hide
   its own password prompt on common JDKs, so the password is read first, without echo, and
   handed to keytool from the environment:

   ```bash
   printf 'Keystore password: '; read -rs KS_PASS; echo; export KS_PASS
   keytool -list -v -keystore personalclaw-release.p12 -alias personalclaw -storepass:env KS_PASS | sed -n 's/^.*SHA256: //p' | gh variable set ANDROID_CERT_SHA256 --env android-signing -R PersonalClaw/PersonalClaw
   unset KS_PASS
   ```

   The sign job compares it as apksigner prints a digest: it drops keytool's colons and
   lowercases it. It also holds it to the digest it pins (`PINNED_CERT_SHA256` in
   `android-apk.yml`, `RELEASE_CERT_SHA256` in `scripts/check_android_release.py`), so another
   key changes both, in a reviewed change. A new key is a new app to every phone that has the
   old one: each would have to uninstall it.

**Turning it on** (an admin, last): the repository variable `ANDROID_APK` set to `on`. Until
then a release runs no Android build and signs nothing.

```bash
gh variable set ANDROID_APK --body on -R PersonalClaw/PersonalClaw
```

## Prerequisites

| | Needs |
|---|---|
| both | Node (repo root `npm ci`), the repo venv (asset regeneration only) |
| iOS | macOS + **full Xcode** (not just Command Line Tools), signed into Xcode with the owner's Apple ID. CocoaPods is **not** required: Capacitor 8's `cap add ios` generates a Swift Package Manager project (verified — the generated `ios/App/CapApp-SPM/Package.swift` pins `capacitor-swift-pm` 8.5.0) |
| Android | JDK 21+ (Capacitor 8 compiles for Java 21) and an Android SDK (`ANDROID_HOME` set; Android Studio is the easy way to get both) |
| **OWNER** | Apple Developer Program ($99/yr) and Google Play Console ($25 once) enrollments; a Firebase project for FCM if push is wanted on Android |

## Versioning — where the version lives

The shell's version of record is `mobile/package.json` → `version`. The native
projects regenerate with template defaults — verified: iOS
`MARKETING_VERSION = 1.0` / `CURRENT_PROJECT_VERSION = 1` in
`ios/App/App.xcodeproj`, Android `versionName "1.0"` / `versionCode 1` in
`android/app/build.gradle` — so stamping is a per-release step:

| Platform | User-facing version (set to `mobile/package.json`) | Build number (monotonic per upload) |
|---|---|---|
| iOS | `MARKETING_VERSION` (Xcode → App target → General → Version) | `CURRENT_PROJECT_VERSION` (→ Build) |
| Android | `versionName` in `android/app/build.gradle` | `versionCode` in the same block |

The release APK ([A release's APK](#a-releases-apk)) is stamped by CI instead: its versionName
is the release's own version, and its versionCode is derived from it.

Both stores refuse a reused build number (App Store Connect lists uploaded
builds per version; Play rejects a duplicate `versionCode` outright), so "last
uploaded + 1" is recoverable from the consoles if you lose count. Bump
`mobile/package.json` in the PR that changes the shell, not during the build.

## From a clean checkout (both platforms)

```bash
npm ci                                 # repo root — single-root lockfile
npm run test:mobile                    # the shell's own gate, node only
```

The five source images in `mobile/assets/` are committed; regenerate them
**only when the brand assets changed**, and commit the result:

```bash
.venv/bin/python mobile/scripts/generate_store_assets.py
```

## iOS → TestFlight

```bash
npm run add:ios --workspace mobile     # generates mobile/ios/ (gitignored)
npm run assets:ios --workspace mobile  # icons + splash into the Xcode asset catalog
```

Both verified: `cap add ios` emits the SPM project with the
`@capacitor/push-notifications` plugin picked up, and the assets step writes 7
resources (the 1024px AppIcon plus universal light/dark splash at 1x/2x/3x)
into `ios/App/App/Assets.xcassets/`.

Then the regeneration checklist — the manual steps a fresh `ios/` loses:

1. **Privacy manifest.** Copy `mobile/store/PrivacyInfo.xcprivacy` to
   `ios/App/App/PrivacyInfo.xcprivacy`, then in Xcode (`npm run open:ios
   --workspace mobile`) File → *Add Files to "App"* → select it with **App
   target membership** checked. The generated project ships without one
   (verified against the 8.5 template), and Apple has required it in App Store
   submissions since spring 2024. **(Xcode half not exercised)**
2. **Signing.** App target → Signing & Capabilities → Team = the owner's team,
   automatic signing. Bundle id is `dev.personalclaw.companion` from
   `capacitor.config.json`. **(not exercised)**
3. **Push capability.** Same tab → *+ Capability* → **Push Notifications**, and
   **Background Modes** with *Remote notifications* checked — the shell wires
   `@capacitor/push-notifications`, and without the `aps-environment`
   entitlement registration fails at runtime. **(not exercised)**
4. **Version stamp** per the table above.

Archive and upload — Xcode is the primary path **(not exercised)**:

- Product → *Archive* → Organizer → *Distribute App* → **App Store Connect** →
  Upload. TestFlight picks the build up after processing.
- CLI alternative: `npm run build:ios --workspace mobile --
  --xcode-team-id=<TEAMID>` — the CLI's export method defaults to
  `app-store-connect` with automatic signing (flags verified from
  `npx cap build --help` at 8.5.0); upload the resulting `.ipa` with
  Transporter.app.

**OWNER — App Store Connect.** Register the bundle id, create the app record,
answer App Privacy with **Data Not Collected** (the walk-through in
[`mobile/store/play-data-safety.md`](../../mobile/store/play-data-safety.md)
is store-agnostic — same facts, same answer), add an internal TestFlight group.
Internal testing needs no App Review. Setting
`ITSAppUsesNonExemptEncryption = NO` in `ios/App/App/Info.plist` (the app uses
only standard TLS) skips the per-build export-compliance question — a
regeneration-checklist item if you adopt it.

## Android → Play internal track

```bash
npm run add:android --workspace mobile     # generates mobile/android/ (gitignored)
npm run assets:android --workspace mobile  # icons + splash into android/app/src/main/res/
```

Both verified: the assets step writes 74 resources — adaptive-icon foreground/
background layers per density, round + legacy launcher icons, and light/dark
splash per density/orientation.

Regeneration checklist:

1. **Push (optional).** Drop the owner-held `google-services.json` (Firebase
   console → the Android app with package `dev.personalclaw.companion`) into
   `mobile/android/app/`. The generated `app/build.gradle` applies the
   `google-services` plugin only when that file is present, and logs *"Push
   Notifications won't work"* when it is absent (verified in the generated
   gradle). Keep the file out of the repo. That is the release's package, so it serves a stamped
   build (step 2); a dev build's is `dev.personalclaw.companion.dev`, which needs a Firebase app
   of its own.
2. **The release identity and version.** `python3 -I scripts/stamp_android.py mobile/android
   <version>` gives the project the release's app id and name, the version and its versionCode
   ([A release's APK](#a-releases-apk)), and the Gradle wrapper's checksum. Without it the bundle
   is a dev build, `dev.personalclaw.companion.dev`, which Play takes as another app. The
   `cap sync` that `npm run build:android` runs first keeps the stamped identity, and says so on
   every copy. After the bundle, regenerate the project (`npm run add:android` in `mobile/`
   after removing `mobile/android`): a build from a stamped project signed by your own key has
   the release's id, so it blocks the release app on any phone it is installed on.

Signing — once, **OWNER**: create an upload keystore and keep it (plus its
passwords) out of the repo; opt the app into **Play App Signing** at first
upload so a lost upload key is recoverable:

```bash
keytool -genkeypair -v -keystore upload.jks -alias upload \
  -keyalg RSA -keysize 2048 -validity 9125
```

Build the signed bundle **(not exercised — no Android SDK where this page was
written)**:

```bash
npm run build:android --workspace mobile -- \
  --keystorepath /path/to/upload.jks --keystorealias upload \
  --androidreleasetype AAB
# prompts aside, expect android/app/build/outputs/bundle/release/*.aab
```

The flag set is verified against `npx cap build --help` at 8.5.0 (passwords can
go on the command line as `--keystorepass`/`--keystorealiaspass`, but letting
gradle prompt keeps them out of shell history).

**OWNER — Play Console.** Create the app, fill **App content → Data safety**
by transcribing [`mobile/store/play-data-safety.md`](../../mobile/store/play-data-safety.md)
(answer: no collection, no sharing), create an **Internal testing** release,
upload the `.aab`, add testers by email, and share the opt-in link. Internal
testing propagates in minutes and needs no review.

## The push leg, end to end

The store build is what finally exercises the on-device vendor leg (no rail
in this repo can): shell registers via `@capacitor/push-notifications` → the
served companion POSTs the token to the user's gateway
(`/api/push/relay-register`, `web/src/app/nativePush.ts`) → the gateway's
`relay` backend forwards **ids-only** pings through the user-configured
`mobile.relay_url` (`tests/test_relay_push.py` proves the envelope is
content-free). Record the first real handset round-trip in
The validation log when it happens.

## Provenance of this page

Walked on 2026-09-05 against Capacitor **8.5.0** from a clean worktree, macOS,
no CocoaPods installed: root `npm ci`, `npm run test:mobile`,
`cap add ios` (SPM project, push plugin detected), `cap add android`,
`@capacitor/assets generate` for both platforms (7 iOS + 74 Android resources
from `mobile/assets/`), the asset-source regeneration script, and
`cap build --help` for the exact flag names. Confirmed by inspection: the iOS
template carries no app-level privacy manifest; the Android template's
`google-services.json` guard; both templates' version-field defaults.

Not exercised here, and therefore the steps to watch on first walk-through:
everything inside Xcode (add-files, signing, capability, archive, upload), the
Android release build itself, both store consoles, and any real handset.
