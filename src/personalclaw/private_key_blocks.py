"""A private key block, found whole so it can be masked as one.

``security.redact_credentials`` masks every block this finds before its other passes run, so none
of them takes part of a key and leaves the rest; the inverses (``security._mask_pairs``) read a
masked block back by the same pattern, since its span holds line breaks, and the literal after it
is often one. Where a key's lines each carry more than the line (a line number, a file name, a
list's quotes), no block reads them, and each line's body is masked on its own after the header's.
"""

import re

#: A line break between a block's lines: LF, CRLF or a lone CR, or one a JSON string escapes, at
#: any depth of escaping (a key file inside a tool's JSON input is escaped twice).
_LINE_BREAK = r"(?:\r\n?|\n|\\++r(?:\\++n)?+|\\++n)"
#: What may begin a line after its break: its indent, an escaped tab, and the mark a quote (``>``),
#: a ``#`` comment or a diff (``-``) puts there. A diff's ``-`` is never the first dash of an END
#: line (five dashes, or an SSH2 key's four and a space), and a diff's ``+`` is a base64 character,
#: so a body line takes it.
_MARKS = r"(?:[ \t#>]|\\++t|-(?!---(?:-E| E)))*+"
#: Where two string literals in code join: a quote, space or line breaks, a ``+`` or none, a quote.
_JOINT = r"[\"']\s*+(?:\+\s*+)?+[\"']"
#: One break between a block's lines: a line break and what begins the next line, a space or tab (a
#: key pasted onto one line), or a joint between string literals.
_BREAK = rf"(?:{_LINE_BREAK}{_MARKS}|[ \t]|{_JOINT})"
#: A body character: base64, or a ``/`` a JSON writer escapes.
_BODY = r"(?:[A-Za-z0-9+/=]|\\++/)"
#: A body line: 16 or more body characters, so a shorter word is never read as one.
_LINE = rf"{_BODY}{{16,}}+"
#: A last line base64 pads with ``=``, of any length.
_PAD = r"(?:[A-Za-z0-9+/]|\\++/){0,14}+={1,2}+"
#: An OpenPGP key's checksum line, between its body and its END line.
_CRC = rf"{_BREAK}++=[A-Za-z0-9+/]{{4}}"
#: A header before the body: a legacy key's ``Proc-Type`` and ``DEK-Info``, or an OpenPGP key's
#: ``Version`` and ``Comment``. On a line of its own its value runs to the end of the line. On a key
#: run onto one line it runs across spaces up to the next header's name, a run of 16 body characters
#: (the body) or five dashes (the END line), so the text after the block stays.
_NAME = r"[A-Z][A-Za-z-]*+"
_VALUE = rf"[^\s\\]++(?:[ \t]++(?!{_NAME}: |{_BODY}{{16}}|-----)[^\s\\]++)*+"
_HEADER = (
    rf"(?:(?:[ \t]*+(?:{_LINE_BREAK}{_MARKS}|{_JOINT}))++{_NAME}: [^\r\n\\]*+"
    rf"|[ \t]++{_NAME}: {_VALUE})"
)

#: Where a block's END line is next: five dashes, or an SSH2 key's four and a space.
_END_AHEAD = r"(?:-----|---- )END "

#: A block's first line: PEM's and OpenPGP's five dashes, or an SSH2 key's four and a space (RFC
#: 4716, as ssh.com's tools and PuTTY export one). ``label`` or ``ssh2`` names it, and its END line
#: names the same.
_BEGIN = (
    r"(?:-----BEGIN (?P<label>(?:[A-Z0-9]+ )?PRIVATE KEY(?: BLOCK)?|PGP SECRET KEY BLOCK)-----"
    r"|---- BEGIN (?P<ssh2>SSH2 (?:ENCRYPTED )?PRIVATE KEY) ----)"
)
_END = r"(?:-----END (?P=label)-----|---- END (?P=ssh2) ----)"

