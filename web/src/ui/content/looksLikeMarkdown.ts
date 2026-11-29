/** Fail-soft sniff: does this body read as MARKDOWN rather than the editorial HTML
 *  a `kind=document` artifact is meant to hold? Agents sometimes save prose as
 *  kind=document with a markdown body — its full view (`DocumentPreview`) and its card
 *  (`ArtifactFace`) would then show '#'/'**' literally. True only when there are markdown
 *  structural markers AND no real HTML block tags (so genuine editorial HTML is never
 *  misrouted). Conservative by design. */
export function looksLikeMarkdown(content: string): boolean {
  const s = content.trim()
  if (!s) return false
  // A real HTML BLOCK/structural tag → treat as the intended editorial HTML document.
  // Only block-level tags gate here: genuine editorial HTML always has block structure,
  // while INLINE tags (<a>, <br>, <strong>, <em>, <img>, <hr>) legitimately appear inside
  // markdown prose — gating on them would leave a mostly-markdown doc with one stray link
  // rendering as literal source. (Markdown shows embedded HTML as text, bar attribute-free
  // formatting tags, so a stray inline tag is safe there either way.)
  if (/<(h[1-6]|p|div|section|article|main|header|footer|nav|aside|ul|ol|li|table|thead|tbody|tr|td|th|blockquote|pre|figure)\b[^>]*>/i.test(s)) {
    return false
  }
  // Markdown structural markers: ATX heading, bold/italic, fenced code, table row,
  // list bullet, blockquote, or a markdown link.
  const markers = [
    /^#{1,6}\s+\S/m,          // # heading
    /\*\*[^*\n]+\*\*/,        // **bold**
    /^```/m,                  // fenced code
    /^\s*\|.+\|\s*$/m,        // | table | row |
    /^\s*[-*+]\s+\S/m,        // - list item
    /^\s*>\s+\S/m,            // > blockquote
    /\[[^\]]+\]\([^)]+\)/,    // [text](url)
  ]
  return markers.some((re) => re.test(s))
}
