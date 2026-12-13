import { useEffect, useMemo, useRef, useState } from 'react'
import { ResultAnnouncement } from '../../ui/ListControls'
import { Pause, Play, Trash2, ArrowDownToLine } from 'lucide-react'
import { Surface } from '../../ui/Surface'
import { SearchField } from '../../ui/SearchField'
import { WindowedList } from '../../ui/WindowedList'
import { withWeight } from '../../design/fontWeight'
import { api } from '../../lib/api'
import { accentChip } from '../../design/accent'
import { GatewayWaitSection } from './GatewayWaitSection'
import { ToolServerConnectionsSection } from './ToolServerConnections'
import { PanelHeader, Section } from './settingsUI'
import { reportActionFailure } from '../../app/reportingWrite'
import { openEventStream, type EventStreamLike } from '../../lib/eventStream'

/** A single streamed log entry (backend emits {level, msg} JSON per SSE frame,
 *  msg already formatted as "<ts> <LEVEL> <logger>: <message>"). */
interface LogEntry { level: string; msg: string; key: number }

const LEVELS = ['DEBUG', 'INFO', 'WARNING', 'ERROR'] as const
type Level = (typeof LEVELS)[number]

// Rank for "this entry is at or above the selected floor" filtering.
const RANK: Record<string, number> = { DEBUG: 10, INFO: 20, WARNING: 30, ERROR: 40 }

const LEVEL_TONE: Record<string, string> = {
  DEBUG: 'var(--color-on-surface-low)',
  INFO: 'var(--color-info)',
  WARNING: 'var(--color-warn)',
  ERROR: 'var(--color-danger)',
}

const MAX_ENTRIES = 2000  // client-side cap so a long session can't grow unbounded

/** Settings → Diagnostics: a live tail of the backend log stream (SSE, with
 *  ring-buffer replay on connect) plus the runtime log-level control. The only
 *  in-app window into gateway logs — previously this needed terminal access. */
