"use strict";
// ── Every desktop test file has one tier: its line in the list, or its own tag ────────
//
// Closest existing test: `web/src/test/tiers.test.ts`, which holds the web's test files to their
// tiers. It cannot be extended: it runs under Vitest in `web/` and walks `web/src` only, while
// these files run under `node --test` and the tier runner they need is `test/tierRun.js`.

const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { classify, desktopTiers, taggedTier, SECURITY_PER_PR, PER_PR } = require("./tierRun");

const ROOT = join(__dirname, "..");
const read = (rel) => readFileSync(join(ROOT, rel), "utf8");

const at = "//";

test("a file's tier is its line or its tag; a bad line, a twin, a gone file, both, neither are named", () => {
  const text = "# a comment\n\nquick test/a.test.js\ndeep  test/b.test.js  # electron\n";
  const sources = { "test/t.test.js": `"use strict";\n${at} @tier deep — launches Electron\n` };
  const read = (rel) => sources[rel] || '"use strict";\n';
  const ok = classify(text, ["test/a.test.js", "test/b.test.js", "test/t.test.js"], read);
  assert.deepEqual(ok.problems, []);
  assert.deepEqual(ok.entries, [
    { tier: "quick", path: "test/a.test.js", note: "", source: "list" },
    { tier: "deep", path: "test/b.test.js", note: "electron", source: "list" },
    { tier: "deep", path: "test/t.test.js", note: "launches Electron", source: "tag" },
  ]);
  const planted = `${text}slow test/c.test.js\ndeep test/a.test.js\nquick test/t.test.js\n` +
    "deep test/gone.test.js\nquick test/built/d.test.js\n";
  const files = ["test/a.test.js", "test/built/d.test.js", "test/new.test.js", "test/t.test.js"];
  assert.deepEqual(classify(planted, files, read).problems, [
    "line 5 is not `<quick|deep> <path>`: slow test/c.test.js",
    "listed 2 times: test/a.test.js",
    "gone: test/b.test.js",
    "gone: test/gone.test.js",
    "no tier: test/new.test.js (tag it `// @tier quick` or `// @tier deep`)",
    "listed and tagged: test/t.test.js (keep one)",
    "a built-app test is deep: test/built/d.test.js",
  ]);
});

test("the tag is a line of its own that names quick or deep", () => {
  assert.deepEqual(taggedTier(`${at} @tier deep — launches Electron\n`), {
    tier: "deep",
    note: "launches Electron",
  });
  assert.equal(taggedTier(`"use strict";\n${at} @tier quick\n`).tier, "quick");
  assert.equal(taggedTier(`const note = '${at} @tier deep';\n`), null);
  assert.equal(taggedTier(`${at} @tier slow\n`), null);
});

test("every desktop test file has exactly one tier", () => {
  const { quick, deep, problems } = desktopTiers();
  assert.deepEqual(problems, [], "test/tiers.txt or a tag: one tier per test file");
  assert.ok(quick.length > 10 && deep.length > 10, `quick ${quick.length}, deep ${deep.length}`);
});

test("a file that starts a real Electron is deep, and so is every built-app test", () => {
  const { quick } = desktopTiers();
  const launches = quick.filter((rel) => /electronCommand\(/.test(read(rel)));
  assert.deepEqual(launches, [], "a test that starts Electron is deep");
  assert.deepEqual(quick.filter((rel) => rel.startsWith("test/built/")), []);
});

test("the per-PR security list only shrinks, and each file on it is deep", () => {
  // The five that run on every pull request: a file leaves only after a rewrite that a quick or
  // traced test covers, shown by planted bugs that it still catches.
  const ruled = new Set([
    "test/bridgeLoads.test.js",
    "test/electronHost.test.js",
    "test/electronInstall.test.js",
    "test/shellSmoke.test.js",
    "test/windowTrafficElectron.test.js",
  ]);
  const { deep } = desktopTiers();
  assert.ok(SECURITY_PER_PR.length > 0, `test/tiers.txt has a \`# ${PER_PR}\` line`);
  for (const rel of SECURITY_PER_PR) {
    assert.ok(ruled.has(rel), `${rel} joins the per-PR list: it only shrinks`);
    assert.ok(deep.includes(rel), `${rel} is deep, so the per-PR job is its every-change run`);
  }
});
