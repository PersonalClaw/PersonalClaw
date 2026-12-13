import type { UiDoc } from './uiDoc'

// Doc object for ListBesideDetail, the app's list page: a list, and the selected item's detail in
// a panel beside it.
const doc: UiDoc = {
  name: 'ListBesideDetail',
  keywords: ['list', 'detail', 'panel', 'side', 'beside', 'split', 'resize', 'splitter', 'slide', 'master-detail'],
  description:
    "A list page: its header, its list, and the selected item's detail in a panel beside the list. With nothing selected the list takes the whole width. From 840 px of the page's own room a selection slides a panel out from the right edge and the list takes the rest; closing it slides it back. Picking another row changes the panel's body only. The panel's left edge is a splitter (drag, arrow keys in 16 px steps or 48 with Shift, Home and End, a double click for the default 480 px), and each page keeps its own width. The width is kept per device, on purpose: it lives in this browser's storage, so the desktop app and a browser, which are different origins, and two screens of different sizes, each keep their own; it is a layout preference that is regenerated at the default where none is kept. Below 840 px the detail shows in place of the list, with Back. Reduced motion opens and closes the panel at once.",
  props: [
    { name: 'header', description: "The page's header: its title and every control of the page, the one that adds last. No bar sits under it." },
    { name: 'detail', description: "The selected item's detail, or null. The page keeps the selection in its address (`?open=`)." },
    { name: 'noun', description: 'What the list holds, plural ("agents"), which names Back to the list.' },
    { name: 'panelKey', description: "The page whose panel width this is (`needs-you`, `agents`). Each page keeps its own width, in this device's storage under `list-panel-<panelKey>-w`." },
    { name: 'children', description: 'The list. Its pane is a `@container`, so a grid in it asks its own width, not the window.' },
    { name: 'headingScrolls', description: "The detail's heading is the first thing in the panel's scroller, wrapping in full, rather than a line of the fixed header." },
    { name: 'compactTargets', description: 'Back, Expand and Close each show their themed tip, not a native title. (Below 1024 px every icon button is a 44 px target.)' },
    { name: 'focusOnOpen', description: "An open takes the focus to the heading at every width; a detail that follows the list's selection does not." },
    { name: 'edgeFade', description: 'Both scrollers fade at a cut edge (`ScrollFade`).' },
    { name: 'decideBar', description: "The panel's scroller is a size container, so a body's decide bar sticks to its foot only while the panel is tall enough." },
    { name: 'bodyFills', description: "The detail's body fills the panel under its header and scrolls itself (a file's editor), rather than sitting padded in the panel's scroller." },
    { name: 'expandable', description: "The panel offers Expand, which gives it the page's whole room with the list mounted under it; Collapse or Escape takes it back beside the list." },
  ],
  bestPractices: [
    { guidance: true, description: 'Give every page its own panelKey, so a width chosen for one page never moves another.' },
    { guidance: true, description: "Keep the selection in the page's address (`?open=`): a reload, Back and a copied link then open the same detail, drawn open with no slide." },
    { guidance: true, description: 'Opt into expandable where the detail is worth reading at full width (a file, an artifact).' },
    { guidance: false, description: "Do not give the list a width of its own: the panel owns its width and the list takes the rest, so rows never squeeze." },
    { guidance: false, description: 'Do not put a bar of controls between the header and the list; the list\'s search, filter and actions go in the header.' },
  ],
  anatomy: ['header', 'list (a @container, flex-1)', 'panel frame (takes its width at once; its body slides in by a transform, so the list lays out once, not per frame)', 'splitter on the panel\'s left edge (24 px band)', 'detail pane (header with Back or Expand and Close; scrolling body)'],
}

export default doc