#: A whole private key block, header to END line, whatever its label: RSA, DSA, EC and OPENSSH,
#: PKCS#8's bare ``PRIVATE KEY`` and ``ENCRYPTED PRIVATE KEY``, OpenPGP's ``PGP PRIVATE KEY BLOCK``
#: and the older ``PGP SECRET KEY BLOCK``, and an SSH2 key. The header words alone were all the mask
#: took, which left the key itself, its base64 body, in the text; and a decoded body holds no
#: pattern, so the base64 pass could not take it either.
#:
#: Its lines break as :data:`_BREAK` reads them. Headers count only where a body line follows them,
#: so a header line with no key after it, a key cut right after it, keeps the lines that follow.
#: The body runs on past a padded line when another body line follows, as a diff of a replaced key
#: shows the old body and then the new one. With no END line, a key cut short, the block runs
#: through its last body line, or its last line padded with ``=``; a shorter line is taken only
#: before the END line. ``end`` is the END line, when the block has one. Every repeat after the
#: header line is possessive, and no part can take what begins the next, so the scan stays linear
#: in the length of the text and its memory does not grow with it.
_BLOCK = (
    _BEGIN
    + rf"(?:{_HEADER}*+{_BREAK}*+{_LINE}(?:{_BREAK}++(?:{_LINE}|{_PAD}(?={_BREAK}++{_LINE})))*+)?+"
    rf"(?:{_BREAK}++(?:{_BODY}{{1,15}}+(?=(?:{_CRC})?+{_BREAK}*+\+?+{_END_AHEAD})|{_PAD}))?+"
    rf"(?:{_CRC}(?={_BREAK}*+\+?+{_END_AHEAD}))?+"
    rf"(?P<end>{_BREAK}*+\+?+{_END})?+"
)
BLOCK_RE = re.compile(_BLOCK)

#: A step to a key's next line where each line carries more than the line, so no block reads them:
#: a line number (``cat -n``), a file name (``grep -A``), a time a log puts there, a ``//``
#: comment, or the quotes and commas of a list of strings, its lines joined by ``; `` or ``<br>``.
#: From the end of the last line taken, the gap is what closes that line (eight characters at most),
#: one line break or none, and what begins the next (48 at most); then the next line's body or the
#: END line. The gap never crosses five dashes, or four and a space, so it never runs into another
#: block's lines.
_GAP_CHAR = r"(?:(?!-----|---- )[^\r\n])"
_GAP = rf"{_GAP_CHAR}{{0,8}}?(?:{_LINE_BREAK})?{_GAP_CHAR}{{0,48}}?"
#: A line's body: base64 that only a closing quote, comma or bracket, a ``;``, the ``<`` of a
#: ``<br>``, a table's ``|``, an escaped line break or quote, the ``$`` ``cat -A`` ends a line
#: with, or its line's end follows, so a word in a sentence, or a line number before an escaped
#: tab, is never read as one. It starts where no body character comes before it, or right after an
#: escaped tab or line break, and never with ``=``. It is 16 or more characters, or padded with
#: ``=``, or the last line before the END line, which is four characters or more, as base64 is
#: written in fours.
_RUN_START = r"(?:(?<![A-Za-z0-9+/=\\])|(?<=\\[tnr]))"
_RUN_CHAR = r"(?:[A-Za-z0-9+/]|\\++/)"
_RUN_ENDS = r"(?=[ \t]*+(?:[\r\n'\"`;,<|)\]]|\\++[nr\"']|\$?+\Z|\$(?=[\r\n])))"
#: An END line, after a gap that stops at its dashes; ``grep -A`` puts a ``-`` of its own before it.
_END_LINE = r"(?:-?-----|---- )END [A-Z0-9 ]{3,40}?(?:-----| ----)"
_RUN = (
    rf"{_RUN_START}(?P<run>{_RUN_CHAR}{{16,}}+={{0,2}}+|{_RUN_CHAR}++={{1,2}}+"
    rf"|{_RUN_CHAR}{{4,15}}+(?={_RUN_ENDS}{_GAP}{_END_LINE})){_RUN_ENDS}"
)
_STEP_RE = re.compile(rf"{_GAP}(?:{_RUN}|(?P<end>{_END_LINE}))")
#: A PuTTY key's private line: a body of any length.
_PRIVATE_LINE_RE = re.compile(rf"{_GAP}{_RUN_START}(?P<run>{_RUN_CHAR}++={{0,2}}+){_RUN_ENDS}")

#: A PuTTY key file's private part: ``Private-Lines: N``, then N lines of base64, the last as short
#: as it falls. The line stays, and each of the N is masked.
_PPK = r"(?P<ppk>Private-Lines: (?P<count>[0-9]{1,4}))"

_START_RE = re.compile(rf"{_BLOCK}|{_PPK}")

#: What stands for a whole block. A kind of its own, so the inverses know which masks to read back
#: by :data:`BLOCK_RE`.
TAG = "[REDACTED: private key]"

