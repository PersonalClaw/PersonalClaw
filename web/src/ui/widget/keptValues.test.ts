// @tier quick — security
/** What a pinned widget keeps, in its own frame: the shipped script, executed.
 *
 *  A box ticked in a widget on Home was gone after a restart. These tests run the script in a
 *  document of its own, make a change as a person does, and open the widget again with what was
 *  kept. The parent's half (which frame may say so, and what is done with it) is in
 *  widgetWire.test.tsx.
 *
 *  closest: widgetHostScript.test.ts, which runs the frame's other script the same way; not
 *  extended because it installs that one once, on the test page's own document, and each case here
 *  needs a fresh document. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { fitsInTile, KEPT_MOST, KEPT_SCRIPT_SOURCE, keptScript, type KeepReport, type KeptChanges } from './keptValues'
import { buildSrcdoc } from './widgetSrcdoc'

type Frame = EventTarget & { localStorage: Storage }

/** A widget's frame with *html* in it, opened with what it kept before (*given*). *script* is the
 *  widget's own, run before the document has loaded, as an inline script is. */
function open(html: string, given: Record<string, string> = {}, script?: (doc: Document, win: Frame) => void) {
  const doc = document.implementation.createHTMLDocument('')
  doc.body.innerHTML = html
  const win = new EventTarget() as Frame
  const told: KeptChanges[] = []
  const reports: KeepReport[] = []
  const parent = {
    postMessage: (m: { type: string; changes: KeptChanges } & KeepReport) => {
      if (m.type === 'widget-keep') told.push({ ...m.changes })
      else reports.push({ stores: m.stores, nameless: m.nameless, unkept: m.unkept })
    },
  }
  new Function('window', 'document', 'parent', `return ${KEPT_SCRIPT_SOURCE}`)(win, doc, parent)(given, KEPT_MOST)
  script?.(doc, win)
  win.dispatchEvent(new Event('load'))
  vi.runAllTimers()
  return {
    doc, storage: win.localStorage, told, reports,
    field: (css: string) => doc.querySelector(css) as HTMLInputElement,
  }
}

/** What a person's typing leaves: the new text, and the event for it. */
function type(el: HTMLElement, text: string) {
  if ('value' in el) (el as HTMLInputElement).value = text
  else el.innerHTML = text
  el.dispatchEvent(new Event('input', { bubbles: true }))
  vi.runAllTimers()
}

function press(el: HTMLElement) {
  el.click()
  vi.runAllTimers()
}

const NOTHING_AMISS: KeepReport = { stores: false, nameless: false, unkept: false }

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.useRealTimers() })

describe("the frame's own localStorage", () => {
  it('holds what was kept before the widget asks, and tells the page each change', () => {
    const { storage, told } = open('<p>x</p>', { 'store:city': 'Oslo', 'field:n': '5' })
    expect(storage.getItem('city')).toBe('Oslo')
    expect(storage.getItem('nothing')).toBeNull()
    storage.setItem('city', 'Oslo') // no change
    storage.setItem('unit', 'c')
    storage.count = 3
    delete storage.unit
    storage.removeItem('nothing')
    expect(told).toEqual([{ 'store:unit': 'c' }, { 'store:count': '3' }, { 'store:unit': null }])
    expect([storage.length, storage.key(1), storage.key(2), Object.keys(storage)]).toEqual([2, 'count', null, ['city', 'count']])
    expect(['count' in storage, 'unit' in storage, storage.count, storage.unit]).toEqual([true, false, '3', undefined])
    storage.clear()
    expect(told.slice(3), 'its fields are not in it').toEqual([{ 'store:city': null }, { 'store:count': null }])
  })

  it('is kept beside its fields: using one switches the other off for nobody', () => {
    const html = '<input type="checkbox" id="milk"><script>localStorage.getItem("theme")</script>'
    const { field, storage, told } = open(html)
    storage.setItem('milk', 'mine')
    press(field('#milk'))
    expect(told).toEqual([{ 'store:milk': 'mine' }, { 'field:milk': 'on' }])
    const again = open(html, { 'store:milk': 'mine', 'field:milk': 'on' })
    expect([again.storage.getItem('milk'), again.field('#milk').checked]).toEqual(['mine', true])
  })
})

