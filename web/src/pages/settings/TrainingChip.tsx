import type { TrainingSource, TrainsOnInputs } from '../../lib/api'
import { TRAINS_LABEL, trainingSentence } from '../../lib/modelTraining'
import { StatusPill } from '../../ui/StatusPill'

/** The warn chip on a model whose vendor may train on what is sent to it (`trains_on_inputs:
 *  true`), with what is known in its accessible name and title (`trainingSentence`). Nothing for a
 *  model whose vendor does not, or that nothing declares.
 *
 *  `role="img"` + `aria-label` is this repo's form for a chip whose label carries state
 *  (`OffMachineChip`), grounded on the resting tier of the rows it sits in. */
export function TrainingChip({ model, app }: { model: { trains_on_inputs?: TrainsOnInputs; trains_on_inputs_source?: TrainingSource }; app: string }) {
  if (model.trains_on_inputs !== true) return null
  const said = trainingSentence(model, app)
  return (
    <StatusPill tone="warn" groundedOn="var(--color-surface-container)"
      role="img" aria-label={`${TRAINS_LABEL} — ${said}`} title={said}>
      {TRAINS_LABEL}
    </StatusPill>
  )
}
