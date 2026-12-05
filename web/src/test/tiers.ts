// ── Which test files are quick and which are deep ──────────────────────────────────────
//
// Every web test file is one of two tiers:
//
// * **quick** runs on every change, locally and in CI's pull-request gate and merge queue. It is
//   hermetic and deterministic, and it tests a module's public seam: what a component renders and
//   does, what a hook or a reader returns.
// * **deep** runs once for the module a change touches, before the change is called done, and at
//   a release for the modules changed since the last one. It is never run on every change.
//
// Each file has exactly one source for its tier. Either its line in the list, `src/test/tiers.txt`
// (and `e2e/tiers.txt` for the browser journeys), `<quick|deep> <path from web/>` with an optional
// `# note`, which classifies the files the suite had when the tiers began; or a line of its own,
// `// @tier quick` or `// @tier deep` (a deep one says why), which is how a new test says it, so
// nobody edits the shared list to add one. There is no default: a run of one tier refuses to start
// while a test file has no tier, has both a line and a tag, has two lines, or a line names a file
// that is gone. A file that reads the source tree (the suite's walker `sourceTree.ts`, the
// `tree-scan` module tag, a file read of its own, or a `?raw` import of a source) is a rail over
// the tree, not a test of a module's seam, so it is deep: `tiers.test.ts` holds each to it. The one
// exception is a security rail, which stays quick (its note says `security rail`, a tag's
// `— a security rail ...`): a security test is not moved out of the every-change run without a
// security review. `src/test/security.txt` pins those: every file on it is quick and says a
// security note, and every security note is on it (`securityProblems`), so a demotion takes a
// reviewed removal from that list, never a tier edit alone.
//
// `vitest.config.ts` reads the list and the tags once per run: with `PCLAW_TIER=quick` it leaves
// every deep file out of every project, with `PCLAW_TIER=deep` every quick one, and unset it runs
// both, as the suite always has. `playwright.config.ts` does the same for the journeys.

export type Tier = 'quick' | 'deep'

/** The lists, relative to `web/`. */
export const TIER_LIST = 'src/test/tiers.txt'
export const E2E_TIER_LIST = 'e2e/tiers.txt'
export const SECURITY_LIST = 'src/test/security.txt'

