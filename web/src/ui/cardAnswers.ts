/** A card of a list (Needs you's): its text, and its answers at its right edge while the list is
 *  48rem wide or more (`@3xl`; the list pane is the container), under its text below that, as
 *  beside an open panel. The text's box takes the rest: `flex min-w-0 flex-1 flex-col`. */

/** The row that holds a card's text and its answers. Add it to a `flex flex-col` box. */
export const TEXT_BESIDE_ANSWERS = '@3xl:flex-row @3xl:items-start @3xl:gap-m'

/** A card's answers, at the right edge where the text sits beside them. */
export const ANSWERS_AT_THE_EDGE = '@3xl:ml-auto @3xl:shrink-0'
