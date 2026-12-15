// @module-tag tree-scan
import { describe, expect, it } from 'vitest'
import { join } from 'node:path'
import { filesUnder, readSource } from '../../test/sourceTree'

// ── Discover's area headings skipped a rung ───────────────────────────────────────────────────────
//
// The page renders a `PageTitle` (an h1) and then five area sections. Each section's heading was an
// `<h3>`, and the page has no h2 at all, so the outline read:
//
//     h1 "Discover"  →  h3 "Talk to it"  h3 "Let it work"  h3 "Stay organized"  …
//
// A five-times-repeated `h1 → h3` skip: WCAG 1.3.1, reported by `ux-audit` at BOTH themes and at
// 390px, so it is not a viewport or theme artifact.
//
// 🔑 THE RUNG IS ALREADY SETTLED ELSEWHERE, which is what makes this drift rather than a taste call.
// Driven outlines on a populated home:
//
//     #/dashboard         h1 + nine  h2   ("Needs you", "Active work", "Tasks", …)
//     #/knowledge         h1 + h2
//     #/inbox             h1 + h2
//     #/settings/sources  h1 + four  h2   ("Polling", "Limits", "Artifacts", …)
//     #/discover          h1 + five  h3   ← the outlier
//
// And the 14 other `<h3>`s in the tree are NOT the same job: they sit inside panels and drawers
// (`WorkspacePanel`, `NodeInspectorDrawer`, `OutboxPanel`, `IntrospectPanel`, `ProvidersPanel`,
// `DesignPanel`'s token groups, `CodeCockpitPage`) beneath an h2, where h3 is the correct rung — plus
// `ui/Markdown`, which maps an authored `###` to the tag that content asked for. This was the only
// page-level section heading using it, and the only one the audit flags.
//
// 🪤 My first census of those h3 files was truncated by a `head -12` and so missed `ui/Markdown`. The
// rail's own list is what caught it — the same shape as last cycle, where the sweep found two sites my
// grep had missed. A census that scrolls off the end of a pager is not a census.
//
// 🔑 NOTHING MOVES VISUALLY. The type comes from `data-type="label-l"`, never from the tag name, so the
// captures are pixel-identical at both themes and at 390px. That is the expected result, not a missing
// screenshot.
//
// 🪤 THE OTHER THREE "heading order" FINDINGS FROM THE SAME SWEEP ARE NOT THIS BUG, measured rather
// than assumed:
//   #/settings/sources   a clean h1 + 4×h2 outline — the finding was a PHANTOM of a 41-surface batch
//                        run and does not reproduce individually (third batch heading-order phantom).
//   #/artifacts/…        NO headings at all: on this seed the artifact fails to load and the page is
//                        an error state, so there is no outline to order.
//   #/app/native-knowledge  NO headings at all: the app-host shell embeds a third-party app that owns
//                        its own headings. Defensible; not this family.

const SRC = join(process.cwd(), 'src')
const read = (rel: string) => readSource(join(SRC, rel))
const strip = (s: string) => s.replace(/\{\/\*[\s\S]*?\*\/\}/g, '').replace(/^\s*\/\/.*$/gm, '')

