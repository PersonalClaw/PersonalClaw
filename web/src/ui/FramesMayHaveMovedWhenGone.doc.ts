import type { UiDoc } from './uiDoc'

// Doc object for FramesMayHaveMovedWhenGone, the inline form of useFramesMayHaveMovedWhenGone
// (`framesMayHaveMoved.ts`). It draws nothing: it is how an overlay drawn inline says, in the
// commit that takes it off the page, that the widget frames under it may have moved.
const doc: UiDoc = {
  name: 'FramesMayHaveMovedWhenGone',
  keywords: ['overlay', 'widget', 'frame', 'flyout', 'palette', 'pointer', 'bridge', 'leave', 'unmount'],
  description:
    'Renders nothing. Placed inside an overlay drawn inline over the page (a flyout, the command palette), it tells the widget bridge that the frames may have moved in the same commit that removes the overlay, so a pointer resting where the overlay was is read as the frame coming to rest under it, not as the owner moving onto it.',
  props: [],
  bestPractices: [
    { guidance: true, description: 'Render it inside the element that leaves, so it unmounts in the commit that takes the overlay off the page.' },
    { guidance: true, description: 'In an overlay component of its own (a dialog, a sheet, a modal), call useFramesMayHaveMovedWhenGone() instead.' },
    { guidance: false, description: 'Do not signal from an effect cleanup or an exit animation’s onExitComplete: both run after the overlay has left, and a pointer arriving in between reads as the owner’s.' },
    { guidance: false, description: 'Do not add an overlay over the widget frames without it: anOverlaySaysItWentAsItLeaves.test.tsx pins which overlays say it, by path.' },
  ],
  anatomy: ['nothing drawn (a layout-effect cleanup that says the frames may have moved)'],
}

export default doc
