"""A password where the name-and-value mask did not read one: a short value, or one set by a space.

``security.redact_credentials`` masks ``password = value`` by its name, and reads a value of eight
or more characters, so a shorter one (``password: admin``, ``DB_PASSWORD=s3cret``) stayed. A value
set by a space stayed too, as a ``.netrc`` line, a command's flag, an SQL statement or a server's
config writes one: ``login ada password s3cret``, ``--password s3cret``, ``WITH PASSWORD 's3cret'``,
``requirepass s3cret``. :data:`SHORT_VALUE` is what the name passes read as a short value, and
:func:`redact` masks a value set by a space, keeping its name.
"""

import re

#: A password's names. ``security`` reads ``pwd=`` by rules of its own, since ``PWD`` is also the
#: shell's folder.
NAMES = r"password|passwd|passphrase"

#: A short value that is no password: a type a signature names, a null, a flag's word, or a word
#: that says the value is missing or hidden. Only the whole value counts, so ``none1`` is masked.
_NOT_A_VALUE = (
    r"none|null|nil|true|false|yes|no|on|off|str|string|bytes|int|bool|any|text"
    r"|empty|unset|blank|hidden|masked|required|optional|undefined|unknown|tbd|todo|n/a"
)
#: What ends a value written without quotes: whitespace, a quote, ``,`` or ``;``, a closing
#: bracket, or a backslash that escapes one of them, as in JSON-escaped text.
_STOPS = r"'\"`,;)\]}"
#: One character of such a value, read the way ``security._escaped_run_unit`` reads one: a
#: backslash goes with the character it escapes, and the value ends before one that escapes a stop,
#: or an escaped line break or tab, which is whitespace in a JSON string.
_UNIT = rf"(?:[^\s{_STOPS}\\]|\\[^\s{_STOPS}nrt]|\\(?=\s|\Z))"
#: Before a value: none of :data:`_NOT_A_VALUE` as the whole value, and no placeholder or reference
#: in its place: ``***``, ``...``, ``<password>``, ``{password}``, ``%s``, ``[...]``, ``(none)``,
#: ``?``, ``@pw`` and ``:pw`` (SQL's parameters), ``$PW``, ``${PW}`` or ``$(cmd)``, and the
#: second ``=`` of a comparison (``password == x``).
GUARD = rf"(?!(?i:{_NOT_A_VALUE})(?!{_UNIT}))" r"(?![*.<{%\[(?@=]|\$[A-Za-z_{(]|:[A-Za-z_])"
#: A value of one to seven characters after a password's name and its ``:`` or ``=``, as the name
#: passes read one after :data:`GUARD`; a longer value is theirs as it always was.
SHORT_VALUE = rf"{GUARD}{_UNIT}{{1,7}}+(?!{_UNIT})"

_PW = rf"(?i:{NAMES})"
#: One word in quotes, at any depth of escaping, as ``quoted_credentials`` reads one.
_QUOTED = (
    r"(?P<quote>\\*+[\"'`])(?!\[REDACTED:)"
    + GUARD
    + r"(?P<qvalue>(?:[^\s\\\"'`]|\\++[^\s\\\"'`])++)(?P=quote)"
)
#: A value written without quotes: never a mask, never a flag after it.
_BARE = rf"(?!\[REDACTED:){GUARD}(?!-)(?P<value>{_UNIT}++)"

#: A password's name, whitespace, and a value in quotes: a flag's (``--password "s3cret"``), SQL's
#: (``WITH PASSWORD 's3cret'``, ``IDENTIFIED BY 's3cret'``), or one said (``password is "s3cret"``).
_QUOTED_RE = re.compile(
    rf"(?<![A-Za-z])(?:{_PW}|(?i:identified)[ \t]++(?i:by))[ \t]++(?:(?i:is|was)[ \t]++)?" + _QUOTED
)
#: A password's name, whitespace, and a value without quotes, where the name is:
#: - a command's flag, ``--password s3cret`` or ``--db-password s3cret``;
#: - a ``.netrc`` line's, after its login: ``machine host login ada password s3cret``;
#: - the first word of a line that holds nothing else but the value, in lower case, as a
#:   ``.netrc`` entry over lines and a server's config write it (``requirepass`` and
#:   ``masterauth`` are Redis's);
#: - a sentence's, ``my password is s3cret``: :func:`redact` masks it only when it holds a
#:   character that is no letter, so ``the password is incorrect`` stays.
_BARE_RE = re.compile(
    rf"(?P<name>(?P<flag>(?<![\w-])--?(?:[A-Za-z0-9]+[-_])*+{_PW}(?![\w-]))"
    r"|(?<![\w-])login[ \t]++\S++[ \t]++password"
    r"|(?P<line>(?:^|(?<=[\r\n]))[ \t]*+(?:password|passwd|passphrase|requirepass|masterauth))"
    rf"|(?P<said>(?<![A-Za-z]){_PW}[ \t]++(?i:is|was)(?:[ \t]*+:)?+))"
    rf"[ \t]++{_BARE}"
    r"(?(line)(?=[ \t]*+(?:\r?\n|\r|\Z)))"
)

#: The mask, the same as for every other credential's value.
TAG = "[REDACTED: credential]"
_TRAILING = ".:!?"


def redact(text: str) -> tuple[str, list[str]]:
    """*text* with each password set by a space replaced by :data:`TAG`, its name, quotes and the
    end of its sentence kept, and a warning for each that names no part of the value."""
    warnings: list[str] = []

    def _quoted(m: "re.Match[str]") -> str:
        warnings.append("Redacted a password")
        return m.group()[: m.start("qvalue") - m.start()] + TAG + m.group("quote")

    def _bare(m: "re.Match[str]") -> str:
        value = m.group("value")
        kept = value.rstrip(_TRAILING)
        if not kept or (m.group("said") is not None and kept.isalpha()):
            return m.group()
        warnings.append("Redacted a password")
        return m.group()[: m.start("value") - m.start()] + TAG + value[len(kept) :]

    text = _QUOTED_RE.sub(_quoted, text)
    return _BARE_RE.sub(_bare, text), warnings
