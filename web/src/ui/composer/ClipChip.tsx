import { Button } from '../Button'

/** The dictated clip beside the mic button: being transcribed (Cancel), or kept after it did not
 *  become text (Retry, Discard). Why it did not is said where the composer says every failure; this
 *  says only what the owner can do with the clip. */
export function ClipChip({ held, onCancel, onRetry, onDiscard }: {
  /** Kept after a cancel, a refusal or a deadline; otherwise it is being transcribed. */
  held: boolean
  onCancel: () => void
  onRetry: () => void
  onDiscard: () => void
}) {
  return (
    <span role="status" data-clip={held ? 'held' : 'transcribing'} data-type="label-s"
      className="inline-flex shrink-0 items-center gap-xs text-on-surface-low">
      {held ? 'Recording kept' : 'Transcribing'}
      {held ? (
        <>
          <Button size="xs" variant="ghost-accent" onClick={onRetry}>Retry</Button>
          <Button size="xs" variant="ghost" onClick={onDiscard}>Discard</Button>
        </>
      ) : (
        <Button size="xs" variant="ghost" onClick={onCancel}>Cancel</Button>
      )}
    </span>
  )
}
