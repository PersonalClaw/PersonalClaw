/** The least width, in px, the chat's work keeps beside a pane: the composer's one-row footer (`+`,
 *  the agent and model pickers at their shortest, Context, and the send cluster with the chat's gear)
 *  with the composer's own padding. Below it the footer's controls run over each other and Tab walks back
 *  across them. The chat hands it to its pane host (`PaneHost`'s `workMin`), so a tile beside the
 *  thread gives way, then stacks, before the composer does.
 *
 *  A constant, guarded: `e2e/composerFooterGeometry.spec.ts` draws the thread at exactly this width
 *  beside the tile and the session inspector and fails if the real footer no longer holds every
 *  control apart and in order there. Raise it when a control is added to the footer. */
//
// Measured on 11-29 on the footer of two pickers and a gear: at 1280 x 900, beside the detail tile and the
// session inspector, Chromium on macOS held every control apart and in order with the thread down to 320 px,
// and not at 316. The constant is 40 px over that, one footer control, for another platform's fonts; the drift
// guard draws the thread at exactly this width, so a font that needs more reds there, not in use.
export const COMPOSER_LEAST_WIDTH = 360
