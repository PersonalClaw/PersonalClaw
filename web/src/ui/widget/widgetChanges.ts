/** Whether a widget can be changed where it is drawn, and the line that says those changes are not
 *  kept yet.
 *
 *  A widget runs in a sandboxed frame with no origin of its own (`widgetSrcdoc.ts`): nothing it holds
 *  survives the frame. A location added to a clock, a box ticked, a value typed is gone on the next
 *  load, on another device or after a reload, and the widget gave no sign of it. Until widgets keep
 *  their own state, one that can be changed says so, in one quiet line. A widget with nothing to
 *  change (a chart, a table) says nothing.
 *
 *  Read from the widget's own source: a form control, an editable region, an event handler (as an
 *  attribute, a listener or a React prop), or React state. */
const CHANGEABLE = new RegExp([
  String.raw`<(?:input|select|textarea|button)\b`,
  String.raw`\bcontenteditable\b`,
  String.raw`\son(?:click|input|change|submit|keydown|keyup|pointerdown|pointerup)\s*=`,
  String.raw`\baddEventListener\s*\(`,
  String.raw`\buse(?:State|Reducer)\s*\(`,
].join('|'), 'i')

/** The widget's source holds something a person can change in its frame. */
export function canChange(source: string): boolean {
  return CHANGEABLE.test(source)
}

/** The line a changeable widget shows under its frame. */
export const UNSAVED_LINE = "Changes here aren't saved yet."
