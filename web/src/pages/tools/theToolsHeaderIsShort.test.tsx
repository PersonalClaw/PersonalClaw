/** The Tools page leads with its tools. The Tool groups tile above the list was two paragraphs, a
 *  row of group chips, a grid of what each surface starts with and a config hint; the MCP pool a grid
 *  of seven counters. At rest each is its heading row and one line now, with the rest behind
 *  Details. A group this install cannot offer stays in view: it is the one thing there that is wrong. */
import { describe, it, expect, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { ToolGroupsTile } from './ToolGroupsTile'
import type { ToolGroupsData } from '../../lib/api'

const group = (name: string, over: Record<string, unknown> = {}) => ({
  name, display: name[0].toUpperCase() + name.slice(1), toolCount: 3, tools: [`${name}_a`, `${name}_b`, `${name}_c`],
  alwaysOn: name === 'core', offerable: true, ...over,
})
const DATA = {
  enabled: false,
  groups: [group('core'), group('memory'), group('calendar', { offerable: false })],
  surfaceDefaults: { chat: [], background: ['core', 'memory'] },
} as unknown as ToolGroupsData

describe('the Tool groups tile', () => {
  it('is its heading row and one line at rest', () => {
    render(<ToolGroupsTile data={DATA} onChanged={vi.fn()} />)
    expect(screen.getByText('Off: every session loads every tool.')).toBeTruthy()
    expect(screen.getByRole('switch', { name: 'Tool groups' })).toBeTruthy()
    expect(screen.queryByText(/What each surface/)).toBeNull()
    expect(screen.queryByText(/less context used on every turn/)).toBeNull()
  })

  it('keeps a group this install cannot offer in view', () => {
    render(<ToolGroupsTile data={DATA} onChanged={vi.fn()} />)
    expect(screen.getByText(/Not available in this install/).parentElement?.textContent).toContain('Calendar')
  })

  it('holds the rest behind Details', () => {
    render(<ToolGroupsTile data={DATA} onChanged={vi.fn()} />)
    const details = screen.getByRole('button', { name: 'Details' })
    expect(details.className.split(/\s+/), 'a 44 px target below the large breakpoint').toEqual(expect.arrayContaining(['max-lg:min-h-11', 'max-lg:min-w-11']))
    expect(details.getAttribute('aria-expanded')).toBe('false')
    fireEvent.click(details)
    expect(screen.getByText(/What each surface would start with/)).toBeTruthy()
    expect(screen.getByText(/less context used on every turn/)).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Hide details' }).getAttribute('aria-expanded')).toBe('true')
  })

  it('says what the switch does when it is on', () => {
    render(<ToolGroupsTile data={{ ...DATA, enabled: true }} onChanged={vi.fn()} />)
    expect(screen.getByText('On: background, autonomous and helper runs start focused.')).toBeTruthy()
  })
})
