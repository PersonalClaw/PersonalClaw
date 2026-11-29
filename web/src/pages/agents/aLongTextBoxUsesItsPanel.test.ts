/** Two long-text boxes in Capabilities' side panels, sized the other way round from what they hold.
 *  An agent's system prompt is the agent, and its box stopped at 18rem, leaving the panel's lower half
 *  empty under a prompt that scrolled: it now takes most of the panel's height before it scrolls. A
 *  skill's accepted refinements had no cap at all, so a long run of them pushed the rest of the skill
 *  out of view: they now scroll in their own box. jsdom draws no layout, so the sizes are read where
 *  they are set. */
import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

const read = (rel: string) => readFileSync(join(process.cwd(), 'src', rel), 'utf8')

describe('a long-text box in a side panel', () => {
  it("an agent's system prompt takes most of the panel's height before it scrolls", () => {
    const box = read('pages/agents/AgentDetail.tsx').match(/aria-label="System prompt" className="([^"]+)"/)
    expect(box, 'the system prompt box').not.toBeNull()
    expect(box![1]).toContain('max-h-[70vh]')
    expect(box![1]).toContain('overflow-y-auto')
    expect(box![1]).not.toContain('max-h-72')
  })

  it("a skill's accepted refinements scroll in a capped box", () => {
    const list = read('pages/skills/SkillInspector.tsx').match(/aria-label=\{`Accepted refinements of \$\{name\}`\} className="([^"]+)"/)
    expect(list, 'the refinements list').not.toBeNull()
    expect(list![1]).toContain('max-h-72')
    expect(list![1]).toContain('overflow-y-auto')
  })
})