/** One line of a list: `<tier> <path>`, then an optional `# note`. */
const LINE = /^(quick|deep)[ \t]+(\S+)(?:[ \t]+#[ \t]*(.*?))?[ \t]*$/

/** A file's own tag line: `// @tier <tier>` at the start of a line, then its note. */
export const TIER_TAG = /^[ \t]*\/\/[ \t]*@tier[ \t]+(quick|deep)\b[ \t]*(.*)$/m

/** A file's tier, by where it is said: its line in a list, or its own tag. */
export interface Entry {
  tier: Tier
  path: string
  note: string
  source: 'list' | 'tag'
}

/** The tier and note the file whose source is *text* gives itself, else `null`. */
export function taggedTier(text: string): { tier: Tier; note: string } | null {
  const m = TIER_TAG.exec(text)
  return m ? { tier: m[1] as Tier, note: m[2].replace(/^[—-][ \t]*/, '').trim() } : null
}

/** The tier of each of *files* (test files, relative to `web/`) from the list *text* and their own
 *  tags (*read* gives a file's source), and what is wrong: a line that is not an entry, a file
 *  listed twice, a line whose file is gone, a file both listed and tagged, a file with neither. */
export function classify(
  text: string,
  files: readonly string[],
  read: (path: string) => string,
): { entries: Entry[]; problems: string[] } {
  const listed: Entry[] = []
  const problems: string[] = []
  text.split('\n').forEach((raw, i) => {
    const row = raw.trim()
    if (row === '' || row.startsWith('#')) return
    const m = LINE.exec(row)
    if (m === null) {
      problems.push(`line ${i + 1} is not \`<quick|deep> <path>\`: ${row}`)
      return
    }
    listed.push({ tier: m[1] as Tier, path: m[2], note: m[3] ?? '', source: 'list' })
  })
  const count = new Map<string, number>()
  for (const { path } of listed) count.set(path, (count.get(path) ?? 0) + 1)
  const present = new Set(files)
  for (const [path, n] of count) if (n > 1) problems.push(`listed ${n} times: ${path}`)
  for (const path of [...count.keys()].sort()) if (!present.has(path)) problems.push(`gone: ${path}`)
  const byPath = new Map(listed.map((entry) => [entry.path, entry]))
  const entries: Entry[] = []
  for (const path of [...present].sort()) {
    const line = byPath.get(path)
    const tag = taggedTier(read(path))
    if (line && tag) problems.push(`listed and tagged: ${path} (keep one)`)
    else if (line) entries.push(line)
    else if (tag) entries.push({ ...tag, path, source: 'tag' })
    else problems.push(`no tier: ${path} (tag it \`// @tier quick\` or \`// @tier deep\`)`)
  }
  return { entries, problems }
}

/** The files of each tier in *entries*. */
export function byTier(entries: readonly Entry[]): Record<Tier, string[]> {
  const out: Record<Tier, string[]> = { quick: [], deep: [] }
  for (const { tier, path } of entries) out[tier].push(path)
  return out
}

/** Whether a tier's *note* says it is a security test: a list's `security` or `security rail`,
 *  or a tag's `— a security test ...` or `— a security rail ...`. */
export function isSecurityNote(note: string): boolean {
  return /^(a )?security\b/.test(note)
}

/** What is wrong with *entries* against the security list *text* (a path per line, `#` comments):
 *  a line that is not one path, a path listed twice, a listed file with no tier (gone, or not a
 *  test file), a listed file that is deep, a listed file whose tier says no security note, and a
 *  security note on a file the list does not name. */
export function securityProblems(entries: readonly Entry[], text: string): string[] {
  const problems: string[] = []
  const listed = new Map<string, number>()
  text.split('\n').forEach((raw, i) => {
    const row = raw.trim()
    if (row === '' || row.startsWith('#')) return
    if (/\s/.test(row)) {
      problems.push(`security list line ${i + 1} is not one path: ${row}`)
      return
    }
    listed.set(row, (listed.get(row) ?? 0) + 1)
  })
  const byPath = new Map(entries.map((entry) => [entry.path, entry]))
  for (const [path, n] of listed) if (n > 1) problems.push(`security list names ${n} times: ${path}`)
  for (const path of [...listed.keys()].sort()) {
    const entry = byPath.get(path)
    if (entry === undefined) problems.push(`a security test is gone or has no tier: ${path}`)
    else if (entry.tier !== 'quick') problems.push(`a security test is deep: ${path}`)
    else if (!isSecurityNote(entry.note)) problems.push(`a security test says no security note: ${path}`)
  }
  for (const { path, note } of entries) {
    if (isSecurityNote(note) && !listed.has(path)) {
      problems.push(`a security note on a file the security list does not name: ${path}`)
    }
  }
  return problems
}

/** The files of the other tier than `PCLAW_TIER` names, for a config's excludes: none when it is
 *  unset. Throws when it names neither tier, when *files* do not each have exactly one tier
 *  (`classify`), so no run of one tier starts with a file unclassified, or when the security list
 *  *security* (if given) does not hold (`securityProblems`). *what* names the list. */
export function otherTier(
  tier: string | undefined,
  text: string,
  files: readonly string[],
  read: (path: string) => string,
  what: string,
  security?: string,
): string[] {
  if (tier === undefined) return []
  if (tier !== 'quick' && tier !== 'deep') {
    throw new Error(`PCLAW_TIER is "${tier}": it is quick, deep, or unset`)
  }
  const { entries, problems } = classify(text, files, read)
  if (security !== undefined) problems.push(...securityProblems(entries, security))
  if (problems.length > 0) {
    const some = problems.slice(0, 8).join('\n  ')
    const why = `a test file has no one tier (${what}, or its tag), or a security test is not quick`
    throw new Error(`PCLAW_TIER=${tier}: ${why}:\n  ${some}`)
  }
  return byTier(entries)[tier === 'quick' ? 'deep' : 'quick']
}

/** What makes a test file a reader of the source tree: the suite's one walker, the tag that marks
 *  a tree scan, a file read of its own, or a source imported as text (`?raw`). */
export const READS_TREE = new RegExp(
  [
    String.raw`@module-tag[ \t]+tree-scan\b`,
    String.raw`from[ \t]+'[^']*\/sourceTree'`,
    String.raw`\breadFileSync\b`,
    String.raw`\breadSource\b`,
    String.raw`'node:fs(?:\/promises)?'`,
    String.raw`\?raw['"]`,
  ].join('|'),
)

/** Whether *text* reads the source tree. */
export function readsTree(text: string): boolean {
  return READS_TREE.test(text)
}

/** Whether *note* marks a security rail over the tree, which stays quick: a list's
 *  `security rail`, or a tag's `— a security rail ...`. */
export function isSecurityRail(note: string): boolean {
  return /^(a )?security rail\b/.test(note)
}
