import type { UiDoc } from './uiDoc'

const doc: UiDoc = {
  name: 'RetryTextButton',
  keywords: ['retry', 'try again', 'failed', 'stopped', 'question', 'inline', 'button'],
  description:
    'The word "Retry" as an underlined text button, beside or under what it runs again. `InlineError` draws it in its band when it is given an `onRetry`, and the chat draws it under a last question that was stopped before any reply. It takes the ink of the text around it.',
  props: [
    { name: 'onRetry', description: 'Runs the failed read, or asks the question, again.' },
    { name: 'className', description: 'Layout only, such as a larger touch target on a narrow screen. Never a colour: the ink is that of the text around it.' },
  ],
  bestPractices: [
    { guidance: true, description: 'Use it where nothing went wrong and there is still something to run again. A failure has its own band: give `InlineError` an `onRetry` instead.' },
    { guidance: false, description: 'Do not use it for a whole page or list that failed to load. `LoadError` says what failed and carries its own button.' },
  ],
  anatomy: ['a <button type="button"> with the one word Retry, underlined with dots'],
}

export default doc