describe("a widget's fields", () => {
  const state = (el: HTMLInputElement) =>
    ('value' in el ? (el.type === 'checkbox' || el.type === 'radio' ? el.checked : el.value) : (el as HTMLElement).innerHTML)
  const SIZES = '<input type="radio" name="size" value="s" checked><input type="radio" name="size" value="l">'

  it.each<[string, string, string, (el: HTMLInputElement) => void, KeptChanges]>([
    ['a box with an id', '<input type="checkbox" id="milk">', 'input', press, { 'field:milk': 'on' }],
    ['a box that comes ticked', '<input type="checkbox" id="milk" checked>', 'input', press, { 'field:milk': 'off' }],
    ['one of several boxes with one name', '<input type="checkbox" name="todo" value="milk"><input type="checkbox" name="todo" value="eggs">', '[value=eggs]', press, { 'field:todo=eggs': 'on' }],
    ['a box with only a label', '<label><input type="checkbox"> Buy\n  milk</label>', 'input', press, { 'field:Buy milk': 'on' }],
    ['the second of two with the same label', '<label><input type="checkbox">Milk</label><label class="b"><input type="checkbox">Milk</label>', '.b input', press, { 'field:Milk 2': 'on' }],
    ['a box with bare text after it', '<input type="checkbox"> Milk<br><input type="checkbox" class="b"> Eggs', '.b', press, { 'field:Eggs': 'on' }],
    ['a box with its text in the same row', '<ul><li><span>Milk</span> <input type="checkbox"></li></ul>', 'input', press, { 'field:Milk': 'on' }],
    ['a note box under a heading', '<h2>Notes</h2>\n<textarea></textarea>\n', 'textarea', (el) => type(el, 'x'), { 'field:Notes': 'x' }],
    ['a group of choices, as one', SIZES, '[value=l]', press, { 'field:size': 'l' }],
    ['a text field', '<input id="city" value="Oslo">', 'input', (el) => type(el, 'Bergen'), { 'field:city': 'Bergen' }],
    ['a note box', '<textarea placeholder="Notes"></textarea>', 'textarea', (el) => type(el, 'a <b> & "c"'), { 'field:Notes': 'a <b> & "c"' }],
    ['a list to pick from', '<select id="unit"><option>C</option><option>F</option></select>', 'select', (el) => type(el, 'F'), { 'field:unit': 'F' }],
    ['an editable region', '<div contenteditable="true" id="notes">x</div>', 'div', (el) => type(el, 'y<br>z'), { 'field:notes': 'y<br>z' }],
  ])('%s is as it was left when the widget opens again', (_what, html, css, change, kept) => {
    const first = open(html)
    change(first.field(css))
    expect(first.told).toEqual([kept])
    expect(first.reports).toEqual([NOTHING_AMISS])
    const again = open(html, kept as Record<string, string>)
    expect(state(again.field(css))).toEqual(state(first.field(css)))
    expect(again.told, 'opening it is no change').toEqual([])
  })

  it('that takes several choices keeps them all', () => {
    const html = '<select id="days" multiple><option>Mon</option><option>Tue</option><option>Wed</option></select>'
    const days = (doc: Document) => [...(doc.querySelector('select') as HTMLSelectElement).options]
    const first = open(html)
    for (const i of [0, 2]) days(first.doc)[i].selected = true
    first.field('select').dispatchEvent(new Event('change', { bubbles: true }))
    vi.runAllTimers()
    expect(first.told).toEqual([{ 'field:days': '["Mon","Wed"]' }])
    const again = open(html, { 'field:days': '["Mon","Wed"]' })
    expect(days(again.doc).map((o) => o.selected)).toEqual([true, false, true])
    // One of them gone from the widget: what is left of the choice is not forced, nor saved over.
    const fewer = open(html.replace('<option>Mon</option>', ''), { 'field:days': '["Mon","Wed"]' })
    expect(days(fewer.doc).map((o) => o.selected)).toEqual([false, false])
    expect(fewer.told).toEqual([])
  })

  it('with nothing that names it is not kept, and the page is told', () => {
    const { field, told, reports } = open('<div><input></div>')
    type(field('input'), 'lost')
    expect(told).toEqual([])
    expect(reports).toEqual([{ ...NOTHING_AMISS, nameless: true }])
  })

  it('tells the widget only of the choice that was made, and of none where none was', () => {
    const heard: string[] = []
    const listen = (d: Document) => d.addEventListener('change', (e) => heard.push((e.target as HTMLInputElement).value))
    open(SIZES, { 'field:size': 'l' }, listen)
    expect(heard).toEqual(['l'])
    const { field } = open(SIZES, { 'field:size': '' })
    expect([field('[value=s]').checked, field('[value=l]').checked]).toEqual([false, false])
  })

  it('keeps what a button of the widget did to a field', () => {
    const { field, told } = open('<input id="n" value="5"><button>Clear</button>', {}, (doc) => {
      doc.querySelector('button')?.addEventListener('click', () => { (doc.querySelector('#n') as HTMLInputElement).value = '' })
    })
    press(field('button'))
    expect(told).toEqual([{ 'field:n': '' }])
  })

  it("lets the widget's own script draw from a field that was filled", () => {
    const { doc } = open('<input type="checkbox" id="a"><input type="checkbox" id="b"><p>0 done</p>', { 'field:a': 'on' }, (d) => {
      d.addEventListener('change', () => { (d.querySelector('p') as HTMLElement).textContent = `${d.querySelectorAll('input:checked').length} done` })
    })
    expect(doc.querySelector('p')?.textContent).toBe('1 done')
  })

  it("is filled after the widget's own load handler has built its list", () => {
    const { field } = open('<select id="city"></select>', { 'field:city': 'Bergen' }, (d, win) => {
      win.addEventListener('load', () => { (d.querySelector('#city') as HTMLElement).innerHTML = '<option>Oslo</option><option>Bergen</option>' })
    })
    expect(field('#city').value).toBe('Bergen')
  })

  it.each([
    ['a list', '<select id="s"><option>a</option><option selected>b</option></select>',
      (d: Document, to: string) => { (d.querySelector('#s') as HTMLSelectElement).value = to },
      (d: Document) => type(d.querySelector('#s') as HTMLElement, 'b')],
    ['a group of choices', '<input type="radio" name="s" value="a"><input type="radio" name="s" value="b" checked>',
      (d: Document, to: string) => { (d.querySelector(`[value=${to}]`) as HTMLInputElement).checked = true },
      (d: Document) => press(d.querySelector('[value=b]') as HTMLElement)],
  ])('%s without the kept choice stays as it is, and is not saved over until the person picks', (_what, html, move, pickB) => {
    // The box is the widget's own: ticking it moves the other field too.
    const { doc, field, told } = open(`${html}<input type="checkbox" id="other">`, { 'field:s': 'gone' }, (d) => {
      d.querySelector('#other')?.addEventListener('click', () => move(d, 'a'))
    })
    const picked = () => (doc.querySelector('select') ?? doc.querySelector('[name=s]:checked') as HTMLInputElement).value
    expect(picked()).toBe('b')
    press(field('#other'))
    expect(picked(), 'premise: the widget moved it').toBe('a')
    expect(told).toEqual([{ 'field:other': 'on' }])
    pickB(doc)
    expect(told.slice(1)).toEqual([{ 'field:s': 'b' }])
  })

  it('leaves alone a field a script builds after the load', () => {
    // Its id may be another item's by then, and its tick would come back on that one.
    const { doc, field, told } = open('<ul></ul>')
    const list = doc.querySelector('ul') as HTMLElement
    list.innerHTML = '<li><input type="checkbox" id="item-1"></li>'
    press(field('#item-1'))
    expect(told).toEqual([])
  })

  it('is followed when the widget draws it again', () => {
    const { doc, field, told } = open('<ul><li><input type="checkbox" id="milk"></li></ul>')
    const list = doc.querySelector('ul') as HTMLElement
    list.innerHTML = '<li><input type="checkbox" id="milk"></li>'
    press(field('#milk'))
    expect(told).toEqual([{ 'field:milk': 'on' }])
  })

  it('is not taken for the other one with the same text when it goes', () => {
    const milk = '<label><input type="checkbox">Milk</label>'
    const { doc, field, told } = open(`<ul>${milk}${milk}</ul>`, { 'field:Milk 2': 'on' })
    doc.querySelector('ul')?.lastElementChild?.remove()
    press(field('input'))
    expect(told).toEqual([{ 'field:Milk': 'on' }, { 'field:Milk 2': null }])
  })

  it.each([
    ['is gone', '', NOTHING_AMISS],
    ['could be either of two', '<label><input type="checkbox">Milk</label><label><input type="checkbox">Milk</label>', { ...NOTHING_AMISS, nameless: true }],
  ])('drops its kept name when it %s after the widget drew again', (_what, html, last) => {
    const { doc, field, told, reports } = open('<ul><label><input type="checkbox">Milk</label></ul><button>Draw</button>', { 'field:Milk': 'on' })
    const list = doc.querySelector('ul') as HTMLElement
    list.innerHTML = html
    press(field('button'))
    expect(told).toEqual([{ 'field:Milk': null }])
    expect(reports[reports.length - 1]).toEqual(last)
  })
})