#: A key's header words where no whole block is left to mask: a key named in text, or one a base64
#: chunk holds once it is decoded. ``URL_HEADER`` is the same in a URL's query, its spaces as they
#: are, ``+`` or ``%20``.
HEADER_WORDS = (
    r"BEGIN[\s](?:(?:(?:RSA|DSA|EC|OPENSSH|ENCRYPTED|PGP)[\s])?PRIVATE|PGP[\s]SECRET"
    r"|SSH2[\s](?:ENCRYPTED[\s])?PRIVATE)[\s]KEY"
)
_URL_SPACE = r"(?:[\s+%]|%20)"
URL_HEADER = (
    rf"BEGIN{_URL_SPACE}(?:(?:(?:RSA|DSA|EC|OPENSSH|ENCRYPTED|PGP){_URL_SPACE})?PRIVATE"
    rf"|PGP{_URL_SPACE}SECRET|SSH2{_URL_SPACE}(?:ENCRYPTED{_URL_SPACE})?PRIVATE){_URL_SPACE}KEY"
)


def _walk(text: str, pos: int, *, body: bool, count: int = 0) -> tuple[list[tuple[int, int]], int]:
    """The spans of a key's lines after *pos* that each carry more than the line (:data:`_STEP_RE`),
    and where the walk stopped. The END line is taken once a body was (*body*: the block before
    the walk took one). With *count*, a PuTTY key's private lines: that many bodies of any length
    (:data:`_PRIVATE_LINE_RE`), and no END line."""
    spans: list[tuple[int, int]] = []
    step = _PRIVATE_LINE_RE if count else _STEP_RE
    while not count or len(spans) < count:
        m = step.match(text, pos)
        if m is None:
            break
        if m.group("run") is None:
            if body:
                spans.append(m.span("end"))
                pos = m.end()
            break
        spans.append(m.span("run"))
        pos = m.end()
        body = True
    return spans, pos


def following_lines(text: str, pos: int) -> list[str]:
    """The lines of a key after *pos* that :func:`redact` masks one by one, as *text* has them.
    For a key kept as base64 and wrapped onto lines, whose first line, decoded, shows the key's
    header: the lines after it are the rest of the same key."""
    spans, _ = _walk(text, pos, body=True)
    return [text[start:end] for start, end in spans]


def redact(text: str) -> tuple[str, list[str]]:
    """*text* with each whole private key block replaced by :data:`TAG`, and a warning for each.
    Where a block has no END line, the lines after it that each carry more than the line
    (:func:`_walk`) have each body masked by a :data:`TAG` of its own, and so do a PuTTY key's
    private lines."""
    warnings: list[str] = []
    out: list[str] = []
    pos = 0
    while (m := _START_RE.search(text, pos)) is not None:
        out.append(text[pos : m.start()])
        if m.group("ppk") is not None:
            out.append(m.group())
            spans, end = _walk(text, m.end(), body=True, count=int(m.group("count")))
            if spans:
                warnings.append("Redacted a private key block (PuTTY)")
        else:
            label = m.group("label") or m.group("ssh2")
            warnings.append(f"Redacted a private key block ({label})")
            out.append(TAG)
            spans, end = [], m.end()
            if m.group("end") is None:
                # The header line is the first line's five dashes and label, either kind.
                header_end = m.end("label" if m.group("label") else "ssh2") + 5
                spans, end = _walk(text, m.end(), body=m.end() > header_end)
        cursor = m.end()
        for start, stop in spans:
            out += [text[cursor:start], TAG]
            cursor = stop
        out.append(text[cursor:end])
        pos = end
    out.append(text[pos:])
    return "".join(out), warnings


def masked_span_end(mask: str, stored: str, pos: int, following: str) -> int:
    """Where the span that *mask*, at *pos* of a masked text, stands for ends in *stored*: up to
    where the masked text's next literal, *following*, resumes, or the end of *stored* when there is
    none (``security._mask_pairs``). A block spans lines, so that literal (often one line break) can
    occur inside it: a :data:`TAG` is read by :data:`BLOCK_RE` where a block starts at *pos* and
    *following* resumes right after it. ``-1`` when *following* is nowhere after *pos*."""
    block = BLOCK_RE.match(stored, pos) if mask == TAG else None
    if block is not None and stored.startswith(following, block.end()):
        return block.end()
    return stored.find(following, pos) if following else len(stored)
