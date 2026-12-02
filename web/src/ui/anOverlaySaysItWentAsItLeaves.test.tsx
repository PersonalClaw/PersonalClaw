// @module-tag tree-scan
import { describe, expect, it } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { AnimatePresence } from 'framer-motion'
import { join, relative, sep } from 'node:path'
import ts from 'typescript'
import { DialogHost } from './dialog/DialogHost'
import { confirm } from './dialog/dialogStore'
import { Modal } from './Modal'
import { Popover } from './Popover'
import { FRAMES_MAY_HAVE_MOVED } from './framesMayHaveMoved'
import { filesUnder, readSource } from '../test/sourceTree'
import { nodesOf, syntaxOf } from '../test/sourceSyntax'

// ── An overlay says the frames may have moved as it leaves, not a moment after ───────────────────
//
// The widget bridge reads a pointer's arrival over a frame right after an overlay went as the
// frame coming to rest under a resting pointer, not as the owner's move onto it, but only once it
// has heard the overlay go (`framesMayHaveMoved`). The overlays said so from an effect's cleanup or
// framer-motion's `onExitComplete`, both of which run after the commit that takes the overlay off
// the page, so an arrival in between was the owner's: a widget's message filled the composer where
// it should have been offered as a chip. "Offers as a chip the message of a frame a dialog just
// closed over" (aWidgetsMessageWaitsInTheComposer) failed so on a loaded runner. Measured: the
// moment the dialog left the page, the bridge had heard nothing. Each overlay now says it in that
// commit (`useFramesMayHaveMovedWhenGone`), and the census holds every overlay to that one way and
// pins which they are.

/** How many times the overlays said the frames may have moved by the moment `gone` first held,
 *  read by a MutationObserver on the page, which runs right after the commit that removed it. */
async function saidByTheMomentItLeft(gone: () => boolean, close: () => void): Promise<number> {
  let said = 0
  const count = () => { said += 1 }
  window.addEventListener(FRAMES_MAY_HAVE_MOVED, count)
  let atLeaving = -1
  const watch = new MutationObserver(() => { if (atLeaving < 0 && gone()) atLeaving = said })
  watch.observe(document.body, { childList: true, subtree: true })
  try {
    said = 0
    close()
    await waitFor(() => expect(gone()).toBe(true))
  } finally {
    watch.disconnect()
    window.removeEventListener(FRAMES_MAY_HAVE_MOVED, count)
  }
  return atLeaving
}

describe('an overlay over the frames says it went in the commit that takes it off the page', () => {
  it('a dialog', async () => {
    render(<DialogHost />)
    act(() => { void confirm({ title: 'Something else', body: 'b', confirmLabel: 'OK', cancelLabel: 'Cancel' }) })
    await screen.findByRole('dialog', { name: 'Something else' })
    const said = await saidByTheMomentItLeft(
      () => !screen.queryByRole('dialog', { name: 'Something else' }),
      () => fireEvent.click(screen.getByRole('button', { name: 'Cancel' })),
    )
    expect(said).toBeGreaterThan(0)
  })

  it('a modal', async () => {
    function Host() {
      const [open, setOpen] = useState(true)
      // As a host that lets it animate out mounts it: it leaves once its exit has played.
      return <AnimatePresence>{open && <Modal title="A sheet" onClose={() => setOpen(false)}><p>Inside</p></Modal>}</AnimatePresence>
    }
    render(<Host />)
    await screen.findByRole('dialog', { name: 'A sheet' })
    const said = await saidByTheMomentItLeft(
      () => !screen.queryByRole('dialog', { name: 'A sheet' }),
      () => fireEvent.click(screen.getByRole('button', { name: 'Close' })),
    )
    expect(said).toBeGreaterThan(0)
  })

  it('a flyout', async () => {
    render(
      <Popover trigger={(open, toggle) => <button aria-expanded={open} onClick={toggle}>Open it</button>}>
        {() => <p>The flyout</p>}
      </Popover>,
    )
    fireEvent.click(screen.getByRole('button', { name: 'Open it' }))
    await screen.findByText('The flyout')
    const said = await saidByTheMomentItLeft(
      () => !screen.queryByText('The flyout'),
      () => fireEvent.click(screen.getByRole('button', { name: 'Open it' })),
    )
    expect(said).toBeGreaterThan(0)
  })
})

describe('every overlay says it the one way', () => {
  const SRC = join(import.meta.dirname, '..')
  const SOURCES = filesUnder(SRC, (name) => /\.tsx?$/.test(name) && !/\.(test|doc)\.tsx?$/.test(name))
    .map((path) => ({ rel: relative(SRC, path).split(sep).join('/'), text: readSource(path) }))
  /** The module that says it, and the bridge that hears it. */
  const MODULE = 'ui/framesMayHaveMoved.ts'
  const BRIDGE = 'ui/widget/useWidgetActionBridge.ts'
  /** Every overlay drawn over the page's widget frames. A new one joins this list on purpose. */
  const OVERLAYS = [
    'app/CommandPalette.tsx', 'ui/Modal.tsx', 'ui/PhoneSheet.tsx', 'ui/Popover.tsx', 'ui/SnipOverlay.tsx',
    'ui/SpotlightTour.tsx', 'ui/dialog/DialogShell.tsx',
  ]
  /** The names a file reaches the signal by other than the hook: the bare function, its event's
   *  name and the event's own words, read from the syntax tree, so a comment is no reach and an
   *  alias (`framesMayHaveMoved as moved`) or a name anywhere in an import's braces is one. */
  function reaches(rel: string, text: string): string[] {
    const out: string[] = []
    for (const node of nodesOf(syntaxOf(rel, text))) {
      if (ts.isIdentifier(node) && (node.text === 'framesMayHaveMoved' || node.text === 'FRAMES_MAY_HAVE_MOVED')) out.push(node.text)
      if (ts.isStringLiteralLike(node) && node.text === FRAMES_MAY_HAVE_MOVED) out.push(`'${node.text}'`)
    }
    return out
  }

  it('only the module reaches the signal itself, and the bridge only hears it', () => {
    expect(SOURCES.length, 'the census read no source').toBeGreaterThan(300)
    const reached = SOURCES.filter(({ rel }) => rel !== MODULE)
      .map(({ rel, text }) => ({ rel, names: reaches(rel, text) }))
      .filter(({ rel, names }) => names.length > 0 && !(rel === BRIDGE && names.every((n) => n === 'FRAMES_MAY_HAVE_MOVED')))
    expect(reached).toEqual([])
  })

  it('each overlay over the frames says it as it leaves, and nothing else does', () => {
    const SAYS = /\buseFramesMayHaveMovedWhenGone\(\)|<FramesMayHaveMovedWhenGone\s*\/>/
    const saying = SOURCES.filter(({ rel, text }) => rel !== MODULE && SAYS.test(text)).map(({ rel }) => rel).sort()
    expect(saying).toEqual([...OVERLAYS].sort())
  })
})
