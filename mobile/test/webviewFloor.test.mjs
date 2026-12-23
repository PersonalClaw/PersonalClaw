/**
 * The shell runs in whatever Android System WebView the phone has, so nothing it uses may be
 * newer than the WebView it says it needs. That floor is `android.minWebViewVersion` in
 * `capacitor.config.json`: 80, which the shell's own syntax sets (`?.` and `??`). Below it
 * Capacitor logs "System WebView is not supported" and loads the page anyway; the shell's modules,
 * one static import graph, then fail to parse together (a WebView older than 61 skips them), so
 * none of them runs and nothing connects,
 * and the page's one classic script, `shell/notice.js`, puts a notice that names the WebView the
 * app needs in place of the form. The notice is held to every WebView Android updates (`EVERY`).
 *
 * Versions are the first `webview_android` release in MDN's browser-compat-data 8.1.13. MDN lists
 * many features from Android 4.4 or earlier, before WebView had numbers of its own; those are
 * `EVERY` (37) here, the first WebView that Android updates apart from the system.
 *
 * What is read: every file under `www/` (each must be a kind read here, and every module must be
 * in the shell's one import graph); the syntax of every module and classic script, regular
 * expression patterns included; every global and member name they read, destructured ones
 * included; the page's elements, attributes and the values that select a behaviour; and the CSS,
 * which may not nest rules. Then the shell's own suites run on a node with every API in
 * `webview-floor/newer.mjs` deleted. Names are checked by name, so one two APIs share (`filter` on
 * an array, 37, and on an iterator, 122) passes the table on the older one; the run with the newer
 * one deleted is what catches that, for the APIs node has and the suites reach. A form, name or
 * value not in a table below fails until it is added with its version, or, for a field of the
 * shell's own, with where it comes from.
 *
 * `typescript` is the parser: the workspace root's copy, which `web/` declares and the root
 * `npm ci` that mobile-unit runs installs.
 */
// closest: tests/test_mobile_shell.py::test_the_shell_does_not_reach_into_the_web_bundle; not extended because
//   that suite runs without node, and these parse the shell with typescript and run its suites
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { createRequire } from 'node:module'
import { dirname, join, posix } from 'node:path'
import test from 'node:test'
import { fileURLToPath, pathToFileURL } from 'node:url'
import vm from 'node:vm'

import ts from 'typescript'

import { NEWER } from './webview-floor/newer.mjs'

const MOBILE = fileURLToPath(new URL('..', import.meta.url))
const WWW = join(MOBILE, 'www')
const CONFIG = JSON.parse(readFileSync(join(MOBILE, 'capacitor.config.json'), 'utf8'))
const FLOOR = CONFIG.android.minWebViewVersion
const EVERY = 37
const NEVER = Infinity
const FILES = readdirSync(WWW, { recursive: true }).filter((name) => statSync(join(WWW, name)).isFile())
  .map((name) => name.split('\\').join('/')).sort()
const MODULES = FILES.filter((name) => name.endsWith('.mjs'))
const CLASSIC = FILES.filter((name) => name.endsWith('.js'))
const PAGES = FILES.filter((name) => name.endsWith('.html'))
const STYLES = FILES.filter((name) => name.endsWith('.css'))
const ENTRY = 'shell/boot.mjs'
const SUITES = ['boot', 'network', 'registry', 'safeArea'].map((name) => `test/${name}.test.mjs`)

/** Each syntax kind the shell may use, by its `ts.SyntaxKind` name, with the WebView that parses it. */
const SYNTAX = Object.freeze({
  SourceFile: EVERY, EndOfFileToken: EVERY, Identifier: EVERY, StringLiteral: EVERY,
  NumericLiteral: EVERY, TrueKeyword: EVERY, FalseKeyword: EVERY, NullKeyword: EVERY,
  ThisKeyword: EVERY, Block: EVERY, ExpressionStatement: EVERY, IfStatement: EVERY,
  ReturnStatement: EVERY, ThrowStatement: EVERY, TryStatement: EVERY, CatchClause: EVERY,
  WhileStatement: EVERY, ForStatement: EVERY, ContinueStatement: EVERY, BreakStatement: EVERY,
  VariableStatement: EVERY, VariableDeclaration: EVERY, FunctionDeclaration: EVERY,
  FunctionExpression: EVERY, Parameter: EVERY, CallExpression: EVERY, NewExpression: EVERY,
  PropertyAccessExpression: EVERY, ElementAccessExpression: EVERY, BinaryExpression: EVERY,
  ConditionalExpression: EVERY, ParenthesizedExpression: EVERY, PrefixUnaryExpression: EVERY,
  PostfixUnaryExpression: EVERY, TypeOfExpression: EVERY, ObjectLiteralExpression: EVERY,
  PropertyAssignment: EVERY, ArrayLiteralExpression: EVERY, RegularExpressionLiteral: EVERY,
  AmpersandAmpersandToken: EVERY, BarBarToken: EVERY, EqualsEqualsEqualsToken: EVERY,
  EqualsEqualsToken: EVERY, ExclamationEqualsEqualsToken: EVERY, ExclamationEqualsToken: EVERY,
  GreaterThanToken: EVERY, LessThanToken: EVERY, GreaterThanEqualsToken: EVERY,
  LessThanEqualsToken: EVERY, MinusToken: EVERY, PlusToken: EVERY, AsteriskToken: EVERY,
  PercentToken: EVERY, SlashToken: EVERY, EqualsToken: EVERY, PlusEqualsToken: EVERY,
  QuestionToken: EVERY, ColonToken: EVERY, InstanceOfKeyword: EVERY, InKeyword: EVERY,
  ForOfStatement: 38,
  TemplateExpression: 41, TemplateHead: 41, TemplateMiddle: 41, TemplateTail: 41,
  TemplateSpan: 41, NoSubstitutionTemplateLiteral: 41,
  ArrowFunction: 45, EqualsGreaterThanToken: 45,
  ShorthandPropertyAssignment: 47,
  ClassDeclaration: 49, HeritageClause: 49,
  ExpressionWithTypeArguments: 49, Constructor: 49, SuperKeyword: 49, MethodDeclaration: 49,
  ObjectBindingPattern: 49, BindingElement: 49,
  AsyncKeyword: 55, AwaitExpression: 55,
  SpreadAssignment: 60,
  ImportDeclaration: 61, ImportClause: 61, NamedImports: 61, ImportSpecifier: 61, ExportKeyword: 61,
  QuestionDotToken: 80, QuestionQuestionToken: 80,
})

