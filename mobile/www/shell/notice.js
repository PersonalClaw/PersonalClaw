/**
 * The page's one classic script, for a WebView too old to run the shell. A WebView older than 61
 * skips the shell's module script, and one from 61 to 79 cannot parse it, so either way none of the
 * shell runs, `started.mjs` included, and the page's form would do nothing. The browser runs a
 * module script without `async` before `load` fires, so when the page has loaded, a root element
 * without `data-shell="parsed"` means the shell never ran: this marks it `data-shell="old"`, and
 * `shell.css` then shows the notice that says which WebView the app needs, in place of the form.
 * It also drops the notice's `hidden` itself, so the notice shows even where the stylesheet did not
 * load. No timer: a slow phone that does run the shell has set its mark before `load`.
 *
 * Plain ES5 and DOM calls every Android WebView has, so it runs on the oldest one the app can meet.
 */
window.addEventListener('load', function () {
  var root = document.documentElement
  if (root.getAttribute('data-shell') === 'parsed') return
  root.setAttribute('data-shell', 'old')
  document.getElementById('old-webview').removeAttribute('hidden')
})
