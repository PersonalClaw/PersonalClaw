"use strict";
// ── The desktop tests of one tier ───────────────────────────────────────────────────────
//
// `node test/tierRun.js quick|deep [file...]` runs `node --test` over the desktop test files of
// that tier. Each file has exactly one source for its tier: its line in `test/tiers.txt`
// (`<quick|deep> <path>`, then an optional `# note`), which classifies the files the shell had when
// the tiers began, or a line of its own, `// @tier quick` or `// @tier deep` (a deep one says why),
// which is how a new test says it. The run stops when a file has neither, has both, has two lines,
// or a line names a file that is gone, so no test goes unrun. Deep holds the files that launch a real
// Electron (set PCLAW_REQUIRE_ELECTRON=1 and the shared Electron dist, or they skip), the ones
// that start a gateway or wait on the wall clock, and the heaviest pins of the app's source; the
// cheap source pins stay quick (the desktop is one module, so its deep run takes every deep file
// whatever changed). The built-app tests (`test/built/`) are deep too, since they need the built
// app, so a deep run takes them only with `--built`; CI's web-build job runs them
// (`npm run test:built`). Files named on the line narrow the run.
//
// `node test/tierRun.js security` runs SECURITY_PER_PR, the `security per PR` notes: the
// deep security tests that need a real Electron, which run on every pull request and queue run, since what breaks them can come from
// outside desktop/ (the pages a window loads, the gateway's sign-in and origin answers, an
// Electron bump) where no map follows it. Today CI's desktop-unit runs every desktop file, these
// among them; when it runs quick, a required job of their own runs this, and
// tests/rails/test_tier_deep_runs_follow_every_change_tree.py holds that one of the two runs.
// Missing Electron fails them. The list only shrinks: a file leaves after a rewrite a quick or
// traced test covers.
//
// A quick run fails when a test in it skips: quick allows no skip, so a guard
// that fires on some host (no IPv6 loopback, a root user) stops the run there instead of passing
// with a case unrun. A run with no file to run fails too, unless it is a deep one.
//
// `npm run test` still runs every top-level file, as it always has.

const { readFileSync, readdirSync, rmSync } = require("node:fs");
const { join, relative, resolve } = require("node:path");
const { tmpdir } = require("node:os");
const { spawnSync } = require("node:child_process");

