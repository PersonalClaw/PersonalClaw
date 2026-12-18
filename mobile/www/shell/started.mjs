/**
 * The shell's first module: `boot.mjs` imports it before any other. No module of a static import
 * graph runs until the whole graph has parsed and linked, so once this one runs, the WebView has
 * accepted every line of the shell. It says so on the page's root element, `data-shell="parsed"`,
 * for `notice.js`, which reads it when the page has loaded. Under node, in the shell's own tests,
 * there is no page and it does nothing.
 */
if (typeof document !== 'undefined') document.documentElement.setAttribute('data-shell', 'parsed')