export function DiagnosticsPanel() {
  const [entries, setEntries] = useState<LogEntry[]>([])
  const [paused, setPaused] = useState(false)
  const [filter, setFilter] = useState('')
  const [minLevel, setMinLevel] = useState<Level>('DEBUG')
  const [level, setLevel] = useState<string>('')      // backend logger level
  const [levelBusy, setLevelBusy] = useState(false)
  const [connected, setConnected] = useState(false)
  const [autoscroll, setAutoscroll] = useState(true)

  const pausedRef = useRef(paused)
  pausedRef.current = paused
  const keyRef = useRef(0)
  const scrollRef = useRef<HTMLDivElement>(null)

  // Load the current backend logger level once.
  useEffect(() => { api.logLevel().then(setLevel).catch(() => {}) }, [])

  // Subscribe to the live log SSE (ring-buffer replay + live tail). While paused,
  // frames are dropped (not buffered) — resuming shows the live tail, not a backlog.
  useEffect(() => {
    let es: EventStreamLike | null = null
    try { es = openEventStream(api.logsUrl(300)) } catch { return }
    es.onopen = () => setConnected(true)
    es.onmessage = (e) => {
      if (pausedRef.current) return
      try {
        const d = JSON.parse(e.data) as { level?: string; msg?: string }
        if (typeof d.msg !== 'string') return
        const entry: LogEntry = { level: (d.level || 'INFO').toUpperCase(), msg: d.msg, key: keyRef.current++ }
        setEntries((prev) => {
          const next = prev.length >= MAX_ENTRIES ? prev.slice(prev.length - MAX_ENTRIES + 1) : prev
          return [...next, entry]
        })
      } catch { /* ignore malformed frame */ }
    }
    es.onerror = () => setConnected(false)
    return () => { es?.close() }
  }, [])

  // Autoscroll to the newest entry when enabled + not paused.
  useEffect(() => {
    if (autoscroll && !paused && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight
    }
  }, [entries, autoscroll, paused])

  const q = filter.trim().toLowerCase()
  const visible = useMemo(
    () => entries.filter((e) => RANK[e.level] >= RANK[minLevel] && (q === '' || e.msg.toLowerCase().includes(q))),
    [entries, minLevel, q],
  )

  const changeLevel = async (l: Level) => {
    if (levelBusy) return
    setLevelBusy(true)
    // 🔑 THE PILL'S VALUE COMES FROM THE RESPONSE, so `/* leave prior */` meant a refused change moved
    // nothing and said nothing — the family's data-driven shape, where a failure leaves the user with
    // no evidence at all and clicking again is the only reasonable guess. `setLevel` stays gated on the
    // response so the pill can never claim a level the backend rejected; `reportActionFailure` is the
    // documented form here rather than `reportingWrite`, because this call's RESULT is what sets state.
    await api.setLogLevel(l)
      .then((r) => setLevel(r.level))
      .catch(reportActionFailure(`set the log level to ${l}`))
    setLevelBusy(false)
  }

  return (
    <div>
      {/* Every other settings sub-route opens with `PanelHeader` — its title is the page's `h1`. These two
          panels started straight at their first `<section>`, so `#/settings/design` measured **h1s=0** and
          its outline began at `h2: Color scheme` with nothing above it, while all 26 siblings had exactly
          one. The PanelHeader-as-h1 change gave every panel that USES it an h1; it could not reach a panel that never rendered one. */}
      <PanelHeader
        title="Diagnostics"
        hint="How long the gateway keeps work waiting, its tool server connections, a live tail of its own log, and the backend log level. Nothing here changes your data — the level is the only setting it writes, and it persists across restarts."
      />

      {/* ── How long the gateway keeps work waiting: why pages are slow to fill ── */}
      <GatewayWaitSection />

      {/* ── The gateway's connections to tool servers (it was a tile above the Tools list) ── */}
      <ToolServerConnectionsSection />

      {/* ── Runtime log level ── */}
      {/* `Section` like the other 23 panels: this page and Design were the pair still rendering
          section titles at `text-[1.0625rem]`, 17px beside a sibling page's 15px. */}
      <Section title="Backend log level" hint="Change how verbose the gateway logs are, live. Persists across restarts.">
        <Surface tone="container" radius="lg" className="px-l py-m">
          <div className="flex items-center gap-s">
            <div className="inline-flex rounded-pill bg-surface-container p-1">
              {/* 🔴 Both level pickers on this panel marked the chosen level with a background fill and
                  nothing else — and they are the app's recorded one-of-N idiom, so they take its form:
                  `<dimension>: <value>` plus `aria-pressed`. The two dimensions are genuinely different
                  (what the BACKEND logs vs the floor this VIEW shows), which is exactly why each needs to
                  say which one it is. */}
              {LEVELS.map((l) => {
                const on = level === l
                return (
                  <button key={l} aria-label={`Backend log level: ${l}`} aria-pressed={on}
                    onClick={() => changeLevel(l)} disabled={levelBusy}
                    data-type="body-s" className="rounded-pill px-m h-8 transition-colors disabled:opacity-60"
                    style={on ? { background: 'var(--color-surface-highest)', color: 'var(--color-on-surface)' } : { color: 'var(--color-on-surface-low)' }}>
                    {l}
                  </button>
                )
              })}
            </div>
            {/* stays raw (ratchet): a role's inherited wght would flatten the <strong> level */}
            {level && <span className="text-on-surface-low text-[0.75rem]">Current: <strong className="text-on-surface-var">{level}</strong></span>}
          </div>
        </Surface>
      </Section>

      {/* ── Live log stream ── */}
      <Section
        title="Live logs"
        hint={
          <span className="flex items-center gap-1.5">
            <span className="inline-block size-1.5 rounded-pill" style={{ background: connected ? 'var(--color-ok)' : 'var(--color-on-surface-low)' }} />
            {connected ? 'Streaming' : 'Connecting…'} · {visible.length} shown{entries.length !== visible.length ? ` of ${entries.length}` : ''}
          </span>
        }
        right={
          <div className="flex items-center gap-s">
            {/* 🔴 THE VISIBLE COUNTERPART OF THE NAME THIS GROUP ALREADY HAS. Measured on
                `#/settings/diagnostics`: both pill rows on this panel render the identical visible
                string "DEBUG INFO WARNING ERROR", while one WRITES a persistent backend setting and
                this one only filters what is on screen. Their accessible names already say which is
                which — "Backend log level: DEBUG" vs "Show DEBUG and above", per the note on the
                other group — so the only reader who could tell them apart was the one using a screen
                reader. This is the sighted half of that same fix.
                `sm:` only: on phone the toolbar is tight and the two groups sit far apart under
                their own headings, so the label buys less there than the width costs. */}
            <span data-type="caption" className="hidden shrink-0 text-on-surface-low sm:inline">Show</span>
            {/* min-level floor for the VIEW (distinct from the backend level) */}
            <div className="inline-flex rounded-pill bg-surface-container p-1">
              {LEVELS.map((l) => {
                const on = minLevel === l
                return (
                  <button key={l} aria-label={`Show ${l} and above`} aria-pressed={on}
                    onClick={() => setMinLevel(l)} title={`Show ${l} and above`}
                    data-type="caption" className="rounded-pill px-2.5 h-7 transition-colors"
                    style={on ? { background: 'var(--color-surface-highest)', color: 'var(--color-on-surface)' } : { color: 'var(--color-on-surface-low)' }}>
                    {l}
                  </button>
                )
              })}
            </div>
            <button onClick={() => setAutoscroll((v) => !v)} aria-pressed={autoscroll} title={autoscroll ? 'Autoscroll on' : 'Autoscroll off'}
              className="inline-flex items-center justify-center size-8 rounded-lg transition-colors"
              style={autoscroll ? accentChip : { background: 'var(--color-surface-high)', color: 'var(--color-on-surface-low)' }}>
              <ArrowDownToLine size={15} />
            </button>
            <button onClick={() => setPaused((v) => !v)} title={paused ? 'Resume' : 'Pause'}
              className="inline-flex items-center justify-center size-8 rounded-lg bg-surface-high text-on-surface-var transition-colors hover:bg-surface-highest">
              {paused ? <Play size={15} /> : <Pause size={15} />}
            </button>
            <button onClick={() => setEntries([])} title="Clear"
              className="inline-flex items-center justify-center size-8 rounded-lg bg-surface-high text-on-surface-var transition-colors hover:text-danger">
              <Trash2 size={15} />
            </button>
          </div>
        }
      >

        {/* search within the tail */}
        <div className="mb-s">
          <SearchField value={filter} onChange={setFilter} size="md" placeholder="Filter log lines…"
            ariaLabel="Filter log lines" />
          {/* Two dimensions narrow this tail — the text filter AND the level buttons — so `active`
              covers both, compared against `minLevel`'s own default of DEBUG (the least restrictive
              level, i.e. "not filtering"). `visible` is the array the log body renders. */}
          <ResultAnnouncement count={visible.length} noun="lines"
            active={q !== '' || minLevel !== 'DEBUG'} />
        </div>

        <Surface tone="container" radius="lg" className="p-0 overflow-hidden">
          {/* The log lines are plain text, so this region has NO focusable descendant: a
              keyboard user could not scroll it at all (WCAG 2.1.1; axe
              scrollable-region-focusable, serious). Measured 1743px of output hidden below
              the fold. A tab stop hands scrolling to the browser; role+label keep it
              announced as a named container. Same resolution as the kanban columns, the
              shell denylist and the inbox procedure. */}
          {/* `focus-visible:-outline-offset-2` completes the canonical scroll-region form — see
              `LearningPage`. This one was the WORST of the family: it fills a rounded
              `overflow-hidden` card, so the ring was clipped on all FOUR sides (4px lost per side,
              its entire reach) and a keyboard user tabbing into the log saw nothing at all. */}
          <div ref={scrollRef} data-type="caption" className="max-h-[60vh] min-h-[240px] overflow-y-auto p-3 font-mono leading-relaxed focus-visible:-outline-offset-2"
            tabIndex={0} role="group" aria-label="Log output"
            style={{ fontFamily: '"JetBrains Mono", ui-monospace, monospace' }}>
            {visible.length === 0 ? (
              <div data-type="body-s" className="py-8 text-center text-on-surface-low" style={{ fontFamily: 'var(--font-sans)' }}>
                {paused ? 'Paused — resume to see live logs.' : entries.length === 0 ? 'Waiting for log entries…' : 'No lines match the current filter.'}
              </div>
            ) : (
              // The log tail is the surface that gets long WITHOUT a user doing
              // anything — MAX_ENTRIES is a 2,000-line ring buffer, so this renders up to
              // 2,000 wrapped mono lines while new ones arrive several times a second.
              // `enableRowKeyboard={false}` on purpose: a log line is not focusable and this
              // region is deliberately ONE tab stop (the `tabIndex/role=group/aria-label`
              // trio above, pinned by design/scrollRegionNamed.test.tsx) so the browser
              // scrolls it — owning the arrow keys here would take that away.
              <WindowedList
                items={visible}
                rowKey={(e) => String(e.key)}
                // VARIABLE and unavoidably so: `whitespace-pre-wrap break-words` means one
                // entry is as many visual lines as its message needs at the current width.
                // 24px is a single unwrapped line (0.75rem x leading-relaxed + py-0.5 + rule).
                rowHeights="variable"
                estimateRowHeight={24}
                gap={0}
                noun="lines"
                findHint="use the Filter log lines field above, which filters every buffered line."
                enableRowKeyboard={false}
              >
                {(e) => (
                  <div className="whitespace-pre-wrap break-words border-b border-outline-variant/20 py-0.5">
                    <span style={withWeight({ color: LEVEL_TONE[e.level] ?? 'var(--color-on-surface-low)' }, 600)}>{e.level.padEnd(7)}</span>
                    <span className="text-on-surface-var"> {e.msg}</span>
                  </div>
                )}
              </WindowedList>
            )}
          </div>
        </Surface>
      </Section>
    </div>
  )
}