const ROOT = join(__dirname, "..");
const LIST = join(__dirname, "tiers.txt");
const SECURITY_LIST = join(__dirname, "security.txt");
/** One line of the list: `<tier> <path>`, then an optional `# note`. */
const LINE = /^(quick|deep)[ \t]+(\S+)(?:[ \t]+#[ \t]*(.*?))?[ \t]*$/;
/** A file's own tag line: `// @tier <tier>` at the start of a line, then its note. */
const TIER_TAG = /^[ \t]*\/\/[ \t]*@tier[ \t]+(quick|deep)\b[ \t]*(.*)$/m;
/** The note of a deep security test CI runs on every pull request (see the header). */
const PER_PR = "security per PR";

/** Every desktop test file on disk, relative to `desktop/`. */
function desktopTestFiles() {
  const out = [];
  for (const dir of [__dirname, join(__dirname, "built")]) {
    for (const name of readdirSync(dir).sort()) {
      if (name.endsWith(".test.js")) out.push(relative(ROOT, join(dir, name)));
    }
  }
  return out;
}

/** The tier and note the file whose source is *text* gives itself, else `null`. */
function taggedTier(text) {
  const m = TIER_TAG.exec(text);
  return m ? { tier: m[1], note: m[2].replace(/^[—-][ \t]*/, "").trim() } : null;
}

/** The tier of each of *files* from the list *text* and their own tags (*read* gives a file's
 *  source), and what is wrong: a line that is not an entry, a file listed twice, a line whose file
 *  is gone, a file both listed and tagged, a file with neither, a built-app test said quick. */
function classify(text, files, read) {
  const listed = [];
  const problems = [];
  text.split("\n").forEach((raw, i) => {
    const row = raw.trim();
    if (row === "" || row.startsWith("#")) return;
    const m = LINE.exec(row);
    if (m === null) {
      problems.push(`line ${i + 1} is not \`<quick|deep> <path>\`: ${row}`);
      return;
    }
    listed.push({ tier: m[1], path: m[2], note: m[3] || "", source: "list" });
  });
  const count = new Map();
  for (const { path } of listed) count.set(path, (count.get(path) || 0) + 1);
  const present = new Set(files);
  for (const [path, n] of count) if (n > 1) problems.push(`listed ${n} times: ${path}`);
  for (const path of [...count.keys()].sort()) if (!present.has(path)) problems.push(`gone: ${path}`);
  const byPath = new Map(listed.map((entry) => [entry.path, entry]));
  const entries = [];
  for (const path of [...present].sort()) {
    const line = byPath.get(path);
    const tag = taggedTier(read(path));
    if (line && tag) problems.push(`listed and tagged: ${path} (keep one)`);
    else if (line) entries.push(line);
    else if (tag) entries.push({ ...tag, path, source: "tag" });
    else problems.push(`no tier: ${path} (tag it \`// @tier quick\` or \`// @tier deep\`)`);
  }
  for (const { tier, path } of entries) {
    if (tier === "quick" && path.startsWith("test/built/")) {
      problems.push(`a built-app test is deep: ${path}`);
    }
  }
  return { entries, problems };
}

/** Whether a tier's *note* says it is a security test. */
function isSecurityNote(note) {
  return /^(a )?security\b/.test(note);
}

/** What is wrong with *entries* against the security list *text* (a path per line, `#` comments):
 *  a line that is not one path, a path listed twice, a listed file with no tier, a listed file
 *  that is deep but neither `security per PR` nor a built-app test, a listed file whose tier says
 *  no security note, and a security note on a file the list does not name. */
function securityProblems(entries, text) {
  const problems = [];
  const listed = new Map();
  text.split("\n").forEach((raw, i) => {
    const row = raw.trim();
    if (row === "" || row.startsWith("#")) return;
    if (/\s/.test(row)) {
      problems.push(`security list line ${i + 1} is not one path: ${row}`);
      return;
    }
    listed.set(row, (listed.get(row) || 0) + 1);
  });
  const byPath = new Map(entries.map((entry) => [entry.path, entry]));
  for (const [path, n] of listed) if (n > 1) problems.push(`security list names ${n} times: ${path}`);
  for (const path of [...listed.keys()].sort()) {
    const entry = byPath.get(path);
    const everyPr = entry && (entry.note.includes(PER_PR) || path.startsWith("test/built/"));
    if (entry === undefined) problems.push(`a security test is gone or has no tier: ${path}`);
    else if (entry.tier !== "quick" && !everyPr) problems.push(`a security test is deep: ${path}`);
    else if (!isSecurityNote(entry.note)) problems.push(`a security test says no security note: ${path}`);
  }
  for (const { path, note } of entries) {
    if (isSecurityNote(note) && !listed.has(path)) {
      problems.push(`a security note on a file the security list does not name: ${path}`);
    }
  }
  return problems;
}

/** Every desktop test file, relative to `desktop/`, by tier, with what is wrong with the list. */
function desktopTiers(
  text = readFileSync(LIST, "utf8"),
  files = desktopTestFiles(),
  read = (rel) => readFileSync(join(ROOT, rel), "utf8"),
  security = readFileSync(SECURITY_LIST, "utf8"),
) {
  const { entries, problems } = classify(text, files, read);
  problems.push(...securityProblems(entries, security));
  const out = { quick: [], deep: [], perPr: [], problems };
  for (const { tier, path, note } of entries) {
    out[tier].push(path);
    if (note === PER_PR || note.includes(`(${PER_PR})`)) out.perPr.push(path);
  }
  return out;
}

/** The deep security tests CI runs on every pull request (see the header). */
const SECURITY_PER_PR = desktopTiers().perPr;

module.exports = {
  classify,
  desktopTiers,
  securityProblems,
  taggedTier,
  SECURITY_PER_PR,
  PER_PR,
  TIER_TAG,
};

if (require.main === module) {
  const args = process.argv.slice(2);
  const withBuilt = args.includes("--built");
  const [tier, ...only] = args.filter((a) => a !== "--built");
  if (tier === "security") {
    if (process.env.PCLAW_REQUIRE_ELECTRON !== "1") {
      const why = "set PCLAW_REQUIRE_ELECTRON=1, so a missing Electron fails";
      process.stderr.write(`tier: security desktop: ${why}\n`);
      process.exit(2);
    }
    if (SECURITY_PER_PR.length === 0) {
      process.stderr.write(`tier: security desktop: test/tiers.txt has no \`# ${PER_PR}\` line\n`);
      process.exit(2);
    }
    const argv = ["--test", ...SECURITY_PER_PR];
    const run = spawnSync(process.execPath, argv, { cwd: ROOT, stdio: "inherit" });
    process.exit(run.status === null ? 1 : run.status);
  }
  if (tier !== "quick" && tier !== "deep") {
    process.stderr.write("usage: node test/tierRun.js quick|deep|security [--built] [file...]\n");
    process.exit(2);
  }
  const all = desktopTiers();
  if (all.problems.length) {
    process.stderr.write(
      `tier: ${tier} desktop: a test file has no one tier (test/tiers.txt, or its tag), or a ` +
        `security test is not run on every pull request:\n  ` +
        `${all.problems.join("\n  ")}\n`,
    );
    process.exit(2);
  }
  let files = withBuilt ? all[tier] : all[tier].filter((f) => !f.startsWith("test/built/"));
  if (only.length) {
    const wanted = new Set(only.map((f) => relative(ROOT, resolve(process.cwd(), f))));
    files = files.filter((f) => wanted.has(f));
  }
  if (files.length === 0) {
    process.stdout.write(`tier: ${tier} desktop: no file of this tier to run\n`);
    process.exit(tier === "deep" && !only.length ? 0 : 1);
  }
  const tap = join(tmpdir(), `desktop-tier-${process.pid}.tap`);
  const reporters = ["--test-reporter=spec", "--test-reporter-destination=stdout"];
  reporters.push("--test-reporter=tap", `--test-reporter-destination=${tap}`);
  const run = spawnSync(process.execPath, ["--test", ...reporters, ...files], {
    cwd: ROOT,
    stdio: "inherit",
  });
  let report = "";
  try {
    report = readFileSync(tap, "utf8");
  } catch {
    // No report: the run itself failed, and its status says so.
  } finally {
    rmSync(tap, { force: true });
  }
  const skipped = Number((/^# skipped (\d+)$/m.exec(report) || [0, 0])[1]);
  if (tier === "quick" && skipped > 0) {
    process.stderr.write(`tier: quick desktop: ${skipped} tests skipped, and quick allows none\n`);
    process.exit(1);
  }
  process.exit(run.status === null ? 1 : run.status);
}
