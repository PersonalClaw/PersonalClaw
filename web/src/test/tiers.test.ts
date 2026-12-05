// @module-tag tree-scan
import { describe, expect, it } from 'vitest'
import { join, relative, sep } from 'node:path'
import { filesUnder, readSource } from './sourceTree'
import {
  byTier,
  classify,
  E2E_TIER_LIST,
  isSecurityNote,
  isSecurityRail,
  otherTier,
  readsTree,
  SECURITY_LIST,
  securityProblems,
  taggedTier,
  TIER_LIST,
} from './tiers'

// ── Every web test file has one tier, from its list line or its tag; every tree rail is deep ──
//
// Closest existing test: `domCensus.test.ts`, which holds the dom/node split the same way. It
// cannot be extended: it proves which environment a file runs in, a fact the tier is independent
// of (a `node` file may be deep and a `dom` file quick), and it reads only `.test.ts` files.

const WEB = process.cwd()
const rel = (path: string) => relative(WEB, path).split(sep).join('/')
const testFiles = () =>
  filesUnder(join(WEB, 'src'), (name) => /\.(test|spec)\.tsx?$/.test(name)).map(rel)
const specFiles = () => filesUnder(join(WEB, 'e2e'), (name) => name.endsWith('.spec.ts')).map(rel)
const list = (path: string) => readSource(join(WEB, path))

describe('a file has one tier: its line in the list, or its own tag', () => {
  const text = [
    '# a comment, and a blank line below',
    '',
    'quick src/a.test.ts',
    'deep  src/b.test.tsx  # bench',
    'quick src/c.test.ts  # security rail',
  ].join('\n')
  const at = '//'
  const sources: Record<string, string> = {
    'src/t.test.ts': `${at} @vitest-${'environment'} jsdom\n${at} @tier deep — a bench\nimport { it } from 'vitest'\n`,
  }
  const read = (path: string) => sources[path] ?? "import { it } from 'vitest'\n"

  it('reads a line or a tag, past comments and blank lines', () => {
    const files = ['src/a.test.ts', 'src/b.test.tsx', 'src/c.test.ts', 'src/t.test.ts']
    const { entries, problems } = classify(text, files, read)
    expect(problems).toEqual([])
    expect(entries).toEqual([
      { tier: 'quick', path: 'src/a.test.ts', note: '', source: 'list' },
      { tier: 'deep', path: 'src/b.test.tsx', note: 'bench', source: 'list' },
      { tier: 'quick', path: 'src/c.test.ts', note: 'security rail', source: 'list' },
      { tier: 'deep', path: 'src/t.test.ts', note: 'a bench', source: 'tag' },
    ])
    expect(byTier(entries)).toEqual({
      quick: ['src/a.test.ts', 'src/c.test.ts'],
      deep: ['src/b.test.tsx', 'src/t.test.ts'],
    })
  })

  it('reads a tag only at the start of a line, never inside a string or a sentence', () => {
    expect(taggedTier(`${at} @tier quick\n`)).toEqual({ tier: 'quick', note: '' })
    expect(taggedTier(`const note = '${at} @tier deep'\n`)).toBeNull()
    expect(taggedTier(`${at} this file is not @tier deep\n`)).toBeNull()
    expect(taggedTier(`${at} @tier slow\n`)).toBeNull()
  })

  it('names a bad line, a file listed twice, a gone file, both sources, and neither', () => {
    const files = ['src/a.test.ts', 'src/b.test.tsx', 'src/new.test.ts', 'src/t.test.ts']
    const planted = [
      text.replace('quick src/c.test.ts  # security rail', 'slow src/c.test.ts'),
      'deep src/a.test.ts',
      'quick src/t.test.ts',
      'deep src/gone.test.ts',
    ].join('\n')
    expect(classify(planted, files, read).problems).toEqual([
      'line 5 is not `<quick|deep> <path>`: slow src/c.test.ts',
      'listed 2 times: src/a.test.ts',
      'gone: src/gone.test.ts',
      'no tier: src/new.test.ts (tag it `// @tier quick` or `// @tier deep`)',
      'listed and tagged: src/t.test.ts (keep one)',
    ])
  })

  it('gives a run of one tier the other tier to leave out, and refuses a hole or an unknown tier', () => {
    const files = ['src/a.test.ts', 'src/b.test.tsx', 'src/c.test.ts', 'src/t.test.ts']
    expect(otherTier(undefined, '', files, read, 'the list')).toEqual([])
    expect(otherTier('quick', text, files, read, 'the list')).toEqual(['src/b.test.tsx', 'src/t.test.ts'])
    expect(otherTier('deep', text, files, read, 'the list')).toEqual(['src/a.test.ts', 'src/c.test.ts'])
    expect(() => otherTier('slow', text, files, read, 'the list')).toThrow(/quick, deep, or unset/)
    expect(() => otherTier('quick', text, [...files, 'src/d.test.ts'], read, 'the list')).toThrow(
      /no one tier \(the list, or its tag\), or a security test is not quick:\n {2}no tier: src\/d\.test\.ts/,
    )
  })

  it('holds every security test quick with a security note, and every security note listed', () => {
    const files = ['src/a.test.ts', 'src/b.test.tsx', 'src/c.test.ts', 'src/t.test.ts']
    const { entries } = classify(text, files, read)
    expect(securityProblems(entries, '# the security tests\n\nsrc/c.test.ts\n')).toEqual([])
    const planted = ['src/a.test.ts', 'src/b.test.tsx', 'src/gone.test.ts', 'src/a.test.ts', 'two words'].join('\n')
    expect(securityProblems(entries, planted)).toEqual([
      'security list line 5 is not one path: two words',
      'security list names 2 times: src/a.test.ts',
      'a security test says no security note: src/a.test.ts',
      'a security test is deep: src/b.test.tsx',
      'a security test is gone or has no tier: src/gone.test.ts',
      'a security note on a file the security list does not name: src/c.test.ts',
    ])
    expect(() => otherTier('quick', text, files, read, 'the list', 'src/b.test.tsx\n')).toThrow(
      /a security test is not quick:\n {2}a security test is deep: src\/b\.test\.tsx/,
    )
    expect(isSecurityNote('security')).toBe(true)
    expect(isSecurityNote('a security test, held quick')).toBe(true)
    expect(isSecurityNote('bench')).toBe(false)
  })

  it('knows a security rail by a line\'s note or a tag\'s', () => {
    expect(isSecurityRail('security rail')).toBe(true)
    expect(isSecurityRail('a security rail over the source tree, held quick')).toBe(true)
    expect(isSecurityRail('security')).toBe(false)
    expect(isSecurityRail('a security test, held quick')).toBe(false)
  })

  it('knows a reader of the source tree by the walker, its tag or a file read', () => {
    for (const text of [
      "import { filesUnder } from '../../test/sourceTree'\n",
      '// @module-tag tree-scan\n',
      "import { readFileSync } from 'node:fs'\n",
      "import { readFile } from 'node:fs/promises'\n",
      'const text = readSource(path)\n',
      "const shell = (await import('./App.tsx?raw')).default\n",
    ]) {
      expect(readsTree(text), text).toBe(true)
    }
    expect(readsTree("import { render } from '@testing-library/react'\n")).toBe(false)
  })
})

