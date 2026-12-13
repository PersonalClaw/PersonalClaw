import type { WorkflowSurfacingFinding, WorkflowSurfacingRow } from '../../lib/api'
import { cadenceLabel, freshnessLook, modeLook, packChips } from './surfacingMeta'

/** What the Workflows list knows of a definition beyond its own page, in its side panel: what is
 *  wrong with it (every finding, the row shows the first), how fresh it is against its cadence, how
 *  it surfaces, and its packs. Nothing when the surfacing read has no row for it and no finding. */
export function WorkflowDefFacts({ row, findings }: {
  row?: WorkflowSurfacingRow
  findings: readonly WorkflowSurfacingFinding[]
}) {
  if (!row && findings.length === 0) return null
  const fresh = row && row.cadence_days > 0 ? freshnessLook(row.freshness) : null
  // The surfacing mode is always shown, INCLUDING `off`: "this never surfaces" is the fact a user
  // most often wants to check, and hiding it would make an off def look like one not yet read.
  const mode = row ? modeLook(row.surface_mode) : null
  const cadence = row ? cadenceLabel(row) : ''
  return (
    <div data-def-facts="" className="flex flex-col gap-xs">
      {findings.map((f) => (
        <p key={`${f.code}:${f.detail}`} data-type="body-s" className="text-warning">{f.detail}</p>
      ))}
      {row && (
        <p data-type="caption" className="flex flex-wrap items-center gap-x-m gap-y-xs text-on-surface-low">
          {/* Freshness only when the def declares a cadence: a band for an untracked def would
              imply a schedule it does not have. */}
          {fresh && <span className={`flex items-center gap-xs ${fresh.tone}`} title={fresh.hint}><fresh.icon size={12} aria-hidden="true" /> {fresh.label}</span>}
          {mode && <span className={`flex items-center gap-xs ${mode.tone}`} title={mode.hint}><mode.icon size={12} aria-hidden="true" /> {mode.label}</span>}
          {cadence && <span>{cadence}</span>}
          {packChips(row).map((pack) => <span key={pack} title={`Pack: ${pack}`}>{pack}</span>)}
        </p>
      )}
    </div>
  )
}
