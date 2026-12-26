/** Whether a widget can be changed where it is drawn, and the line that says when those changes are
 *  not kept.
 *
 *  A widget runs in a sandboxed frame with no origin of its own (`widgetSrcdoc.ts`): nothing it holds
 *  survives the frame. On Home the page around it keeps what it stores and what is typed or ticked
 *  in its fields (`keptValues.ts`). Everywhere else, and for what a widget holds only in its own
 *  script, a location added to a clock is gone on the next load. A widget that can lose a change
 *  says so, in one quiet line. One with nothing to change (a chart, a table) says nothing.
 *
 *  Whether it can be changed is read from the widget's own source: a form control, an editable
 *  region, an event handler (as an attribute, a listener or a React prop), or React state. What is
 *  kept of it is what its frame reports once loaded. */
import type { KeepReport } from './keptValues'

const FIELD = String.raw`<(?:input|select|textarea)\b|\bcontenteditable\b`
const HANDLER = String.raw`\son(?:click|input|change|submit|keydown|keyup|pointerdown|pointerup)\s*=`
const CHANGEABLE = new RegExp([
  FIELD,
  String.raw`<button\b`,
  HANDLER,
  String.raw`\baddEventListener\s*\(`,
  String.raw`\buse(?:State|Reducer)\s*\(`,
].join('|'), 'i')
const HAS_FIELD = new RegExp(FIELD, 'i')
const HAS_SCRIPT = new RegExp(`<script\\b|${HANDLER}`, 'i')

/** The widget's source holds something a person can change in its frame. */
export function canChange(source: string): boolean {
  return CHANGEABLE.test(source)
}

/** The widget may have something to keep. One without is drawn at once, with nothing read for it. */
export function mayKeep(source: string): boolean {
  return canChange(source) || source.includes('localStorage')
}

/** The line a changeable widget shows under its frame. */
export const UNSAVED_LINE = "Changes here aren't saved yet."
/** The same for a widget on Home of which only a part is kept. */
export const SOME_UNSAVED_LINE = 'Some changes here may not be saved.'
/** What to do about it, on Home: rewritten once, the widget uses the storage. */
export const ASK_LINE = 'Ask in the chat to have this widget keep them.'

/** The line this widget shows under its frame, or null for none. *report*: what its frame says it
 *  can't keep, where its host stores its changes. */
export function unsavedLine(source: string, report?: KeepReport): string | null {
  if (!canChange(source)) return null
  if (!report) return UNSAVED_LINE
  // A script that never asked for the storage may hold the changes itself.
  if (report.nameless || (HAS_SCRIPT.test(source) && !report.stores)) {
    return `${report.nameless || HAS_FIELD.test(source) ? SOME_UNSAVED_LINE : UNSAVED_LINE} ${ASK_LINE}`
  }
  // A password, a code, a card number or a file: no rewrite makes those kept.
  return report.unkept ? SOME_UNSAVED_LINE : null
}
