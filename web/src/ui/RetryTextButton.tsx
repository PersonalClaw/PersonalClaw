import { cx } from './cx'

/** "Retry", as underlined text beside or under what it runs again: {@link InlineError}'s band offers
 *  it beside a failure, and the chat under a question that got no reply. One button, so both look and
 *  read the same. It takes the ink around it: the band's in a band, the page's outside one. */
export function RetryTextButton({ onRetry, className }: {
  /** Runs it again. */
  onRetry: () => void
  /** Layout only, e.g. `TOUCH_TARGET` where a thumb has to find it. */
  className?: string
}) {
  return (
    <button type="button" onClick={onRetry}
      className={cx('shrink-0 rounded-md px-1.5 py-0.5 underline decoration-dotted underline-offset-2 hover:opacity-70', className)}>
      Retry
    </button>
  )
}
