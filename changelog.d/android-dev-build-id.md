### Fixed

- **An Android build made from a checkout installs beside the release app, as PersonalClaw Dev with an app id of its own, so it can never stand in the way of a release's update: Android updates an installed app only with an APK signed by the same key, and a build made by hand carries its machine's key.**

### For maintainers

- **A release's Android APK must be signed by the release key and be newer than the last APK a release published: the sign job pins the key's certificate, and the release manifest reads the APK's app id, version, signer and versionCode before anything publishes. Every build also reads its APK for the release's app id and version, rehearsals included.**

### Notes

- **If your phone has a test build of the Android app from before 0.4.5, or one you built yourself from a checkout before 0.4.6, uninstall it once before you install this release's APK: the two are signed by different keys, so Android refuses one as an update of the other. Later releases install over this one in place.**
