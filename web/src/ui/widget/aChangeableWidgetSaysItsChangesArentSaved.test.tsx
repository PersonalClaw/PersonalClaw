/** A widget keeps nothing it is given: it runs in a sandboxed frame with no origin of its own, so a
 *  location added to a clock is gone on the next load, on another device or after a reload. Until
 *  widgets keep their own state, one that can be changed says so in one quiet line, inline in a chat
 *  and pinned on Home alike (both draw through these frames). One with nothing to change says
 *  nothing. */
import { describe, it, expect, vi, beforeAll } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { WidgetFrame } from './WidgetFrame'
import { ReactWidgetFrame } from './ReactWidgetFrame'
import { canChange, UNSAVED_LINE } from './widgetChanges'

vi.mock('../../app/appSdk', () => ({ notify: () => {}, launchChat: () => {} }))
vi.mock('../../lib/api', () => ({
  api: { artifactExists: vi.fn(async () => false), createArtifact: vi.fn(async () => ({})), pinTile: vi.fn(async () => ({})) },
}))
// The compile runs in the code editor's language worker, which jsdom cannot host.
vi.mock('./reactJsx', () => ({
  transformJsx: async (jsx: string) => (jsx.includes('App( {') ? { error: 'Line 1: bad' } : { code: jsx }),
}))

beforeAll(() => {
  if (typeof URL.createObjectURL !== 'function') {
    URL.createObjectURL = () => 'blob:widget-changes-test'
    URL.revokeObjectURL = () => {}
  }
})

const CLOCK = '<div id="zones"></div><input id="city" placeholder="Add a city"><button id="add">Add</button>'

describe('canChange', () => {
  it.each([
    ['a text field', '<input id="city">'],
    ['a button', '<button>Add</button>'],
    ['a list to pick from', '<select><option>UTC</option></select>'],
    ['a note box', '<textarea></textarea>'],
    ['an editable region', '<div contenteditable="true">Notes</div>'],
    ['a click handler attribute', '<div onclick="toggle()">Today</div>'],
    ['a listener a script adds', "<script>document.body.addEventListener('click', go)</script>"],
    ['React state', 'function App() { const [n, setN] = useState(0); return <p>{n}</p> }'],
    ['a React handler', 'function App() { return <div onClick={() => go()}>Go</div> }'],
  ])('%s can be changed', (_what, source) => {
    expect(canChange(source)).toBe(true)
  })

  it.each([
    ['a chart', '<div class="bar" style="height:40%"></div><div class="bar" style="height:70%"></div>'],
    ['a table', '<table><tr><td>Tokyo</td><td>09:00</td></tr></table>'],
    ['a script that only draws', "<canvas id='c'></canvas><script>draw(document.getElementById('c'))</script>"],
    ['a word that starts like a handler', '<p>The onion= sauce</p>'],
  ])('%s cannot', (_what, source) => {
    expect(canChange(source)).toBe(false)
  })
})

describe("a widget's frame", () => {
  it('says its changes are not saved when it can be changed', () => {
    render(<WidgetFrame html={CLOCK} title="World clock" />)
    expect(screen.getByText(UNSAVED_LINE)).toBeTruthy()
  })

  it('says nothing when it has nothing to change', () => {
    render(<WidgetFrame html="<table><tr><td>Tokyo</td></tr></table>" title="Times" />)
    expect(screen.queryByText(UNSAVED_LINE)).toBeNull()
  })

  it('says nothing while it is still streaming in', () => {
    render(<WidgetFrame html={CLOCK} title="World clock" streaming />)
    expect(screen.queryByText(UNSAVED_LINE)).toBeNull()
  })
})

describe("a React widget's frame", () => {
  it('says its changes are not saved when it holds state', async () => {
    render(<ReactWidgetFrame jsx="function App() { const [c, setC] = useState([]); return <p>{c.length}</p> }" title="World clock" />)
    expect(await screen.findByText(UNSAVED_LINE)).toBeTruthy()
  })

  it('says nothing for a component that does not compile', async () => {
    render(<ReactWidgetFrame jsx="function App( { useState(" title="Broken" />)
    await waitFor(() => expect(screen.getByText('error')).toBeTruthy())
    expect(screen.queryByText(UNSAVED_LINE)).toBeNull()
  })
})
