import { api, type Loop } from '../../lib/api'
import { reportingWrite } from '../../app/reportingWrite'

/** The composer address that brings back what was typed for *loop*: its kind, task, project,
 *  Mode, what it runs on, and (for a Code loop on an existing codebase) the codebase — as the project's codebase
 *  (`ws`) when it has a project, else as the path typed for it (`codebase`). `LoopSection` reads
 *  each param back into `LoopComposer`. A fresh-start Code loop's workspace is one the loop made
 *  for itself, so it is not offered back as an existing codebase. */
export function composerRouteFor(loop: Loop): string {
  const q = new URLSearchParams({ kind: loop.kind, task: loop.task })
  if (loop.project_id) q.set('project', loop.project_id)
  // The loop's Mode comes back by this tab's own hand, never by a word in the address: a link
  // anyone can write must not pick a standing grant for her (`carriedMode`).
  q.set('carry', carryMode(loop.attended !== false))
  if (loop.provider) {
    q.set('runtime', loop.provider)
    if (loop.provider_agent) q.set('runtime_agent', loop.provider_agent)
  }
  const brownfield = (loop.kind_config || {}).project_kind === 'brownfield'
  if (loop.kind === 'code' && brownfield && loop.workspace_dir) {
    q.set(loop.project_id ? 'ws' : 'codebase', loop.workspace_dir)
  }
  return `loop?${q.toString()}`
}

const CARRY_PREFIX = 'pc.loop-edit-mode:'

/** Keep *attended*, the Mode of a loop being edited, for the composer this tab opens next, under
 *  a name of its own; the name goes in the composer's address. */
function carryMode(attended: boolean): string {
  const name = typeof crypto !== 'undefined' && 'randomUUID' in crypto
    ? crypto.randomUUID()
    : `${Date.now().toString(36)}${Math.random().toString(36).slice(2)}`
  try { sessionStorage.setItem(CARRY_PREFIX + name, attended ? 'attended' : 'unattended') } catch { /* no storage: it opens Attended */ }
  return name
}

/** The Mode this tab kept under *name* for the composer (`carryMode`), or `null` when it kept
 *  none: a name from anywhere else, or a tab without storage. */
export function carriedMode(name: string | undefined): boolean | null {
  if (!name) return null
  try {
    const kept = sessionStorage.getItem(CARRY_PREFIX + name)
    return kept === 'attended' ? true : kept === 'unattended' ? false : null
  } catch { return null }
}

/** "Cancel and edit the task" on a planning walkthrough: the draft goes — which stops its
 *  planner — and the composer opens with what was typed for it. Resolves to the address to go
 *  to, or null when the cancel did not go through (the failure is reported; the walkthrough
 *  stays, since leaving would hide a planner that is still drafting). */
export async function cancelPlanningToEdit(id: string): Promise<string | null> {
  let loop: Loop | null = null
  try { loop = await api.uLoop(id) } catch (e) {
    // Already gone: nothing is planning, and nothing is left to bring back.
    if ((e as { status?: number })?.status === 404) return 'loop'
  }
  if (!(await reportingWrite('cancel this plan', () => api.deleteULoop(id)))) return null
  return loop ? composerRouteFor(loop) : 'loop'
}
