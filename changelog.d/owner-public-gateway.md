### Added

- **The Android app opens your own PersonalClaw at a public https address, such as https://claw.example.com, once you confirm that one host in the phone's own dialog. It opens no other public host, and never over http.**

### Changed

- **On Android, a gateway at a Tailscale name, such as https://box.tail1234.ts.net, opens in the app only once you confirm it, as a public address does, and otherwise in the browser after the app says so.**

### Fixed

- **A public gateway address no longer gets "not on your private network" in the mobile app: the app says what it refused and what to enter instead, and on iOS it offers to open a public gateway in the browser.**
- **On Android, a gateway given over http opens in the browser after the app says so, instead of a blank page inside the app, and the app says what keeps it inside where something can: its https address, or an https name such as its Tailscale name that you confirm.**
- **The mobile app's address field takes a bare address such as 192.168.1.10:10000, as `personalclaw status` prints it.**
