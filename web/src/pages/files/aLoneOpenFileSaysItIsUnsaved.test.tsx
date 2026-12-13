// @tier quick
/** With one file open there is no strip of tabs (its name is the panel's heading), so the dot that
 *  says a file has unsaved changes, which the strip's tab drew, goes on the heading instead, drawn
 *  as the tab draws it and kept out of the heading's text, which names the panel's region. The
 *  viewer is stubbed to report an edit at once: what is checked is where the page draws the dot. */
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

vi.mock('./browse/FileViewer', async (orig) => {
  const real = await orig<typeof import('./browse/FileViewer')>()
  const React = await import('react')
  const FileViewer = React.forwardRef<unknown, { onDirtyChange?: (dirty: boolean) => void }>(function FileViewer(props) {
    React.useEffect(() => { props.onDirtyChange?.(true) }, [])
    return React.createElement('div', null, 'an edited file')
  })
  return { ...real, FileViewer }
})

const { FilesSection } = await import('./FilesSection')

const list = () => document.querySelector<HTMLElement>('[data-capability-list]')!

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
})

describe('a lone open file says it has unsaved changes', () => {
  it('🔴 on the panel heading, since there is no tab to carry the dot', async () => {
    render(<FilesSection sub="" navigate={() => {}} navEpoch={0} query={{}} setQuery={() => {}} />)
    fireEvent.click(await within(list()).findByText('NOTES.md'))
    const region = await screen.findByRole('region', { name: 'NOTES.md' })
    expect(screen.queryByRole('tablist', { name: 'Open files' }), 'one file: no strip of tabs').toBeNull()
    await waitFor(() => expect(region.querySelector('h2 [data-unsaved]'), 'the dot is on the heading').not.toBeNull())
    expect(region.querySelector('h2 [data-unsaved]')!.getAttribute('title')).toBe('Unsaved changes')
  })

  it('with two open, the dot is the tab’s, and the heading does not draw a second one', async () => {
    render(<FilesSection sub="" navigate={() => {}} navEpoch={0} query={{}} setQuery={() => {}} />)
    fireEvent.click(await within(list()).findByText('NOTES.md'))
    await screen.findByRole('region', { name: 'NOTES.md' })
    fireEvent.click(await within(list()).findByText('PLAN.md'))
    const region = await screen.findByRole('region', { name: 'PLAN.md' })
    expect(screen.getByRole('tablist', { name: 'Open files' })).toBeInTheDocument()
    expect(region.querySelector('h2 [data-unsaved]'), 'the tab carries the dot').toBeNull()
  })
})
