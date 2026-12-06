### Added

- **`make quick` runs the web, desktop and browser quick tests beside the Python ones, and `make deep-changed` runs the deep tests a change can reach, through the web's imports, the gateway's web-facing routes and the files the desktop loads, and every test that reads the source tree on any change. A suite whose tools are not installed, or a stale web build, stops with the command to run; nothing installs.**