/** A declaration list by its keyword, which `ts.SyntaxKind` does not tell apart. */
const DECLARATIONS = Object.freeze({ var: EVERY, let: 49, const: 49, using: 134, 'await using': 134 })

/** Syntax a classic script may not hold: a module's, which it cannot parse. */
const MODULE_ONLY = new Set(['ImportDeclaration', 'ImportClause', 'NamedImports', 'ImportSpecifier', 'ExportKeyword'])

/** Regular expression flags, with the WebView that has each. */
const REGEX_FLAGS = Object.freeze({ g: EVERY, i: EVERY, m: EVERY, y: 49, u: 50, s: 62, d: 90, v: 112 })

/**
 * The parts of a regular expression `new RegExp` builds at run time that this check cannot read,
 * by module and the expression's text, with why each can only ever hold syntax every WebView has.
 */
const BUILT_PATTERNS = Object.freeze({
  'shell/network.mjs escaped.replace(/\\*/g, \'.*\')':
    'matchesHostPattern escapes every character a pattern gives meaning to on the line before, ' +
    'and writes each * as .*',
})

/** Globals the shell reads by name. */
const GLOBALS = Object.freeze({
  Array: EVERY, Boolean: EVERY, Error: EVERY, JSON: EVERY, Math: EVERY, Object: EVERY,
  Promise: EVERY, RegExp: EVERY, String: EVERY, URL: EVERY, Uint32Array: EVERY,
  clearTimeout: EVERY, console: EVERY, document: EVERY, encodeURIComponent: EVERY,
  setTimeout: EVERY, undefined: EVERY, window: EVERY, globalThis: 71,
})

/** Members the shell reads straight off a global, by `Global.member`. */
const QUALIFIED = Object.freeze({
  'Array.isArray': EVERY, 'JSON.parse': EVERY, 'JSON.stringify': EVERY, 'Math.floor': EVERY,
  'Math.min': EVERY, 'Math.random': EVERY, 'Object.freeze': EVERY, 'Promise.race': EVERY,
  'Promise.resolve': EVERY, 'console.error': EVERY, 'document.documentElement': EVERY,
  'document.getElementById': EVERY, 'globalThis.crypto': EVERY, 'window.addEventListener': EVERY,
})

/**
 * Every other member name the shell reads: the newest WebView API it means by that name, or,
 * for a field of the shell's own, where that field comes from.
 */
const MEMBERS = Object.freeze({
  addEventListener: EVERY, catch: EVERY, document: EVERY, documentElement: EVERY,
  endsWith: EVERY, filter: EVERY, find: 45, finally: 63, get: 49, getAttribute: EVERY,
  getComputedStyle: EVERY, getElementById: EVERY, getItem: EVERY, getPropertyValue: EVERY,
  getRandomValues: EVERY, hidden: EVERY, host: EVERY, hostname: EVERY, includes: 47,
  length: EVERY, localStorage: EVERY, location: EVERY, message: EVERY, name: EVERY,
  origin: EVERY, paddingBottom: EVERY, paddingLeft: EVERY, paddingRight: EVERY,
  paddingTop: EVERY, password: EVERY, pathname: EVERY, pop: EVERY, port: EVERY,
  preventDefault: EVERY, protocol: EVERY, push: EVERY, removeAttribute: EVERY, replace: EVERY,
  reverse: EVERY, searchParams: 51, setAttribute: EVERY, setItem: EVERY, slice: EVERY, some: EVERY,
  split: EVERY, startsWith: EVERY, style: EVERY, target: EVERY, test: EVERY, textContent: EVERY,
  then: EVERY, toUpperCase: EVERY, trim: EVERY, username: EVERY, value: EVERY,
  Capacitor: 'own: the bridge Capacitor gives the page, window.Capacitor',
  getPlatform: 'own: the Capacitor bridge',
  isPluginAvailable: 'own: the Capacitor bridge',
  nativePromise: 'own: the Capacitor bridge',
  ask: 'own: the OwnerGateway plugin (OwnerGatewayPlugin.java)',
  confirm: 'own: the OwnerGateway plugin',
  confirmed: 'own: the OwnerGateway plugin\'s answer',
  keeps: 'own: the OwnerGateway plugin\'s answer',
  refused: 'own: the OwnerGateway plugin\'s answer',
  saved: 'own: the OwnerGateway plugin',
  sent: 'own: the OwnerGateway plugin\'s answer',
  from: 'own: the keeper boot.mjs builds from the plugin\'s answer',
  gatewayUrl: 'own: a connect result, boot.mjs',
  ok: 'own: a connect result, boot.mjs',
  code: 'own: GatewayUrlError (network.mjs) and a plugin error',
  active: 'own: a registry entry (registry.mjs)',
  base_url: 'own: a registry entry',
  device_session_ref: 'own: a registry entry',
  endpoints: 'own: a registry entry',
  id: 'own: a registry entry',
  kind: 'own: a registry entry',
  label: 'own: a registry entry',
  raw: 'own: a connect option, the address the owner gave (boot.mjs)',
  scanned: 'own: a connect option, the text a pairing scan read (boot.mjs)',
  storage: 'own: a connect and start option, the page\'s localStorage (boot.mjs)',
  platform: 'own: a connect option, Capacitor\'s platform name (boot.mjs)',
  owner: 'own: a connect option, the public origin the owner confirmed (boot.mjs, network.mjs)',
  keeper: 'own: a connect option, whether the OwnerGateway plugin is there (boot.mjs, network.mjs)',
  doc: 'own: a start option, the page\'s document (boot.mjs)',
  view: 'own: a start option, the page\'s window (boot.mjs)',
  keeperWait: 'own: a start option, how long it waits for the plugin (boot.mjs)',
  baseUrl: 'own: a rememberGateway option (registry.mjs)',
  mintId: 'own: a rememberGateway option (registry.mjs)',
  top: 'own: an inset name (safeArea.mjs)',
  right: 'own: an inset name',
  bottom: 'own: an inset name',
  left: 'own: an inset name',
})

const HTML_TAGS = Object.freeze({
  html: EVERY, head: EVERY, meta: EVERY, title: EVERY, link: EVERY, body: EVERY, main: EVERY,
  h1: EVERY, p: EVERY, form: EVERY, label: EVERY, input: EVERY, button: EVERY, code: EVERY,
  script: EVERY,
})

