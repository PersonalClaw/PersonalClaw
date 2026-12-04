import { afterEach, beforeEach } from 'vitest'
import { MotionGlobalConfig } from 'framer-motion'

/** Ends framer-motion's animations on their next frame in each case of the scope this is called
 *  in: a file's top level, or one describe. An exit still runs what follows it (AnimatePresence's
 *  onExitComplete, a focus trap's return), only without waiting out its spring, which spent about
 *  a second of wall time on each close of a Modal.
 *
 *  Opt-in, never in setup.ts: a test that reads framer-motion's own timing, like
 *  routeFadeSurvivesASuspension or appSdkUi, needs the real animations. Each case gets back the
 *  value its beforeEach found, so a file that sets the config itself keeps its own. A wait that
 *  leaned on the spring shows once the spring is gone: the Composer's Sent label (620 ms) only
 *  outlived a close because the spring ran longer. Each file moved onto this gets its own run. */
export function skipMotion(): void {
  let found: boolean | undefined
  beforeEach(() => {
    found = MotionGlobalConfig.skipAnimations
    MotionGlobalConfig.skipAnimations = true
  })
  afterEach(() => {
    MotionGlobalConfig.skipAnimations = found
  })
}
