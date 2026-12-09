# Tooling

The reasons behind how the repository's own tools under `scripts/` and `tools/` work. Code that
holds one of these points here with a `why:` line.

## Notes: ci

### JavaScript deep runs

A deep run of the JavaScript tests takes every test that reads the source tree.

The tier runner (`python -m tools.ci tier`) plans the JavaScript tests in three halves, each a
module of `tools/ci` that maps its own paths and plans its own steps: `tier_web` (Vitest),
`tier_desktop` (the desktop shell's `node --test`) and `tier_e2e` (the Playwright journeys).

- A test file's tier is its line in its suite's list (`web/src/test/tiers.txt`, the desktop's and
  the browser's) or its own `// @tier` line, never both.
- A web module is `web/<area>` for `web/src/<area>/`, one level deeper for `pages` and `lib`. A
  change anywhere else under `web/` but `web/e2e` is `web`, which takes every web deep file, and
  so is a change to a whole-tree trigger: the workspace's manifests and lock, the Node pin, and
  CI's config, workflows, actions and `tools/ci/`. A file outside `web/` that `web-unit`'s
  catalogue inputs name is `web/rails`.
- A deep run of a module takes the module's own deep files, the deep tests that import one of its
  files (directly or through other web files), and every web deep file that reads the source
  tree.
- A deep run over any change takes every web deep file that reads the source tree and every
  desktop source pin, whatever the change maps to.
- A desktop deep file is a source pin unless its note says it launches Electron, starts a gateway
  or runs per pull request in CI's security job. A note that says none of these is read as a pin.
- The browser journeys run for any web change, for a change to the gateway's web-facing Python
  (each file that serves a route the route census lists, and the web server's package whole), to
  what the journeys' harness runs outside `web/`, and to the gateway's manifest, lock and Python
  pin. Off linux/amd64 the pinned legs are not run locally, and the run names the legs it leaves
  to CI.
- A path no half maps is refused by name, and a diff that cannot be read stops the run.

Why:

- A test that reads the source tree guards every file it walks, added ones included, and files
  outside `web/` that no list of its inputs names in full. Out of quick it runs only in a deep
  run, so a deep run that left it out for a change it guards would let that change through.
- On any doubt a deep run takes more, never less: a change to the web's config, its test kit or a
  root file of `web/src`, a whole-tree trigger, and a desktop deep file with no known reason.
- The security tests the tiers hold still run on every pull request and queue run: the web's are
  quick, and the desktop's are quick but for five Electron tests that run per pull request.

What it rules out:

- A deep run over a change that leaves out a test that reads the source tree.
- A changed path no half maps passing without a word.
- A desktop deep file with no stated reason left out of a run over a change.

### Only what the clone has installed

The tier runner runs only the tools the clone has installed, and never installs or fetches one.

- The web half runs the web workspace's own scripts, `npm run test:quick` and
  `npm run test:deep -- <files>`, as CI does. The browser half runs Playwright through `npx --no`,
  which refuses to fetch a package the clone lacks.
- A step names the tools it needs. When one is not in a `node_modules/.bin` from the step's folder
  up to the repository root, the runner prints `run npm ci at the repository root first`, fails
  the half, and runs none of its later steps.
- The browser half checks the web build first. A build that is missing, stale or unstamped fails
  the half with `run make web-build first`, and no journey runs against it.
- On linux/amd64 the pinned legs run only when the image `web/e2e/visual-image.json` names is
  already in the host's docker. Otherwise the half stops with `run docker pull <image> first`.

Why:

- `npx` with no local copy fetches the registry's latest version and runs it: with no terminal,
  npm takes the fetch as agreed. That runs code the lockfile never pinned.
- `make web-build` runs `npm ci`, which deletes `node_modules`, reinstalls it and runs the
  dependencies' install scripts. A clone's `node_modules` can be a link into another clone, so an
  install from a test entry point can change a tree that is not its own.
- `docker run` pulls an image the host lacks, and the pinned Playwright image is several
  gigabytes. The legs start it from `web/e2e/run-pinned.mjs`, which the step check cannot read.

What it rules out:

- A planned step that calls a bare `npx`, `npm ci`, `npm install`, `npm exec` or
  `make web-build`. `tests/rails/test_tier_deep_runs_follow_every_change_tree.py` reads every
  JavaScript step the halves plan for it.
- A journey run against a web build older than the sources.
- A pinned leg that downloads its image.
