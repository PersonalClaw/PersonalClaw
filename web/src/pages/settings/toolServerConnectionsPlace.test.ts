// @tier deep — reads the Settings and Tools page sources for where the section is drawn
import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

// ── The tool-server section is drawn on Diagnostics, and the Tools page no longer reads the pool ──
//
// Split from toolServerConnections.test.tsx, which holds what the section shows and stays quick at
// the component's seam. This case reads two page sources, so it is a rail over the tree, and deep.

const here = dirname(fileURLToPath(import.meta.url))
const read = (rel: string) => readFileSync(join(here, rel), 'utf8')

describe('the tool server connections section', () => {
  it('Diagnostics draws it, and the Tools page no longer reads the pool', () => {
    expect(read('./DiagnosticsPanel.tsx')).toMatch(/<ToolServerConnectionsSection \/>/)
    expect(read('../tools/ToolsPage.tsx')).not.toMatch(/mcpPoolStats|McpPoolTile|connection pool/i)
  })
})
