import { Toggle } from '../../ui/Toggle'

/** The words beside a source's listing switch. They are its label: clicking them flips it. */
export const LISTS_WHAT_IT_BRINGS_IN = 'List what it brings in'

/** Whether the Library lists what a source brings in, with what its kind does unless told: off
 *  for a folder or a source an app adds (search still finds what it brought in), on for a feed or
 *  a page. The visible words label the switch, and *name* (a row's source) joins its accessible
 *  name after them. */
export function ListsItsFiles({ name, on, byDefault, onChange }: {
  name?: string; on: boolean; byDefault?: boolean; onChange: (on: boolean) => void
}) {
  const words = LISTS_WHAT_IT_BRINGS_IN
  return (
    <div className="flex flex-wrap items-center gap-s">
      <label className="inline-flex cursor-pointer items-center gap-s">
        <Toggle on={on} onChange={onChange} label={name ? `${words}: ${name}` : words} />
        <span data-type="caption" className="text-on-surface-var">{words}</span>
      </label>
      {byDefault !== undefined && (
        <span data-type="caption" className="text-on-surface-low">
          {byDefault ? 'On by default' : 'Off by default: search still finds them'}
        </span>
      )}
    </div>
  )
}