const HTML_ATTRIBUTES = Object.freeze({
  lang: EVERY, charset: EVERY, name: EVERY, content: EVERY, rel: EVERY, href: EVERY, id: EVERY,
  class: EVERY, for: EVERY, type: EVERY, required: EVERY, placeholder: EVERY, src: EVERY,
  role: EVERY, hidden: EVERY, autocomplete: EVERY, autocapitalize: 43, spellcheck: 47,
  inputmode: 66,
})

/** Attributes whose value is the page's own text or a name of its own, which no WebView reads as a feature. */
const FREE_ATTRIBUTES = new Set(['id', 'class', 'for', 'href', 'src', 'placeholder', 'required', 'hidden'])

/** Every other attribute's values, by element and attribute: a value selects a behaviour a WebView may lack. */
const ATTRIBUTE_VALUES = Object.freeze({
  'html lang': { en: EVERY },
  'meta charset': { 'utf-8': EVERY },
  'meta name': { viewport: EVERY },
  'link rel': { stylesheet: EVERY },
  'input name': { gateway: EVERY },
  'input type': { text: EVERY },
  'input inputmode': { url: 66 },
  'input autocomplete': { url: EVERY },
  'input autocapitalize': { off: 43 },
  'input spellcheck': { false: 47 },
  'button type': { submit: EVERY, button: EVERY },
  'p role': { alert: EVERY },
  'script type': { module: 61 },
})

const VIEWPORT = Object.freeze({ width: EVERY, 'initial-scale': EVERY, 'viewport-fit': 135 })

const CSS_PROPERTIES = Object.freeze({
  'box-sizing': EVERY, margin: EVERY, 'min-height': EVERY, 'max-width': EVERY,
  background: EVERY, color: EVERY, font: EVERY, 'font-family': EVERY, 'font-size': EVERY,
  'font-weight': EVERY, display: EVERY, 'flex-direction': EVERY, 'justify-content': EVERY,
  opacity: EVERY, padding: EVERY, 'border-radius': EVERY, border: EVERY, outline: EVERY,
  'outline-offset': EVERY, 'color-scheme': 81, gap: 84,
})

const CSS_KEYWORDS = Object.freeze({
  'border-box': EVERY, flex: EVERY, column: EVERY, center: EVERY, auto: EVERY, inherit: EVERY,
  transparent: EVERY, solid: EVERY, 'sans-serif': EVERY, monospace: EVERY, canvas: EVERY,
  canvastext: EVERY, field: EVERY, fieldtext: EVERY, block: EVERY, none: EVERY, 'system-ui': 56,
  'safe-area-inset-top': 69, 'safe-area-inset-right': 69, 'safe-area-inset-bottom': 69,
  'safe-area-inset-left': 69, light: 81, dark: 81, accentcolor: NEVER, accentcolortext: NEVER,
})

const CSS_UNITS = Object.freeze({ '': EVERY, px: EVERY, rem: EVERY, '%': EVERY, vh: EVERY, dvh: 108 })
const CSS_FUNCTIONS = Object.freeze({ env: 69 })
const CSS_PSEUDO = Object.freeze({ root: EVERY, 'focus-visible': 86 })

/** Family names a font list may name: each falls back to the generic family the list ends with. */
const FONT_FAMILIES = new Set(['system-ui', '-apple-system', 'ui-monospace'])
const GENERIC_FAMILIES = new Set(['sans-serif', 'serif', 'monospace'])

/**
 * What the connect page loses on a WebView at the floor that lacks a feature it uses, for each
 * feature newer than the floor that has no fallback declaration before it. A property newer than
 * the floor carries the cost of those of its values that are no newer than itself
 * (`color-scheme: light dark`); a value newer than its property has a cost of its own.
 */
const DEGRADES = Object.freeze({
  'property color-scheme': 'WebView 80 draws the page light even when the phone is set to dark',
  'property gap': 'WebView 80 to 83 puts no space between the label, the field and the button, ' +
    'or between the screen\'s blocks',
  'selector :focus-visible': 'WebView 80 to 85 shows its own focus ring',
  'value accentcolor': 'no Android WebView has it: the Connect button keeps the WebView\'s own ' +
    'button colours, the status line has no border, and the focus ring is the WebView\'s own; ' +
    'iOS has it',
  'value accentcolortext': 'no Android WebView has it: the Connect button keeps the WebView\'s ' +
    'own text colour',
  'viewport viewport-fit': 'below WebView 135 the page\'s safe-area insets read 0px; on Android ' +
    'the WebView sits inside the system bars (adjustMarginsForEdgeToEdge: force), so the page ' +
    'needs none of its own',
})

const NOTICE = 'shell/notice.js'
const NOTICE_SELECTOR = '[data-shell="old"]'

/** `table`'s version for `key`, its own entry only: a key such as `constructor` is no feature. */
const versionIn = (table, key) => (Object.hasOwn(table, key) ? table[key] : undefined)

const kindNames = new Map()
for (const name of Object.keys(SYNTAX)) kindNames.set(ts.SyntaxKind[name], name)
const kindName = (kind) => kindNames.get(kind) ?? ts.SyntaxKind[kind]

function parseText(name, text) {
  const source = ts.createSourceFile(name, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.JS)
  assert.ok(Array.isArray(source.parseDiagnostics), 'typescript still keeps a file\'s syntax errors where this check reads them')
  return { source, diagnostics: source.parseDiagnostics }
}

/** A page's `html` less its comments, each from `<!--` to the next `-->`. */
function withoutComments(html) {
  let kept = ''
  let at = 0
  for (let open = html.indexOf('<!--'); open !== -1; open = html.indexOf('<!--', at)) {
    const close = html.indexOf('-->', open)
    assert.notEqual(close, -1, 'every comment in a page is closed')
    kept += html.slice(at, open)
    at = close + '-->'.length
  }
  return kept + html.slice(at)
}

const parse = (name) => parseText(name, readFileSync(join(WWW, name), 'utf8'))
const page = (name) => withoutComments(readFileSync(join(WWW, name), 'utf8'))
const styles = (name) => readFileSync(join(WWW, name), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '')

const where = (source, node) => `${source.fileName}:${source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1}`

function flagsVersion(flags) {
  return Math.max(EVERY, ...[...flags].map((flag) => versionIn(REGEX_FLAGS, flag) ?? NEVER))
}

/**
 * Every form a regular expression pattern uses, as `[form, version]`. It reads the syntax every
 * WebView has, and names what is newer; anything else it cannot read is `undefined`, so it fails.
 */
