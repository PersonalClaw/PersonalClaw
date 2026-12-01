import { useLayoutEffect } from 'react'

/** Something over the page's widget frames went away (a ui/Modal, a shell dialog, a ui/Popover,
 *  the command palette, the snip overlay or the tour closing): a pointer resting where a frame
 *  now sits did not move onto it. The widget bridge stamps every frame it tracks as coming to rest
 *  again (`useWidgetActionBridge`'s `widgetFramesMayHaveMoved`), so an arrival right after is not
 *  read as the owner's move onto one. An event, so the overlays need not import the bridge. */
export const FRAMES_MAY_HAVE_MOVED = 'ne:frames-may-have-moved'

export function framesMayHaveMoved(): void {
  if (typeof window !== 'undefined') window.dispatchEvent(new Event(FRAMES_MAY_HAVE_MOVED))
}

/** Says {@link framesMayHaveMoved} as the overlay that calls it leaves the page: in the commit that
 *  takes it off, from a layout effect's cleanup. An effect's cleanup, or framer-motion's
 *  `onExitComplete` (which fires from one), runs after that commit, so a pointer arriving over a
 *  frame the overlay uncovered could be read before the bridge heard the overlay go, and taken
 *  for the owner's own move onto it. */
export function useFramesMayHaveMovedWhenGone(): void {
  useLayoutEffect(() => () => framesMayHaveMoved(), [])
}

/** {@link useFramesMayHaveMovedWhenGone} for an overlay drawn inline (a flyout, the palette):
 *  render it inside the element that leaves. */
export function FramesMayHaveMovedWhenGone(): null {
  useFramesMayHaveMovedWhenGone()
  return null
}