describe('names of fields the widget no longer has', () => {
  const old = (n: number) => Object.fromEntries(Array.from({ length: n }, (_, i) => [`field:old-${i}`, 'x']))

  it('stay while there is room', () => {
    const { field, told } = open('<input id="n">', old(KEPT_MOST.names - 1))
    type(field('#n'), 'y')
    expect(told).toEqual([{ 'field:n': 'y' }])
  })

  it.each<[string, Record<string, string>]>([
    ['the names', { ...old(KEPT_MOST.names - 2), 'field:b': 'mine', 'store:s': 'its own' }],
    ['the text', { 'field:old-0': 'é'.repeat(KEPT_MOST.bytes / 2 - 40), 'field:b': 'mine', 'store:s': 'its own' }],
  ])('make room when %s would pass the limit, and nothing else goes', (_what, given) => {
    expect(fitsInTile(given), 'premise: it was full, not over').toBe(true)
    const { field, told } = open('<input id="n"><input id="b">', given)
    type(field('#n'), 'y'.repeat(60))
    expect(told).toHaveLength(1)
    const gone = Object.keys(given).filter((n) => n.startsWith('field:old-'))
    expect(told[0]).toEqual({ 'field:n': 'y'.repeat(60), ...Object.fromEntries(gone.map((n) => [n, null])) })
  })
})