function patternForms(pattern, flags = '') {
  const forms = []
  const names = []
  const plainEscape = (next) => /^[dDwWsSbBnrtfv0]$/.test(next) || /^[\^$\\.*+?()[\]{}|/-]$/.test(next)
  const escape = (at, inClass) => {
    const next = pattern[at + 1]
    if (next === undefined) return forms.push(['a pattern that ends in a backslash', undefined]) && at + 1
    if (plainEscape(next) || (inClass && next === 'b')) return at + 2
    if (next === 'x' && /^[\da-fA-F]{2}$/.test(pattern.slice(at + 2, at + 4))) return at + 4
    if (next === 'u' && /^[\da-fA-F]{4}$/.test(pattern.slice(at + 2, at + 6))) return at + 6
    if (next === 'u' && pattern[at + 2] === '{') forms.push(['a code point escape \\u{}', 50])
    else if (next === 'c' && /^[a-zA-Z]$/.test(pattern[at + 2] ?? '')) return at + 3
    else if (/^[1-9]$/.test(next)) return at + 2
    else if (next === 'k') forms.push(['a named backreference \\k<>', 64])
    else if (next === 'p' || next === 'P') forms.push(['a Unicode property escape \\p{}', 64])
    else forms.push([`the escape \\${next}`, undefined])
    const end = pattern.indexOf(next === 'k' ? '>' : '}', at)
    return end === -1 ? pattern.length : end + 1
  }
  let at = 0
  while (at < pattern.length) {
    const char = pattern[at]
    if (char === '\\') {
      at = escape(at, false)
    } else if (char === '[') {
      at += pattern[at + 1] === '^' ? 2 : 1
      if (pattern[at] === ']') at += 1
      while (at < pattern.length && pattern[at] !== ']') at = pattern[at] === '\\' ? escape(at, true) : at + 1
      if (at >= pattern.length) forms.push(['a character class with no end', undefined])
      at += 1
    } else if (char === '(') {
      const rest = pattern.slice(at)
      if (/^\(\?[:=!]/.test(rest)) at += 3
      else if (/^\(\?<[=!]/.test(rest)) { forms.push(['a lookbehind (?<=)', 62]); at += 4 }
      else if (/^\(\?<[A-Za-z_$][\w$]*>/.test(rest)) {
        const name = rest.slice(3, rest.indexOf('>'))
        forms.push([names.includes(name) ? 'a group name used twice' : 'a named group (?<name>)', names.includes(name) ? 125 : 64])
        names.push(name)
        at += name.length + 4
      } else if (rest.startsWith('(?')) { forms.push(['group modifiers (?i:)', 125]); at += 2 }
      else at += 1
    } else {
      at += 1
    }
  }
  forms.push([`flags "${flags}"`, flagsVersion(flags)])
  return forms
}

/** Every syntax form a file uses, as `{ form, version, at }`. */
function syntaxOf(source) {
  const found = []
  const note = (form, version, node) => found.push({ form, version, at: where(source, node) })
  const pattern = (text, flags, node) => {
    for (const [form, version] of patternForms(text, flags)) note(`regular expression: ${form}`, version, node)
  }
  const builtHere = (node) => (ts.isNewExpression(node.parent) || ts.isCallExpression(node.parent)) &&
    node.parent.expression === node
  const declaredRegExp = (node) => (ts.isPropertyAccessExpression(node.parent) && node.parent.name === node) ||
    ((ts.isPropertyAssignment(node.parent) || ts.isMethodDeclaration(node.parent)) && node.parent.name === node)
  const insideFunction = (node) => {
    for (let up = node.parent; up; up = up.parent) {
      if (ts.isFunctionLike(up)) return true
    }
    return false
  }
  const walk = (node) => {
    const name = kindName(node.kind)
    if (ts.isVariableDeclarationList(node)) {
      const scoped = node.flags & ts.NodeFlags.BlockScoped
      const keyword = { 0: 'var', [ts.NodeFlags.Let]: 'let', [ts.NodeFlags.Const]: 'const',
        [ts.NodeFlags.Using]: 'using', [ts.NodeFlags.AwaitUsing]: 'await using' }[scoped]
      note(`a ${keyword ?? 'declaration of an unknown kind'} declaration`, DECLARATIONS[keyword], node)
    } else {
      note(name, Object.hasOwn(SYNTAX, name) ? SYNTAX[name] : undefined, node)
    }
    if (ts.isCatchClause(node) && !node.variableDeclaration) note('optional catch binding', 66, node)
    if (ts.isBindingElement(node) && node.dotDotDotToken && ts.isObjectBindingPattern(node.parent)) {
      note('object rest', 60, node)
    }
    if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.EqualsToken &&
      (ts.isObjectLiteralExpression(node.left) || ts.isArrayLiteralExpression(node.left))) {
      note('a destructuring assignment, whose names the name check cannot read: use a declaration', NEVER, node)
    }
    if (ts.isNumericLiteral(node) && node.getText(source).includes('_')) note('numeric separator', 75, node)
    if (ts.isAwaitExpression(node) && !insideFunction(node)) note('top-level await', 89, node)
    if (ts.isForOfStatement(node) && node.awaitModifier) note('for await', 63, node)
    if (ts.isCallExpression(node) && node.expression.kind === ts.SyntaxKind.ImportKeyword) {
      note('dynamic import(), which loads a module apart from the static graph', NEVER, node)
    }
    if (ts.isMetaProperty(node)) note('import.meta', NEVER, node)
    if (ts.isRegularExpressionLiteral(node)) {
      const text = node.getText(source)
      pattern(text.slice(1, text.lastIndexOf('/')), text.slice(text.lastIndexOf('/') + 1), node)
    }
    if (ts.isIdentifier(node) && node.text === 'RegExp' && !declaredRegExp(node) && !builtHere(node)) {
      note('RegExp read other than as `new RegExp(...)` or `RegExp(...)`, whose pattern the check then cannot read', NEVER, node)
    }
    if ((ts.isNewExpression(node) || ts.isCallExpression(node)) && ts.isIdentifier(node.expression) &&
      node.expression.text === 'RegExp') {
      const [body, flags] = node.arguments ?? []
      if (flags && !ts.isStringLiteralLike(flags)) note('RegExp flags not written as a literal', NEVER, node)
      const flagText = flags && ts.isStringLiteralLike(flags) ? flags.text : ''
      if (body && ts.isStringLiteralLike(body)) pattern(body.text, flagText, node)
      else if (body && ts.isTemplateExpression(body)) {
        pattern(body.head.text, flagText, node)
        for (const span of body.templateSpans) {
          pattern(span.literal.text, flagText, node)
          const built = `${source.fileName} ${span.expression.getText(source)}`
          note(`a RegExp pattern part built at run time (${built})`, Object.hasOwn(BUILT_PATTERNS, built) ? EVERY : NEVER, node)
        }
      } else note('a RegExp pattern not written as a literal or template', NEVER, node)
    }
    ts.forEachChild(node, walk)
  }
  walk(source)
  return found
}

/** Every name a file reads off the page's globals, as `{ table, name, at }`. */
function namesOf(source) {
  const declared = new Set()
  const collect = (node) => {
    const named = ts.isVariableDeclaration(node) || ts.isFunctionDeclaration(node) ||
      ts.isFunctionExpression(node) || ts.isParameter(node) || ts.isClassDeclaration(node) ||
      ts.isBindingElement(node) || ts.isImportSpecifier(node) || ts.isNamespaceImport(node) ||
      ts.isImportClause(node)
    if (named && node.name && ts.isIdentifier(node.name)) declared.add(node.name.text)
    ts.forEachChild(node, collect)
  }
  collect(source)
  const isGlobal = (node) => node && ts.isIdentifier(node) && !declared.has(node.text)
  const found = []
  const note = (table, name, node) => found.push({ table, name, at: where(source, node) })
  const member = (receiver, name, node) => {
    if (isGlobal(receiver)) note('QUALIFIED', `${receiver.text}.${name}`, node)
    else note('MEMBERS', name, node)
  }
  const destructured = (pattern, receiver) => {
    for (const element of pattern.elements) {
      if (element.dotDotDotToken) continue
      const key = element.propertyName ?? element.name
      if (ts.isIdentifier(key) || ts.isStringLiteralLike(key)) member(receiver, key.text, element)
      else note('MEMBERS', `a computed name, ${key.getText(source)}`, element)
      if (ts.isObjectBindingPattern(element.name)) destructured(element.name, undefined)
    }
  }
  const walk = (node) => {
    if (ts.isPropertyAccessExpression(node)) member(node.expression, node.name.text, node)
    if (ts.isElementAccessExpression(node) && ts.isStringLiteralLike(node.argumentExpression)) {
      member(node.expression, node.argumentExpression.text, node)
    }
    if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.InKeyword &&
      ts.isStringLiteralLike(node.left)) {
      member(node.right, node.left.text, node)
    }
    if ((ts.isVariableDeclaration(node) || ts.isParameter(node)) && ts.isObjectBindingPattern(node.name)) {
      destructured(node.name, ts.isVariableDeclaration(node) ? node.initializer : undefined)
    }
    if (ts.isIdentifier(node) && !declared.has(node.text)) {
      const up = node.parent
      const isPropertyName = (ts.isPropertyAccessExpression(up) && up.name === node) ||
        ((ts.isPropertyAssignment(up) || ts.isMethodDeclaration(up) || ts.isPropertyDeclaration(up) ||
          ts.isGetAccessor(up) || ts.isSetAccessor(up)) && up.name === node) ||
        (ts.isBindingElement(up) && up.propertyName === node) ||
        ts.isImportSpecifier(up) || ts.isExportSpecifier(up) || ts.isLabeledStatement(up) ||
        ts.isBreakOrContinueStatement(up)
      if (!isPropertyName) note('GLOBALS', node.text, node)
    }
    ts.forEachChild(node, walk)
  }
  walk(source)
  return found
}

/** A name read's version in the name tables, or `undefined` where it has none. */
function nameVersion({ table, name }) {
  return versionIn({ GLOBALS, QUALIFIED, MEMBERS }[table], name)
}

/** The page's tags, as `[whole, tag, attributes]` with the tag lowercased, and its attributes, lowercased. */
function tagsOf(html) {
  return [...html.matchAll(/<([a-zA-Z][a-zA-Z0-9-]*)((?:[^>"']|"[^"]*"|'[^']*')*)>/g)].map(([whole, tag, attributes]) => ({
    whole,
    tag: tag.toLowerCase(),
    attributes: [...attributes.matchAll(/([a-zA-Z][\w:-]*)(\s*=\s*"([^"]*)")?/g)]
      .map(([, name, , value]) => ({ name: name.toLowerCase(), value })),
  }))
}

/** Every module `name` imports, resolved against it, as paths under `www/`. */
function importsOf(name) {
  const { source } = parse(name)
  const out = []
  for (const statement of source.statements) {
    if ((ts.isImportDeclaration(statement) || ts.isExportDeclaration(statement)) && statement.moduleSpecifier) {
      const spec = statement.moduleSpecifier.text
      assert.match(spec, /^\.\.?\//, `${name} imports ${spec}, which is not one of the shell's own files`)
      out.push(posix.normalize(posix.join(posix.dirname(name), spec)))
    }
  }
  return out
}

/** A CSS file's rules, as `[selector, body]`; a rule nested in another fails, which no WebView at the floor reads. */
function rulesOf(css, name) {
  let depth = 0
  for (const char of css) {
    if (char === '{') depth += 1
    if (char === '}') depth -= 1
    assert.ok(depth >= 0 && depth <= 1, `${name}: a rule nested in another, which needs WebView 112 to 120`)
  }
  assert.equal(depth, 0, `${name}: every rule is closed`)
  assert.ok(!css.includes('@'), `${name}: no at-rule, which this check does not read`)
  return [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(([, selector, body]) => [selector.trim(), body])
}

test('the WebView floor is the one capacitor.config.json declares, and Capacitor reads that key', () => {
  assert.equal(FLOOR, 80,
    'android.minWebViewVersion is the shell\'s floor: `?.` and `??` need WebView 80')
  const capacitor = dirname(createRequire(import.meta.url).resolve('@capacitor/android/package.json'))
  const capConfig = readFileSync(join(capacitor, 'capacitor', 'src', 'main', 'java', 'com', 'getcapacitor',
    'CapConfig.java'), 'utf8')
  assert.match(capConfig,
    /minWebViewVersion = JSONUtils\.getInt\(configJSON, "android\.minWebViewVersion", DEFAULT_ANDROID_WEBVIEW_VERSION\);/,
    'Capacitor reads the floor from that key, so its "System WebView is not supported" log names this floor')
  const scripts = [...page('index.html').matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script\b[^>]*>/gi)]
  assert.deepEqual(scripts.map(([, attributes]) => attributes.trim()), ['src="shell/notice.js"', 'type="module" src="shell/boot.mjs"'],
    'two scripts, in this order: the classic notice for a WebView below the floor, then the shell\'s ' +
    'module, with no async or defer, so it runs before `load` or not at all')
  for (const [whole, , inline] of scripts) assert.equal(inline.trim(), '', `no inline code: ${whole}`)
  assert.equal((page('index.html').match(/<script\b/gi) ?? []).length, 2, 'and no script tag the pairs above missed')
})

test('every file the page can load is one this check reads, and every module is in the shell\'s one import graph', () => {
  const unknown = FILES.filter((name) => !/\.(html|css|mjs|js)$/.test(name))
  assert.deepEqual(unknown, [], 'a kind of file this check does not read')
  assert.deepEqual(PAGES, ['index.html'], 'one page')
  assert.deepEqual(CLASSIC, [NOTICE], 'one classic script, the notice')
  const linked = tagsOf(page('index.html')).filter(({ tag }) => tag === 'link')
    .map(({ attributes }) => attributes.find(({ name }) => name === 'href')?.value)
  assert.deepEqual(STYLES, linked.sort(), 'every stylesheet is the page\'s')
  const reached = new Set([ENTRY])
  for (const queue = [ENTRY]; queue.length;) {
    for (const next of importsOf(queue.shift())) {
      assert.ok(MODULES.includes(next), `${next} is a module under www/`)
      if (reached.has(next)) continue
      reached.add(next)
      queue.push(next)
    }
  }
  assert.deepEqual([...reached].sort(), MODULES, 'every module under www/ is in the graph boot.mjs starts, and only those')
  assert.ok(MODULES.length >= 5, `vacuity floor: ${MODULES}`)
})

test('every syntax form in the shell\'s modules parses on the WebView floor', () => {
  assert.ok(parseText('calibration.mjs', 'if (').diagnostics.length > 0,
    'the parser reports a syntax error where there is one, so "parses cleanly" means something')
  assert.ok(parseText('calibration.mjs', 'const { canParse } = URL').diagnostics.length === 0)
  const unknown = []
  const newer = []
  const kinds = new Set()
  let newest = 0
  for (const name of MODULES) {
    const { source, diagnostics } = parse(name)
    assert.equal(diagnostics.length, 0, `${name} parses cleanly`)
    for (const { form, version, at } of syntaxOf(source)) {
      kinds.add(form)
      if (version === undefined) unknown.push(`${form} at ${at}`)
      else if (version > FLOOR) newer.push(`${form} (WebView ${version}) at ${at}`)
      else newest = Math.max(newest, version)
    }
  }
  assert.ok(kinds.size >= 60, `vacuity floor: the walk saw ${kinds.size} forms`)
  assert.deepEqual(unknown, [],
    'a syntax form not on the list: add it to SYNTAX with the first WebView that parses it (MDN browser-compat-data)')
  assert.deepEqual(newer, [], `newer than the floor, WebView ${FLOOR}`)
  assert.equal(newest, FLOOR, 'the floor is what the shell\'s syntax needs, no higher')
})

test('every global and member name the shell\'s modules read is on the WebView floor list', () => {
  const unknown = []
  const newer = []
  let count = 0
  for (const name of MODULES) {
    for (const read of namesOf(parse(name).source)) {
      count += 1
      const version = nameVersion(read)
      if (version === undefined) unknown.push(`${read.table} ${read.name} at ${read.at}`)
      else if (typeof version === 'number' && version > FLOOR) newer.push(`${read.name} (WebView ${version}) at ${read.at}`)
    }
  }
  assert.ok(count >= 250, `vacuity floor: the walk read ${count} names`)
  assert.deepEqual(unknown, [],
    'a name not on the list: add it with the first WebView that has it (MDN browser-compat-data), ' +
    'or as "own: <where>" for a field of the shell\'s own')
  assert.deepEqual(newer, [], `newer than the floor, WebView ${FLOOR}`)
})

test('no field the shell calls its own shares a name with a WebView API newer than the floor that the shell could reach', () => {
  const instance = new Set()
  const statics = new Map()
  for (const [path] of NEWER) {
    const parts = path.split('.')
    const name = parts.pop()
    if (parts.includes('prototype')) instance.add(name)
    else statics.set(name, [...(statics.get(name) ?? []), parts[0] ?? 'globalThis'])
  }
  for (const name of ['at', 'replaceAll', 'formatRange']) assert.ok(instance.has(name), `vacuity floor: the newer list's members name ${name}`)
  for (const name of ['canParse', 'hasOwn', 'structuredClone']) assert.ok(statics.has(name), `vacuity floor: its statics name ${name}`)
  const reachable = (root) => Object.hasOwn(GLOBALS, root) || Object.hasOwn(QUALIFIED, `globalThis.${root}`) ||
    Object.hasOwn(QUALIFIED, `window.${root}`)
  const own = Object.entries(MEMBERS).filter(([, version]) => typeof version === 'string')
  assert.ok(own.length >= 20, `vacuity floor: ${own.length} own fields`)
  for (const [name, version] of own) {
    assert.match(version, /^own: \S/, `${name} says where it comes from`)
    assert.ok(!instance.has(name), `${name} is also a member of a WebView API newer than the floor, so "own" could hide it`)
    for (const root of statics.get(name) ?? []) {
      assert.ok(!reachable(root),
        `${name} is also a static of ${root} newer than the floor, and the shell reads ${root}, so "own" could hide it`)
    }
  }
  for (const [name, version] of Object.entries({ ...GLOBALS, ...QUALIFIED, ...MEMBERS })) {
    assert.ok(typeof version === 'string' || (Number.isFinite(version) && version >= EVERY), `${name} has a version`)
  }
})

test('the connect page\'s HTML uses no element, attribute or value newer than the WebView floor', () => {
  const tags = tagsOf(page('index.html'))
  assert.ok(tags.length >= 15, `vacuity floor: ${tags.length} tags`)
  const unknown = []
  const newer = []
  const used = new Set()
  let values = 0
  const check = (table, label, name, at) => {
    const found = table && versionIn(table, name)
    if (found === undefined) unknown.push(`${label} ${name} in ${at}`)
    else if (found > FLOOR) {
      if (Object.hasOwn(DEGRADES, `${label} ${name}`)) used.add(`${label} ${name}`)
      else newer.push(`${label} ${name} (WebView ${found}) in ${at}`)
    }
  }
  for (const { whole, tag, attributes } of tags) {
    check(HTML_TAGS, 'element', tag, whole)
    const viewport = tag === 'meta' && attributes.some(({ name, value }) => name === 'name' && value === 'viewport')
    for (const { name, value } of attributes) {
      check(HTML_ATTRIBUTES, 'attribute', name, whole)
      if (FREE_ATTRIBUTES.has(name)) continue
      if (name === 'content' && viewport) {
        for (const part of value.split(',')) check(VIEWPORT, 'viewport', part.split('=')[0].trim(), whole)
        continue
      }
      values += 1
      check(ATTRIBUTE_VALUES[`${tag} ${name}`], `${tag} ${name}=`, (value ?? '').toLowerCase(), whole)
    }
  }
  assert.ok(values >= 10, `vacuity floor: ${values} values read`)
  assert.deepEqual(unknown, [], 'an element, attribute or value not on the list: add it with its WebView version')
  assert.deepEqual(newer, [], 'newer than the floor, with no stated cost in DEGRADES')
  assert.deepEqual([...used], ['viewport viewport-fit'], 'the page\'s one feature newer than the floor')
})

test('the connect page\'s CSS has a fallback, or a stated cost, for each feature newer than the WebView floor', () => {
  const unknown = []
  const newer = []
  const used = new Set()
  const cost = (key, what) => {
    if (Object.hasOwn(DEGRADES, key)) used.add(key)
    else newer.push(what)
  }
  let declarations = 0
  let rules = 0
  for (const name of STYLES) {
    for (const [selector, body] of rulesOf(styles(name), name)) {
      rules += 1
      for (const [, pseudo] of selector.matchAll(/::?([a-z-]+)/g)) {
        const found = versionIn(CSS_PSEUDO, pseudo)
        if (found === undefined) unknown.push(`selector :${pseudo}`)
        else if (found > FLOOR) cost(`selector :${pseudo}`, `selector :${pseudo} (WebView ${found})`)
      }
      if (selector.includes('&')) unknown.push(`selector ${selector}: a nesting selector`)
      const earlier = []
      for (const declaration of body.split(';').map((part) => part.trim()).filter(Boolean)) {
        declarations += 1
        const colon = declaration.indexOf(':')
        const property = declaration.slice(0, colon).trim()
        const value = declaration.slice(colon + 1).trim()
        const propertyVersion = property.startsWith('--') ? 49 : versionIn(CSS_PROPERTIES, property)
        if (propertyVersion === undefined) unknown.push(`property ${property} in ${selector}`)
        else if (propertyVersion > FLOOR) cost(`property ${property}`, `property ${property} (WebView ${propertyVersion}) in ${selector}`)
        const families = /^font(-family)?$/.test(property) &&
          GENERIC_FAMILIES.has(value.split(',').pop().trim().split(/\s+/).pop())
        const tooNew = []
        for (const token of value.match(/-?[a-zA-Z_][\w-]*\(?|\d*\.?\d+[a-z%]*/g) ?? []) {
          let found
          if (token.endsWith('(')) found = versionIn(CSS_FUNCTIONS, token.slice(0, -1))
          else if (/^[\d.]/.test(token)) found = versionIn(CSS_UNITS, token.replace(/^[\d.]+/, ''))
          else if (families && FONT_FAMILIES.has(token.toLowerCase())) continue
          else found = versionIn(CSS_KEYWORDS, token.toLowerCase())
          if (found === undefined) unknown.push(`value ${token} in ${selector} { ${declaration} }`)
          else if (found > FLOOR) tooNew.push({ token: token.toLowerCase().replace(/^[\d.]+/, ''), version: found })
        }
        const fallback = earlier.some((before) => before.property === property && before.fits)
        for (const { token, version } of tooNew) {
          if (!fallback && (propertyVersion <= FLOOR || version > propertyVersion)) {
            cost(`value ${token}`, `${selector} { ${declaration} } (no fallback before it)`)
          }
        }
        earlier.push({ property, fits: tooNew.length === 0 && (propertyVersion ?? NEVER) <= FLOOR })
      }
    }
  }
  assert.ok(rules >= 14, `vacuity floor: ${rules} rules`)
  assert.ok(declarations >= 40, `vacuity floor: ${declarations} declarations`)
  assert.deepEqual(unknown, [], 'a CSS feature not on the list: add it with its WebView version')
  assert.deepEqual(newer, [], 'newer than the floor, with no fallback before it and no stated cost in DEGRADES')
  assert.deepEqual([...used].sort(), Object.keys(DEGRADES).filter((key) => !key.startsWith('viewport')).sort(),
    'every stated cost is still one the page pays')
})

test('the notice for a WebView below the floor uses nothing a WebView Android updates lacks', () => {
  const { source, diagnostics } = parse(NOTICE)
  assert.equal(diagnostics.length, 0, `${NOTICE} parses cleanly`)
  const over = []
  for (const { form, version, at } of syntaxOf(source)) {
    if (version === undefined || version > EVERY || MODULE_ONLY.has(form)) over.push(`${form} (${version}) at ${at}`)
  }
  for (const read of namesOf(source)) {
    const version = nameVersion(read)
    if (typeof version !== 'number' || version > EVERY) over.push(`${read.table} ${read.name} (${version}) at ${read.at}`)
    if (/^(set|clear)(Timeout|Interval)$|^requestAnimationFrame$/.test(read.name)) over.push(`a timer, ${read.name}, at ${read.at}`)
  }
  assert.deepEqual(over, [], 'the notice is plain ES5 and DOM calls, with no timer: it runs where nothing of the shell does')
  const notice = tagsOf(page('index.html')).find(({ attributes }) => attributes.some(({ name, value }) => name === 'id' && value === 'old-webview'))
  assert.ok(notice, 'the page holds the notice')
  assert.deepEqual(notice.attributes.map(({ name }) => name).sort(), ['hidden', 'id', 'role'],
    'hidden until the page is marked old, and read out when it shows')
  assert.equal(versionIn(HTML_TAGS, notice.tag), EVERY, 'an element every WebView has')
  assert.match(page('index.html').replace(/\s+/g, ' '), new RegExp(`Android System WebView ${FLOOR} or newer`),
    'the notice names the floor the app declares')
  const rules = STYLES.flatMap((name) => rulesOf(styles(name), name)).filter(([selector]) => selector.includes(NOTICE_SELECTOR))
  assert.deepEqual(rules.map(([selector]) => selector.replace(/\s+/g, ' ')),
    [`${NOTICE_SELECTOR} #old-webview`, `${NOTICE_SELECTOR} .lede, ${NOTICE_SELECTOR} #connect, ${NOTICE_SELECTOR} .hint`],
    'a page marked old shows the notice in place of the connect text, the form and the hint')
  assert.deepEqual(rules.map(([, body]) => body.trim()), ['display: block;', 'display: none;'])
  const hides = /\b(display\s*:\s*none|visibility\s*:|content-visibility\s*:|opacity\s*:\s*0*\.?0*\s*(;|$))/
  const subjects = (selector) => selector.split(',').map((part) => part.trim().split(/\s*[>+~]\s*|\s+/).pop())
  const couldBeNotice = (subject) => {
    if (/#(?!old-webview(?![\w-]))[\w-]/.test(subject) || /\.[\w-]/.test(subject)) return false
    const tag = /^[a-z][\w-]*/i.exec(subject)?.[0].toLowerCase()
    return tag === undefined || tag === 'p'
  }
  for (const [subject, could] of [['#old-webview', true], ['p', true], ['*', true], ['[hidden]', true],
    ['#shell', false], ['form', false], ['.hint', false], ['p.lede', false]]) {
    assert.equal(couldBeNotice(subject), could, `the subject reader on ${subject}`)
  }
  let displays = 0
  for (const [selector, body] of STYLES.flatMap((name) => rulesOf(styles(name), name))) {
    if (selector.includes(NOTICE_SELECTOR)) continue
    assert.doesNotMatch(body, hides, `${selector} hides nothing, so no rule but the notice's hides the notice or what holds it`)
    if (!/\bdisplay\s*:/.test(body)) continue
    displays += 1
    for (const subject of subjects(selector)) {
      assert.ok(!couldBeNotice(subject),
        `${selector} sets display on ${subject}, which could be the notice, so its hidden would not hold until the page is marked old`)
    }
  }
  assert.ok(displays >= 2, `vacuity floor: ${displays} rules that set display read`)
})

test('the notice shows when the page has loaded, and only when the shell never ran', () => {
  const run = (mark) => {
    const listeners = {}
    const attributes = new Map(mark === undefined ? [] : [['data-shell', mark]])
    const notice = new Set(['hidden'])
    const root = {
      getAttribute: (name) => (attributes.has(name) ? attributes.get(name) : null),
      setAttribute: (name, value) => attributes.set(name, String(value)),
    }
    const context = vm.createContext({
      window: { addEventListener: (type, listener) => { (listeners[type] ??= []).push(listener) } },
      document: {
        documentElement: root,
        getElementById: (id) => (id === 'old-webview' ? { removeAttribute: (name) => notice.delete(name) } : null),
      },
    })
    vm.runInContext(readFileSync(join(WWW, NOTICE), 'utf8'), context)
    const before = [attributes.get('data-shell'), notice.has('hidden')]
    for (const listener of listeners.load ?? []) listener()
    return { types: Object.keys(listeners), before, after: [attributes.get('data-shell'), notice.has('hidden')] }
  }
  assert.deepEqual(run(undefined), { types: ['load'], before: [undefined, true], after: ['old', false] },
    'a page the shell never marked is marked old at load, and its notice shown without the stylesheet, not before')
  assert.deepEqual(run('parsed'), { types: ['load'], before: ['parsed', true], after: ['parsed', true] },
    'a page the shell marked keeps its form, and its notice hidden')
  const started = readFileSync(join(WWW, 'shell/started.mjs'), 'utf8')
  const attributes = new Map()
  vm.runInContext(started, vm.createContext({
    document: { documentElement: { setAttribute: (name, value) => attributes.set(name, value) } },
  }))
  assert.deepEqual([...attributes], [['data-shell', 'parsed']], 'started.mjs marks the page')
  vm.runInContext(started, vm.createContext({}))
  const first = parse(ENTRY).source.statements.find((statement) => ts.isImportDeclaration(statement))
  assert.equal(first?.moduleSpecifier.text, './started.mjs',
    'boot.mjs imports started.mjs first, so it runs first, once the whole graph has parsed')
  assert.deepEqual(importsOf('shell/started.mjs'), [], 'and it imports nothing')
})

test('the shell\'s suites pass on a node with every API newer than the WebView floor deleted', () => {
  const env = { ...process.env }
  delete env.NODE_TEST_CONTEXT
  delete env.NODE_OPTIONS
  const run = spawnSync(process.execPath, [
    '--import', pathToFileURL(join(MOBILE, 'test', 'webview-floor', 'removeNewer.mjs')).href,
    '--test', '--test-reporter=tap', 'test/webview-floor/gone.mjs', ...SUITES,
  ], { cwd: MOBILE, env, encoding: 'utf8', timeout: 180_000 })
  const out = `${run.stdout}\n${run.stderr}`
  const count = (label) => Number(out.match(new RegExp(`^# ${label} (\\d+)$`, 'm'))?.[1] ?? NaN)
  const declared = SUITES.reduce((sum, suite) =>
    sum + (readFileSync(join(MOBILE, suite), 'utf8').match(/^test\(/gm) ?? []).length, 0)
  assert.equal(run.status, 0, `the run passed:\n${out.slice(-4000)}`)
  assert.equal(count('fail'), 0, 'no test failed')
  assert.equal(count('cancelled'), 0, 'none was cancelled')
  assert.equal(count('skipped'), 0, 'none was skipped')
  assert.equal(count('todo'), 0, 'none was left to do')
  assert.ok(declared >= 70, `vacuity floor: the suites declare ${declared} tests`)
  assert.equal(count('pass'), declared + 1, 'every test the suites declare ran and passed, and gone.mjs too')
  assert.match(out, /^ok \d+ - this run has every API newer than the WebView floor that node had deleted$/m,
    'gone.mjs showed the APIs were gone')
})

test('the regular expression reader names each pattern form newer than every WebView, and refuses what it cannot read', () => {
  const version = (pattern, flags) => Math.max(...patternForms(pattern, flags).map(([, v]) => v ?? NaN))
  for (const [pattern, flags, expected] of [
    ['^[0-9.]+$', '', EVERY], ['[.+?^${}()|[\\]\\\\]', 'g', EVERY], ['\\/+$', '', EVERY],
    ['(?:a|b)(?=c)(?!d)\\1\\x41\\u0041\\cJ', 'gim', EVERY], ['a', 'y', 49], ['a', 's', 62],
    ['(?<=a)b', '', 62], ['(?<y>a)\\k<y>', '', 64], ['\\p{L}', 'u', 64], ['(?<y>a)|(?<y>b)', '', 125],
    ['(?i:a)', '', 125], ['a', 'd', 90], ['a', 'v', 112],
  ]) {
    assert.equal(version(pattern, flags), expected, `/${pattern}/${flags}`)
  }
  for (const pattern of ['\\q', '[a', 'a\\']) assert.ok(Number.isNaN(version(pattern, '')), `/${pattern}/ cannot be read, so it fails`)
})
