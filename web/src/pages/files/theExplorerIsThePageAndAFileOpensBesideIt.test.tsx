// @tier quick
/**
 * Files is a list page: the explorer takes the page, and a file you open slides out in the panel
 * beside it, named by the file, with Expand for a full view. Close leaves the explorer, keeping the
 * open files for the next one. A strip of tabs shows once two files are open (one is the panel's
 * heading).
 *
 * Driven through the real page with the api mocked at its module boundary.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'

const ROOT = '/data/workspace'

class FakeEventSource {
  onmessage: ((e: MessageEvent) => void) | null = null
  onerror: ((e: Event) => void) | null = null
  close(): void {}
}
vi.stubGlobal('EventSource', FakeEventSource)

vi.mock('../../lib/api', async (orig) => {
  const real = await orig<typeof import('../../lib/api')>()
  return {
    ...real,
    api: {
      ...real.api,
      fileRoots: async () => ({ roots: [{ label: 'Workspace', path: ROOT, name: 'Workspace', is_dir: true }], entries: [], path: '' }),
      fileList: async (path: string) => ({
        roots: [], path,
        entries: path === ROOT ? ['NOTES.md', 'PLAN.md'].map((name) => ({ name, path: `${ROOT}/${name}`, is_dir: false, size: 1, mtime: 1 })) : [],
      }),
      fileComplete: async () => ({ suggestions: [] }),
      fileGitStatus: async () => ({ repoRoot: '', branch: '', statuses: {} }),
      artifacts: async () => [],
      fileRead: async () => ({ content: '# notes', truncated: false, binary: false }),
    },
  }
})

const { FilesSection } = await import('./FilesSection')
const { registerBuiltinContentTypes } = await import('../../ui/content/registerBuiltins')
registerBuiltinContentTypes()

const page = () => render(<FilesSection sub="" navigate={() => {}} navEpoch={0} query={{}} setQuery={() => {}} />)
const list = () => document.querySelector<HTMLElement>('[data-capability-list]')!
const panel = () => document.querySelector<HTMLElement>('[data-list-panel]')
const open = async (name: string) => fireEvent.click(await within(list()).findByText(name))

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
})

describe('the explorer is the page', () => {
  it('opens on the explorer, with no panel and nothing to show or hide it', async () => {
    page()
    expect(await within(list()).findByRole('textbox', { name: 'Go to path' })).toBeInTheDocument()
    expect(await within(list()).findByText('NOTES.md')).toBeInTheDocument()
    expect(panel()).toBeNull()
    expect(screen.queryByRole('button', { name: /explorer/i })).toBeNull()
  })
})

describe('a file opens beside it', () => {
  it('in the panel named by the file, with Expand, and the explorer still in view', async () => {
    page()
    await open('NOTES.md')
    const region = await screen.findByRole('region', { name: 'NOTES.md' })
    expect(panel()!.contains(region)).toBe(true)
    expect(within(region).getByRole('button', { name: 'Expand' })).toBeInTheDocument()
    expect(list().hidden).toBe(false)
    expect(screen.queryByRole('tablist', { name: 'Open files' }), 'one file: its name is the heading').toBeNull()
  })

  it('Close leaves the explorer, and the next file opens the panel again', async () => {
    page()
    await open('NOTES.md')
    const region = await screen.findByRole('region', { name: 'NOTES.md' })
    fireEvent.click(within(region).getByRole('button', { name: 'Close' }))
    await waitFor(() => expect(panel()).toBeNull())
    expect(within(list()).getByText('NOTES.md')).toBeInTheDocument()
    await open('PLAN.md')
    expect(await screen.findByRole('region', { name: 'PLAN.md' })).toBeInTheDocument()
  })

  it('a second open file brings the strip of tabs, the one shown selected', async () => {
    page()
    await open('NOTES.md')
    await screen.findByRole('region', { name: 'NOTES.md' })
    await open('PLAN.md')
    await screen.findByRole('region', { name: 'PLAN.md' })
    const strip = screen.getByRole('tablist', { name: 'Open files' })
    expect(within(strip).getAllByRole('tab')).toHaveLength(2)
    expect(within(strip).getByRole('tab', { name: /PLAN\.md/ })).toHaveAttribute('aria-selected', 'true')
  })
})
