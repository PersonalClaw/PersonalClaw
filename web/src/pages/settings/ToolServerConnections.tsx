import { api, type McpPoolStats } from '../../lib/api'
import { useQuery } from '../../lib/data'
import { LoadError } from '../../ui/ListScaffold'
import { Section } from './settingsUI'

/** Settings › Diagnostics: how the gateway's connections to tool servers are doing, from the pool's live
 *  snapshot (shared against per-chat connections) and its lifetime counters.
 *
 *  It was a tile above the Tools list, and a diagnostic there: the person on that page wants their
 *  tools (the UI review's wording list, T2). Here it is one of the gateway's own readings, beside its
 *  waits and its log, in people's words rather than the pool's (spawn, reap, evict). */
export function ToolServerConnectionsSection() {
  // Its read keeps its failure (`ui/loadErrorCensus.test.ts`): a pool that can't be read says so, with Retry, rather
  // than reading as an empty one. Under the `tools` namespace, so a change on the Tools page reads it again.
  const { data, error, refresh } = useQuery<McpPoolStats>('tools:pool-stats', () => api.mcpPoolStats())
  if (error) {
    return (
      <Section title="Tool server connections">
        <LoadError what="tool server connections" error={error} onRetry={refresh} />
      </Section>
    )
  }
  return <ToolServerConnections stats={data ?? null} />
}

/** Exported for test: which pool states render at all, and the conditional last cell, are only
 *  observable by rendering against a stubbed stats object (jsdom lays nothing out). */
export function ToolServerConnections({ stats }: { stats: McpPoolStats | null }) {
  // The servers count joins the gate: "the pool knows N servers and has opened none" is a real
  // answer. Only an empty pool is worth hiding.
  if (!stats) return null
  if (!(stats.live_connections || stats.spawns || stats.configured_servers)) return null
  const cells: Array<{ label: string; value: number | undefined }> = [
    // Servers lead: the denominator the others are read against.
    { label: 'Servers', value: stats.configured_servers },
    { label: 'Connected now', value: stats.live_connections },
    { label: 'Shared by chats', value: stats.shared_conns },
    { label: 'One per chat', value: stats.session_conns },
    { label: 'Calls reusing a connection', value: stats.reused },
    { label: 'Started', value: stats.spawns },
    { label: 'Closed when idle', value: stats.reaps },
    // The one counter tied to a chat's life rather than to pooling, so shown only once it has
    // happened: a zero beside the others reads as broken, not as not yet.
    ...(stats.evicted ? [{ label: 'Closed with their chat', value: stats.evicted }] : []),
  ]
  return (
    <Section title="Tool server connections">
      <div className="grid gap-2" style={{ gridTemplateColumns: 'repeat(auto-fill, minmax(140px, 1fr))' }}>
        {cells.map((c) => (
          <div key={c.label} data-connection-cell=""
            className="rounded-lg border border-outline-variant/40 bg-surface-container/50 px-3 py-2">
            <div data-type="title-m" className="text-on-surface tabular-nums">{c.value ?? 0}</div>
            <div data-type="caption" className="text-on-surface-low">{c.label}</div>
          </div>
        ))}
      </div>
    </Section>
  )
}