describe("Discover's area headings sit one rung under the page title", () => {
  const PAGE = strip(read('pages/discover/DiscoverPage.tsx'))

  it('the area heading is an h2', () => {
    expect(PAGE).toMatch(/<h2 data-type="label-l" className="text-on-surface-var">\{group\.area\}<\/h2>/)
  })

  it('no h3 remains on the page', () => {
    expect(PAGE, 'a page-level section may not skip to h3').not.toMatch(/<h3[\s>]/)
  })

  it('the page still renders exactly one h1, through PageTitle', () => {
    // The floor for "h2 is one rung down". If the page ever loses its PageTitle, h2 becomes the skip
    // and this reasoning needs redoing rather than silently passing.
    expect(PAGE).toMatch(/<PageTitle/)
    expect(PAGE, 'and no hand-rolled h1 competing with it').not.toMatch(/<h1[\s>]/)
  })

  it('the type still comes from data-type, so the tag change is invisible', () => {
    // If the heading ever takes its size from the tag, swapping the tag becomes a visual change and
    // the "pixel-identical" claim in the PR stops being true.
    expect(PAGE).toMatch(/data-type="label-l"/)
  })

  it('the h3s that remain in the tree are all panel-level or markdown — the scope claim', () => {
    // The vacuity floor for "only Discover was drift". If a page-level file starts using h3 again this
    // count moves and the classification above must be re-done.
    const walk = (dir: string): string[] => filesUnder(dir, (name) => /\.tsx$/.test(name) && !name.includes('.test.'))
    const withH3 = walk(SRC)
      .filter((abs) => /<h3[\s>]/.test(strip(readSource(abs))))
      .map((abs) => abs.replace(SRC + '/', ''))
    // 2026-08-19, and the classification was re-done as this comment requires:
    //   · `settings/ProvidersPanel` LEFT the list — it reported `h1 → h3` (axe heading-order) and now
    //     renders its group headings through `settingsUI`'s `Section` (an h2), so it writes no heading
    //     tag of its own at all.
    //   · `settings/VoicePanel` JOINED it — its "Learned corrections" sub-heading was an `h4` under a
    //     `Section` h2 (measured live: `H1 > H2 > H2 > H2 > H2 > H4`) and is now the h3 that nesting
    //     actually calls for. Panel-level, correctly nested: the classification above still holds.
    // 2026-09-03, re-done again:
    //   · `settings/DesignPanel` LEFT the list — its palette-group heading now renders through
    //     `Eyebrow as="h3"` (the caption-tier heading treatment), so the file writes no literal
    //     `<h3` tag; the rendered outline still carries the same h3 rung. Panel-level, correctly
    //     nested: the classification above still holds.
    // 2026-09-04, re-done again:
    //   · `settings/VoiceProfilesSection` JOINED it — the Voices section renders its
    //     "Where each voice speaks" sub-heading under the `settingsUI` `Section` h2, so h3 is
    //     the rung nesting calls for (`H1 > H2 > H3`), and it takes its size from
    //     `data-type="label-s"` rather than the tag. Same shape as `VoicePanel`'s own
    //     "Learned corrections" h3 two lines below. Panel-level, correctly nested: the
    //     classification above still holds.
    // 2026-09-06, re-done again:
    //   · `workflows/LedgerRailsPanel` JOINED it — the run-side ledger rails render inside a
    //     `SidePanel`, whose title is the h2, so its "Rail totals" / "Findings rail" / "Verdict /
    //     ROI rail" section headings sit at exactly the rung nesting calls for (`H1 > H2 > H3`).
    //     Identical shape to the three `workflows/` panels already beside it, which are its
    //     siblings on the same run-detail surface. Panel-level, correctly nested: the
    //     classification above still holds.
    // 2026-10-22, re-done again:
    //   · `chat/transcript/SourcesRow` JOINED it (#3820, #5125): "Sources" heads the list of links
    //     an answer's own turn retrieved, a sub-heading inside that turn, not a page area.
    //   · `ui/BuddyCard` JOINED it (#3893, #5116): the card's title names the card's own region
    //     (`aria-labelledby`), inside the playground's stage and, later, the buddy's window.
    //     Panel-level both. Whether each rung sits right under its surface's outline is the axe
    //     heading-order pass's to measure per surface (#3941), not this file census's.
    //   · `chat/beside/LoopBeside` JOINED it (#3824): a loop's detail tile, whose title the pane
    //     host draws as the h2, heads its "Sub-goals" and "Latest cycles" with h3s. Panel-level.
    // 2026-11-14, re-done again:
    //   · `library/setup/SetupPanel` JOINED it: the set-up pane's title, "Feeds, intents and reports",
    //     is its h2, and each group (Feeds, Intents, Reports) heads its own region with an h3.
    //   · `ui/LibraryPreview` JOINED it: the preview's title is the item's h2, and its "About this
    //     item" section heads its rows with an h3. Panel-level both, correctly nested.
    //   · `projects/ProjectAbout` JOINED it (PROJ PR 4): a project's page heads its About this project
    //     section with an h2, and each of its parts (Brief, Instructions, Folder, What a new chat is
    //     told, Secrets) with an h3 under it (`H1 > H2 > H3`). Panel-level, correctly nested.
    //   · `library/PowerTabPanel` JOINED it: the Graph tab's panel is titled by an h2, and a name picked
    //     in it heads its own part with an h3 (its Linked to and Where it is mentioned are h4s). Panel-level.
    // 2026-11-26, re-done again:
    //   · `settings/GuardrailsPanel` JOINED it: inside the Incident kill switch `Section` (an h2), the
    //     review shown before Resume ("Before you resume") and the summary after it ("Unattended work
    //     runs again") each head their own region with an h3 (`H1 > H2 > H3`). Panel-level, correctly
    //     nested.
    // 2026-11-29, re-done again:
    //   · `settings/DoctorPanel` JOINED it: under the panel's "Subsystem probes" h2, each probe
    //     card is a section headed by its name with an h3 (`H1 > H2 > H3`), so a screen reader can
    //     walk from card to card. Panel-level, correctly nested.
    expect(withH3.sort(), 'files still using h3').toEqual([
      'pages/chat/beside/LoopBeside.tsx',
      'pages/chat/transcript/SourcesRow.tsx',
      // The cockpit's task title, which moved with the task detail out of `CodeCockpitPage`.
      'pages/code/cockpit/tasks/TaskDetailView.tsx',
      'pages/library/PowerTabPanel.tsx',
      'pages/library/setup/SetupPanel.tsx',
      'pages/projects/ProjectAbout.tsx',
      // Each probe card's name, under the panel's Subsystem probes h2.
      'pages/settings/DoctorPanel.tsx',
      // The incident review and resumed summary, sub-regions of the Incident kill switch section.
      'pages/settings/GuardrailsPanel.tsx',
      'pages/settings/VoicePanel.tsx',
      'pages/settings/VoiceProfilesSection.tsx',
      'pages/workflows/IntrospectPanel.tsx',
      'pages/workflows/LedgerRailsPanel.tsx',
      'pages/workflows/NodeInspectorDrawer.tsx',
      'pages/workflows/OutboxPanel.tsx',
      'pages/workflows/WorkspacePanel.tsx',
      // `ui/Markdown` is the odd one and is CORRECT: it maps a `###` in authored content to an h3,
      // which is the tag that source asked for. It is not a page chrome decision at all.
      'ui/BuddyCard.tsx',
      'ui/LibraryPreview.tsx',
      'ui/Markdown.tsx',
    ])
  })
})