const readWeb = (path: string) => readSource(join(WEB, path))

describe('the tree as it is', () => {
  it('every web test file under src has exactly one tier, and both tiers hold files', () => {
    const { entries, problems } = classify(list(TIER_LIST), testFiles(), readWeb)
    expect(problems, `${TIER_LIST} or a tag: one tier per test file`).toEqual([])
    const split = byTier(entries)
    expect(split.quick.length).toBeGreaterThan(100)
    expect(split.deep.length).toBeGreaterThan(100)
  })

  it('every web security test is quick and says so, and every security note is on the list', () => {
    const { entries } = classify(list(TIER_LIST), testFiles(), readWeb)
    expect(securityProblems(entries, list(SECURITY_LIST)), SECURITY_LIST).toEqual([])
    expect(entries.filter(({ note }) => isSecurityNote(note)).length).toBeGreaterThan(100)
  })

  it('every journey under e2e has exactly one tier, and the smoke is the quick one', () => {
    const { entries, problems } = classify(list(E2E_TIER_LIST), specFiles(), readWeb)
    expect(problems, `${E2E_TIER_LIST} or a tag: one tier per spec`).toEqual([])
    expect(byTier(entries).quick).toEqual(['e2e/smoke.spec.ts'])
  })

  it('every test file that reads the source tree is deep, or a security rail held quick', () => {
    const { entries } = classify(list(TIER_LIST), testFiles(), readWeb)
    const quickReaders = entries.filter(
      ({ tier, path, note }) => tier === 'quick' && !isSecurityRail(note) && readsTree(readWeb(path)),
    )
    expect(
      quickReaders.map(({ path }) => path),
      'a test that reads the source tree is a rail over it: make it deep, with why',
    ).toEqual([])
    const deepRails = entries.filter(({ tier, note }) => tier === 'deep' && isSecurityRail(note))
    expect(deepRails.map(({ path }) => path), 'a security rail note is a quick hold').toEqual([])
  })
})
