// @tier quick
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import { MotionGlobalConfig, animate, motionValue } from 'framer-motion'
import { skipMotion } from './skipMotion'

// ── skipMotion reaches the cases it is called for, and no others ────────────────────────────────
//
// The closest existing test is routeFadeSurvivesASuspension, which reads framer-motion's real
// timing on the shell's route fade. It is not extended: it is deep (a whole App mount, past the
// quick budget), and what it reads is the shell's fade, not the helper's scope. These cases read
// framer-motion itself, on a motion value, in a few frames.

/** A ten-second animation of a fresh motion value from 0 to 1: under real motion it is nowhere
 *  near 1 a few frames in, however slow the machine. */
const tenSeconds = () => {
  const value = motionValue(0)
  return { value, controls: animate(value, 1, { duration: 10 }) }
}
const frames = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))

describe('a scope that calls skipMotion', () => {
  skipMotion()

  it('ends an animation on its next frame', async () => {
    // Skipped, framer-motion makes no animation at all: the controls it returns hold nothing to
    // wait for, and the value takes its last keyframe on the next frame.
    const { value } = tenSeconds()
    await frames(50)
    expect(value.get()).toBe(1)
  })
})

it('a case outside that scope gets framer-motion’s real animations back', async () => {
  expect(MotionGlobalConfig.skipAnimations).toBeFalsy()
  const { value, controls } = tenSeconds()
  await frames(50)
  expect(value.get()).toBeLessThan(1)
  controls.stop()
})

describe('a file that set the config itself', () => {
  beforeAll(() => { MotionGlobalConfig.skipAnimations = true })
  afterAll(() => { MotionGlobalConfig.skipAnimations = false })

  describe('and calls skipMotion in one describe', () => {
    skipMotion()
    it('runs that describe skipped', () => { expect(MotionGlobalConfig.skipAnimations).toBe(true) })
  })

  it('keeps its own value after that describe, not a reset to false', () => {
    expect(MotionGlobalConfig.skipAnimations).toBe(true)
  })
})
