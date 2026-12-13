# Testing

The reasons behind how the repository's tests are built and run. Code that holds one of these
points here with a `why:` line.

## Notes: rails

### Deep runs keep every reader of the tree

`tests/rails/test_tier_deep_runs_follow_every_change_tree.py` checks that a test moved to the deep
tier still runs for every change it guards.

Why:

- A web test that reads the source tree (the design detector, the adoption ratchets, the 12 px and
  44 px floors, the contrast census) guards every file it walks, added ones included, and the files
  outside `web/` it reads, which no list names in full.
- Out of quick, such a test runs only in a deep run, so a deep run for any web module or over any
  change must take every one of them. A rail left out of the run for a change it guards would let
  that change through.
- The desktop's source pins are the same over any change, and its other deep files over a change to
  the desktop or `desktop-unit`'s inputs. The browser journeys drive the bundle every web file goes
  into.
- The rail is quick because it guards the map every change's deep run is planned from. The rule it
  holds the tier runner to is in [the tooling notes](tooling.md#javascript-deep-runs).

What it rules out:

- A tree reader tagged quick that is not held there as a security rail.
- A deep run over a change that leaves out a tree reader, a desktop source pin or the journeys.
- A planned JavaScript step that installs or fetches a package
  ([why](tooling.md#only-what-the-clone-has-installed)).

### The public-text rail reads new lines for pronouns

`tests/rails/test_public_text_names_no_review_round_and_no_gendered_pronoun_tree.py` reads every
tracked file's public text: comments and docstrings, and every line of a doc.

Why:

- A review round's names (the round, a reviewer's handle, an item's id) mean nothing to a reader
  who was not there, so the tree holds none.
- The tree still has lines written before the pronoun rule. Until a sweep rewords them, the rail
  reads a pronoun only on the lines a change adds or edits: `git diff -M` against `BASE_SHA`, or
  else the merge base with `origin/main`. Once the sweep is done, the rule reads the whole tree.
- A base the rail cannot find, or a diff it cannot read, fails the rail. A rail that passed on no
  diff would pass on anything.
- The words it looks for are spelled backwards in its source, so its own lines hold none of them.
- `CHANGELOG.md` keeps the names it was written with, and `web/public/THIRD_PARTY_NOTICES.txt` is
  not this repository's text to reword, so neither is read.
- Below 8,000 files read, the walk has broken, and the rail fails rather than passing on nothing.

What it rules out:

- A new or edited comment, docstring or doc line that names a review round or uses a gendered
  pronoun.
- A revert that brings an old pronoun line back.

## Notes: web

### reduce-transparency-turns-every-frost-solid

From `web/src/design/reduceTransparencyDropsEveryFrost.test.ts:7`, the file's header:

`prefers-reduced-transparency` appeared nowhere in web/src, so someone who turned on Reduce
Transparency (System Settings › Accessibility › Display) still got every frosted layer: the
dialog scrims, the slash and mention menus, the glass surfaces and the chips over the memory
graph (Apple's HIG on materials: materials "can differ in response to … accessibility
settings that reduce transparency").

Now one `@media (prefers-reduced-transparency: reduce)` block in design/tokens.css answers it:
no element whose classes carry a `backdrop-blur` utility blurs what is behind it, and `.glass`
is the solid surface it already falls back to. This rail holds the block and holds every frost
in the tree to it, so a new blur inherits the answer or reds here.

jsdom evaluates no media query, so this reads the CSS the browser would.

The background `.glass` takes in the block is the same solid surface `.glass` falls back to where
backdrop-filter is unsupported. The case that counts the tree's `backdrop-blur` utilities is the
vacuity guard: a walk that found nothing would pass the rows after it over an empty tree.

### what-the-frost-walk-leaves-out

From `web/src/design/reduceTransparencyDropsEveryFrost.test.ts:72`, in the walk over every
stylesheet:

The block itself, and `.glass`'s own rules, are the answer, not a frost to answer.
An `@supports (backdrop-filter: …)` condition asks; it frosts nothing.

### the-frost-rail-checks-its-own-reach-first

From `web/src/design/reduceTransparencyDropsEveryFrost.test.ts:93`, in the arbitrary-property
case:

The rail's own reach, checked on specimens first, so a clean tree means something.

An arbitrary-property frost in a class (`[backdrop-filter:blur(8px)]`, `backdrop-[…]`): the
block's `[class*='backdrop-blur']` selector does not reach it, so the tree may not hold one.

### a-phone-title-has-its-row

From `web/src/ui/aPhoneTitleHasItsRow.test.tsx:7`, the file's header:

At 390 px Home's greeting read "Goo…" and a chat's title "A plan for …" (as seen on
screen). The shell's corner cluster (more, Needs you, the bell, the buddy) floats over the
right of the header row, so a bar that stayed between the corners left its title the band's
leftover; and where the row did go below them, the title was owed a third of it while four icons
beside it kept their places.

Now, under `PHONE_MAX` (640 px), every bar's row is below the corners, and the title slot is owed
`PHONE_TITLE_SHARE` (60%) of the row before the cluster's controls fold into its `…`. The cluster's
floor (what never folds, and the `…`) still wins over the share. The rows below are at the review's
390 px and at 360 px: the row is the width less the bar's 16 px edges, 358 and 328 px. jsdom lays
nothing out, so the split is read off its own function and the stacking off the bar's attribute;
`e2e/aPhoneTitleHasItsRow.spec.ts` measures both in a browser.

From `web/e2e/aPhoneTitleHasItsRow.spec.ts:6`, the file's header:

At 390 px Home's greeting read "Goo…" and a chat's title "A plan for …":
the shell's corner cluster floats over the right of the header row, so a row between the corners
left the title the band's leftover, and a row below them owed the title a third of it.

Under 640 px every bar's row is now below the corners, and a title keeps 60% of its row before the
cluster's controls fold into `…` (`ui/TopBar.tsx` PHONE_MAX, `ui/HeaderActions.tsx`
PHONE_TITLE_SHARE). jsdom lays nothing out, so this asks a real browser, at 390 and 360 px.

### the-title-split-off-a-phone

From `web/src/ui/aPhoneTitleHasItsRow.test.tsx:23`:

Not on a phone, the old split: what the slot cannot shed plus a third of the row, at most 96.

### the-floor-wins-over-the-share

From `web/src/ui/aPhoneTitleHasItsRow.test.tsx:32`:

A 140 px floor at 390 px: the slot yields to 358 − 16 − 140 = 202 px, short of its 215.

### the-phone-slot-allows-two-pixels-of-rounding

From `web/e2e/aPhoneTitleHasItsRow.spec.ts:75`:

The slot (back, title, regenerate) is owed 60% of the row; a pixel or two of rounding.

### a-dialog-comes-to-rest-without-overshoot

From `web/src/ui/aDialogComesToRestWithoutOvershoot.test.tsx:6`, the file's header:

Dialogs and destructive confirms entered on `physics.playful` (stiffness 420, damping 14: ratio
0.34), so at the default bounciness they grew about 32% past their size and rang before they
settled; the toasts rose on 380/30 (ratio 0.77) or `playful`, and a switch's knob ran on 800/34
(ratio 0.60). The calmer motion was shown side by side before it was built.

Now each enters on `spring.settle`: critically damped (ratio 1.0), response 0.3 s (stiffness
(2π / 0.3)² ≈ 439, damping 2√439 ≈ 41.9), at rest in about 0.4 s and never past it. Their start
positions are unchanged; only the spring is. Each surface is RENDERED, and the transition framer
was handed is recorded: `framer-motion` is wrapped so every `motion.*` logs its props.

### a-dialog-leaves-the-way-it-came

From `web/src/ui/aDialogLeavesTheWayItCame.test.tsx:6`, the file's header:

Every raised sheet rose from one place and sank to another: it entered from `scale: 0.96–0.97`
and 9–18 px low, and left to `scale: 0.98, y: 6`, so the way out was not the way in.
Now each sheet spreads `samePath` (design/motion.ts) and leaves to the values it
rose from.

The sheets are Modal, DialogShell (every confirm, prompt and alert), SnipOverlay and the update
sheet. Each is RENDERED, and the props framer was handed are recorded: `initial` and `exit` are
not DOM attributes, so `framer-motion` is wrapped and every `motion.*` logs what it received.

### same-path-holds-no-transition

From `web/src/design/motion.test.ts:361`:

`samePath` is in NOT_WALKED because it holds no transition: each caller keeps its own, gated one.
Held here, so the exemption cannot hide an ungated spring put into it later.

### the-yes-no-marker-is-not-vacuous

From `web/src/pages/dashboard/aGateIsAnsweredOnTheRouteItsAskTakes.test.tsx:84`:

The marker the absent rows below read is on the pair an approval does draw: a vacuous marker
would pass them all.

### the-pool-section-hides-only-an-empty-pool

From `web/src/pages/settings/toolServerConnections.test.tsx:53` and `:60`:

The old gate (`live_connections || spawns`) hid this entirely. "4 servers, 0 connected" is a
real answer to "are my tool servers set up?", not an empty state.

Nothing configured and nothing ever started: the one state worth hiding.

### closed-with-their-chat-waits-for-its-first

From `web/src/pages/settings/toolServerConnections.test.tsx:77`:

On a single-chat install this is permanently 0, and a zero cell beside the others reads as a
broken reading rather than one that has not happened yet.

### the-pool-section-is-drawn-on-diagnostics

From `web/src/pages/settings/toolServerConnections.test.tsx:91`, and its header:

Where the section is drawn (Diagnostics, and no longer the Tools page) is read from the source by
toolServerConnectionsPlace.test.ts, a rail of its own, so these cases stay at the component's seam.

(The tile was above the Tools list; it is Settings › Diagnostics' "Tool server connections" now,
in people's words: Servers, Connected now, Started, Closed when idle, Closed with their chat.)

From `web/src/pages/settings/toolServerConnectionsPlace.test.ts:7`, the file's header:

The tool-server section is drawn on Diagnostics, and the Tools page no longer reads the pool.
Split from toolServerConnections.test.tsx, which holds what the section shows and stays quick at
the component's seam. This case reads two page sources, so it is a rail over the tree, and deep.
The rail reads the Tools page's own text only, so a quick render holds that half too:
`pages/tools/theLastToolsFocusRingIsNotCut.test.tsx` draws the page with servers in the pool and
finds no pool read and no section.

### the-pool-read-left-the-tools-page

From `web/src/ui/loadErrorCensus.test.ts:967`, in the Tools page's count:

3 → 2: the connection pool's read left with its tile. Settings › Diagnostics reads it now, and
says when it can't (`pages/settings/ToolServerConnections.tsx`).