describe('a field that is never kept', () => {
  const NEVER = { ...NOTHING_AMISS, unkept: true }

  it.each([
    ['a password', '<input type="password" id="p">'],
    ['a password with no name', '<input type="password">'],
    ['a password known by its label', '<label>Password <input type="password"></label>'],
    ['a new password shown as text', '<input id="p" autocomplete="new-password">'],
    ['a one-time code', '<input id="code" autocomplete="one-time-code">'],
    ['a one-time code with no name', '<input placeholder="Code" autocomplete="ONE-TIME-CODE">'],
    ['a card number', '<input id="card" autocomplete="section-pay billing cc-number">'],
    ['a card code', '<input name="cvc" autocomplete="cc-csc">'],
  ])('%s', (_what, html) => {
    const { field, told, reports } = open(html)
    type(field('input'), '4242')
    press(field('input'))
    expect(told).toEqual([])
    expect(reports).toEqual([NEVER])
  })

  it('stays so when a "show" button makes it text', () => {
    const { field, told } = open('<input type="password" id="a">')
    field('#a').type = 'text'
    type(field('#a'), 'shown')
    expect(told).toEqual([])
  })

  it('takes what was kept under its name with it, at the start and later', () => {
    const { field, told } = open('<input type="password" id="p"><input id="b">', { 'field:p': 'old', 'field:b': 'text' })
    expect(field('#p').value).toBe('')
    expect(told).toEqual([{ 'field:p': null }])
    field('#b').type = 'password'
    type(field('#b'), 'typed')
    expect(told.slice(1)).toEqual([{ 'field:b': null }])
  })

  it.each<[string, (el: HTMLInputElement) => void]>([
    ['a password', (el) => { el.type = 'password'; el.type = 'text' }],
    ['a card', (el) => { el.setAttribute('autocomplete', 'cc-number'); el.removeAttribute('autocomplete') }],
  ])('is out for good once it was %s, also with nothing pressed until it was text again', async (_what, thereAndBack) => {
    const { field, told } = open('<input id="b">', { 'field:b': 'text' })
    thereAndBack(field('#b'))
    await Promise.resolve()
    expect(told).toEqual([{ 'field:b': null }])
    type(field('#b'), 'typed as text')
    expect(told).toHaveLength(1)
  })

  it('is out from the start when the widget makes it one as it loads', () => {
    const { field, told } = open('<input id="a">', { 'field:a': 'text' }, (d, win) => {
      win.addEventListener('load', () => { (d.querySelector('#a') as HTMLInputElement).type = 'password' })
    })
    expect(field('#a').value).toBe('')
    expect(told).toEqual([{ 'field:a': null }])
  })

  it('is kept like any text when it is for a card and nothing marks it so', () => {
    // The limit: a name or a label can say anything, so only the mark counts.
    const { field, told } = open('<label>Card number <input></label>')
    type(field('input'), '4242')
    expect(told).toEqual([{ 'field:Card number': '4242' }])
  })

  it('was one before the widget had loaded', async () => {
    const { field, told } = open('<input type="password" id="a">', {}, (d) => { (d.querySelector('#a') as HTMLInputElement).type = 'text' })
    await Promise.resolve()
    type(field('#a'), 'shown')
    expect(told).toEqual([])
  })

  it('the same field without its mark is kept', () => {
    // The control: the cases above are refused for what they are, not because nothing is kept.
    const { field, told } = open('<input id="card" autocomplete="off">')
    type(field('input'), '4242')
    expect(told).toEqual([{ 'field:card': '4242' }])
  })
})

describe("the script in the widget's document", () => {
  const build = (kept?: Record<string, string>) =>
    buildSrcdoc({ html: '<p>x</p>', css: '', themeVars: {}, mode: 'dark', kept })

  it('is there only for a host that stores the changes, ahead of the widget', () => {
    expect(build()).not.toContain('widget-keep')
    const doc = build({})
    expect(doc.indexOf('widget-keep')).toBeGreaterThan(0)
    expect(doc.indexOf('widget-keep')).toBeLessThan(doc.indexOf('<p>x</p>'))
  })

  it('takes a kept text as text: it cannot end the script or add one', () => {
    const nasty = '</script><script>window.escaped=1</script>\\"\u2028'
    const script = keptScript({ note: nasty })
    const parsed = new DOMParser().parseFromString(`<head>${script}</head>`, 'text/html')
    expect(parsed.querySelectorAll('script')).toHaveLength(1)
    const given = /\(JSON\.parse\(("[\s\S]*")\), \{"names"/.exec(script)?.[1] ?? ''
    expect(JSON.parse(JSON.parse(given) as string)).toEqual({ note: nasty })
  })
})
