/** Deleting an item, an intent or a report's write-up says what goes, in the approved words.
 *
 *  A note, a link or a file that was once split, merged, moved or renamed leaves a copy from before that, with the
 *  change it can be undone from, so its delete says so. A page the agent made can't have been.
 *
 *  An intent's findings are kept by value and exist nowhere else, so its delete counts them, and never
 *  overstates the loss: one that found nothing loses only itself. A goal is a sentence, so the title
 *  takes it up to a line's length. A write-up's delete names the report that keeps running. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { answers, resetGateway, row } from '../../test/libraryHarness'

const asked: { title: string; body: unknown }[] = []
vi.mock('../../ui/dialog', async (orig) => ({
  ...(await orig<typeof import('../../ui/dialog')>()),
  confirmDestructive: (title: string, body: unknown) => { asked.push({ title, body }); return Promise.resolve(false) },
  confirm: (o: { title: string; body: unknown }) => { asked.push(o); return Promise.resolve(false) },
}))
vi.mock('../../lib/api', async (orig) => {
  const { gatewayApi } = await import('../../test/libraryHarness')
  return { ...(await orig<typeof import('../../lib/api')>()), api: gatewayApi() }
})
const { deleteIntent } = await import('./setup/SetupPanel')
const { deleteSentence, moreRows } = await import('./libraryActions')
const { LibraryBulkBar } = await import('./LibraryBulkBar')

const INTENT = { id: 'homelab', goal: 'Anything that could improve my homelab', enabled: true, revision: 'r1' }
const WEEKLY = { id: 'rpt-1a2b3c4d', name: 'Weekly homelab', schedule: { kind: 'cron', cron_expr: '0 8 * * 1' } }

beforeEach(() => { resetGateway(); asked.length = 0 })
afterEach(cleanup)

describe('deleting an item says what goes, and what is kept for Undo', () => {
  const KEPT = 'If you split, merged, moved or renamed it before, or changed its kind, a copy from then is kept for Undo, until 25 newer changes of that sort have replaced it.'

  it.each([
    ['knowledge:3f9a', 'note', undefined, `This deletes it. You can't undo this. ${KEPT}`],
    ['knowledge:3f9a', 'pdf', undefined, `This deletes it and the copy of the file your library keeps. You can't undo this. ${KEPT}`],
    ['artifact:plan', 'page', 1, "This deletes it. You can't undo this."],
    ['artifact:plan', 'page', 4, "This deletes all 4 versions. You can't undo this."],
  ])('🔑 %s, a %s', (ref, kind, version, says) => {
    expect(deleteSentence({ ...row(ref, 'NAS'), kind, version } as never)).toBe(says)
  })

  it.each([
    [['knowledge:3f9a', 'artifact:plan'], / If you split, merged, moved or renamed any of them before, or changed their kind, a copy from then is kept for Undo, until 25 newer changes of that sort have replaced it\.$/],
    [['artifact:plan', 'artifact:map'], /You can't undo this\.$/],
  ])('🔑 many at once: %j', async (refs, ends) => {
    const rows = refs.map((ref) => row(ref, 'NAS'))
    render(<LibraryBulkBar checked={new Set(refs)} rows={rows} total={2} collections={[]} onSelectAll={vi.fn()} onClear={vi.fn()} />)
    await userEvent.click(screen.getByRole('button', { name: 'Delete…' }))
    expect(asked[0].body).toMatch(ends)
    expect(asked[0].body).toMatch(/^This deletes them, every version of the pages among them,/)
  })
})

describe('deleting an intent says what goes', () => {
  it.each([
    [14, 'This deletes the intent and the 14 findings it kept. You can\'t undo this.'],
    [1, 'This deletes the intent and the 1 finding it kept. You can\'t undo this.'],
    [0, 'This deletes the intent. It hasn\'t found anything yet. You can\'t undo this.'],
  ])('🔑 with %i findings it says so', async (count, body) => {
    await deleteIntent({ ...INTENT, outcome_count: count } as never)
    expect(asked).toEqual([{ title: 'Delete “Anything that could improve my homelab”?', body }])
  })

  it('🔑 says its report stops, and that the last one stays', async () => {
    await deleteIntent({ ...INTENT, goal: 'Cheap ways to cut the power bill', outcome_count: 22 } as never, WEEKLY as never)
    expect(asked[0]).toEqual({
      title: 'Delete “Cheap ways to cut the power bill”?',
      body: 'This deletes the intent and the 22 findings it kept. Its weekly report stops. The last one stays in your library. You can\'t undo this.',
    })
  })

  it('a sentence-long goal is cut to a line in the title', async () => {
    const goal = 'Anything that could improve my homelab, especially storage reliability and backup verification and power use'
    await deleteIntent({ ...INTENT, goal, outcome_count: 3 } as never)
    expect(asked[0].title.length).toBeLessThan(goal.length)
    expect(asked[0].title).toMatch(/^Delete “Anything that could improve my homelab/)
  })
})

describe("deleting a report's write-up names the report", () => {
  it('🔑 asks in the approved title, and the body names the report that keeps running', async () => {
    answers.libraryBulk = { results: [] }
    const inputs = {
      navigate: vi.fn(), writeUps: new Map([['rpt-1a2b3c4d', '3f9a0c1d2e4b']]), projects: [], chatTitle: () => '',
      pickChat: vi.fn(), pickProject: vi.fn(),
    }
    await moreRows(row('report:rpt-1a2b3c4d', 'Weekly perf digest'), inputs).find((r) => r.label === 'Delete write-up…')!.onSelect()
    expect(asked[0]).toMatchObject({ title: 'Delete this write-up?', body: '“Weekly perf digest” keeps running and writes a new one next time.' })
  })
})
