// @tier deep — reads the Settings and Tools page sources for where the section is drawn
import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

// why: docs/architecture/testing.md#the-pool-section-is-drawn-on-diagnostics

const here = dirname(fileURLToPath(import.meta.url))
const read = (rel: string) => readFileSync(join(here, rel), 'utf8')

describe('the tool server connections section', () => {
  it('Diagnostics draws it, and the Tools page no longer reads the pool', () => {
    expect(read('./DiagnosticsPanel.tsx')).toMatch(/<ToolServerConnectionsSection \/>/)
    expect(read('../tools/ToolsPage.tsx')).not.toMatch(/mcpPoolStats|McpPoolTile|connection pool/i)
  })
})
