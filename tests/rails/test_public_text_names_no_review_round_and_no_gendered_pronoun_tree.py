# closest: tests/rails/test_no_emoji_in_product_text.py; not extended because it reads product strings, not comments or docs  # noqa: E501
# why: docs/architecture/testing.md#the-public-text-rail-reads-new-lines-for-pronouns
"""Comments and docs name no review round, and no line a change adds uses a gendered pronoun.

The repository is public, so its comments, docstrings, docs and the strings it shows are read by
people who were never in the room. Two kinds of words leave such a reader nothing, or worse.

- A review round's names: the round itself, its reviewers' handles and its items' ids. Each points
  at a meeting the reader never saw. The comment says what the item was instead. Held at zero in
  every comment, docstring and doc of the tree.
- A gendered pronoun for the owner, a user or anyone else. The text says they, or names no one. Each
  line a change adds or edits is read whole (its comment, its strings, any JSX text on it), against
  the base the rails job gives in ``BASE_SHA``, or else the merge base with ``origin/main``. Renames
  are found, so a moved file is not read as new. A base that cannot be found or diffed fails the
  rail: it never passes on a diff it could not read. The lines from before this rail are left to a
  sweep of their own, and once that is done this rule reads the whole tree.

Read for review names: every tracked file's comments (Python's comments and bare strings, so its
docstrings; the comments of TypeScript, JavaScript and CSS; a ``#`` comment in shell, YAML, TOML
and Nix; an HTML comment) and every line of a doc (Markdown and text). ``CHANGELOG.md`` is history
and is not read for them; a ``changelog.d`` fragment is.
"""

from __future__ import annotations

import codecs
import io
import os
import re
import subprocess
import tokenize
from collections.abc import Iterable, Iterator
from pathlib import Path

import pytest
from rails_repo import REPO

pytestmark = [pytest.mark.quick]

_DOCS = (".md", ".mdx", ".rst", ".txt")
_HASHED = (".sh", ".zsh", ".bash", ".yml", ".yaml", ".toml", ".nix")
_SLASHED = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")
_CSS = (".css", ".scss")
_HTML = (".html",)
_READ = (*_DOCS, ".py", *_SLASHED, *_CSS, *_HASHED, *_HTML)

_NOT_OURS = frozenset({"web/public/THIRD_PARTY_NOTICES.txt"})
_HISTORY = frozenset({"CHANGELOG.md"})
_FLOOR = 8000
_WORDS = tuple(
    word[::-1] for word in ("eh", "ehs", "mih", "reh", "sih", "sreh", "flesmih", "flesreh")
)
_PRONOUN = re.compile(r"\b(?:" + "|".join(_WORDS) + r")\b", re.IGNORECASE)

_REVIEW = re.compile(
    r"\bUI review\b"
    r"|\breviewer-[0-9]+\b"
    r"|\breview(?:'s)?\s+(?:item\s+|finding\s+)?F[0-9]{1,2}\b"
)

_HASH_COMMENT = re.compile(r"(?:^|\s)#(.*)$")
_HTML_COMMENT = re.compile(r"<!--(.*?)-->", re.DOTALL)
_REGEX_AFTER = set("(,=:[!&|?{};+-*%<>~^")
_REGEX_AFTER_WORDS = frozenset(
    {"return", "typeof", "case", "in", "of", "delete", "void", "throw", "new", "yield", "await"}
)
_HUNK = re.compile(r"@@ -[0-9]+(?:,[0-9]+)? \+([0-9]+)(?:,([0-9]+))? @@")


def _python(text: str) -> list[tuple[int, str]]:
    starts = (tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT)
    found: list[tuple[int, str]] = []
    previous = tokenize.NEWLINE
    bare: list[tokenize.TokenInfo] = []
    try:
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if token.type == tokenize.COMMENT:
                found.append((token.start[0], token.string[1:]))
                continue
            if token.type == tokenize.NL:
                continue
            if token.type == tokenize.STRING and (previous in starts or bare):
                bare.append(token)
            else:
                if token.type == tokenize.NEWLINE:
                    for string in bare:
                        lines = string.string.split("\n")
                        found += [(string.start[0] + n, part) for n, part in enumerate(lines)]
                bare = []
            previous = token.type
    except (tokenize.TokenError, SyntaxError):
        return list(_hashed(text))
    return found


def _hashed(text: str) -> Iterator[tuple[int, str]]:
    for number, line in enumerate(text.split("\n"), 1):
        if match := _HASH_COMMENT.search(line):
            yield number, match.group(1)


def _html(text: str) -> Iterator[tuple[int, str]]:
    for match in _HTML_COMMENT.finditer(text):
        first = text.count("\n", 0, match.start(1)) + 1
        for offset, part in enumerate(match.group(1).split("\n")):
            yield first + offset, part


def _regex_may_start(text: str, at: int, previous: str) -> bool:
    if not previous or previous in _REGEX_AFTER:
        return True
    if previous.isalnum() or previous in "_$":
        start = at
        while start and (text[start - 1].isalnum() or text[start - 1] in "_$ \t"):
            start -= 1
        return text[start:at].strip() in _REGEX_AFTER_WORDS
    return False


def _slashed(text: str, line_comments: bool = True) -> Iterator[tuple[int, str]]:
    """The comments of a TypeScript, JavaScript or CSS file, line by line.

    A string ends at its line's end, so a quote this misreads (an apostrophe in JSX text) costs at
    most the rest of that line."""
    size, at, line = len(text), 0, 1
    opened: list[str] = []
    previous = ""
    while at < size:
        char = text[at]
        if char == "\n":
            line += 1
            at += 1
            continue
        if opened and opened[-1] == "`":
            if char == "\\":
                line += text[at + 1 : at + 2] == "\n"
                at += 2
            elif char == "`":
                opened.pop()
                previous = "`"
                at += 1
            elif text.startswith("${", at):
                opened.append("${")
                previous = "{"
                at += 2
            else:
                at += 1
            continue
        if line_comments and text.startswith("//", at):
            end = text.find("\n", at)
            end = size if end < 0 else end
            yield line, text[at + 2 : end]
            at = end
            continue
        if text.startswith("/*", at):
            end = text.find("*/", at + 2)
            end = size if end < 0 else end
            for offset, part in enumerate(text[at + 2 : end].split("\n")):
                yield line + offset, part
            line += text.count("\n", at, end)
            at = end + 2
            continue
        regex = char == "/" and line_comments and _regex_may_start(text, at, previous)
        if char in "'\"" or regex:
            close = at + 1
            in_class = False
            while close < size and text[close] != "\n":
                if text[close] == "\\":
                    close += 2
                    continue
                if char == "/" and text[close] in "[]":
                    in_class = text[close] == "["
                elif text[close] == char and not in_class:
                    break
                close += 1
            previous = char
            at = close + 1 if close < size and text[close] == char else close
            continue
        if char == "`":
            opened.append("`")
        elif char == "{" and opened:
            opened.append("{")
        elif char == "}" and opened:
            opened.pop()
        if not char.isspace():
            previous = char
        at += 1


def comments(path: str, text: str) -> list[tuple[int, str]]:
    """The comments of the file at *path*, or each line of a doc, with their line numbers."""
    suffix = Path(path).suffix
    if suffix in _DOCS:
        found: Iterable[tuple[int, str]] = enumerate(text.split("\n"), 1)
    elif suffix == ".py":
        found = _python(text)
    elif suffix in _SLASHED:
        found = _slashed(text)
    elif suffix in _CSS:
        found = _slashed(text, line_comments=False)
    elif suffix in _HASHED:
        found = _hashed(text)
    elif suffix in _HTML:
        found = _html(text)
    else:
        return []
    return [(number, " ".join(part.split())) for number, part in found if part.strip()]


def review_names(path: str, text: str) -> list[str]:
    """Each review-round name in the file's comments, read across a comment's wrapped lines."""
    found: list[str] = []
    block: list[tuple[int, str]] = []
    for number, part in [*comments(path, text), (-1, "")]:
        if block and number != block[-1][0] + 1:
            joined, starts = "", []
            for at, words in block:
                starts.append((len(joined), at))
                joined += words.lstrip("*").strip() + " "
            for match in _REVIEW.finditer(joined):
                at = max(line for start, line in starts if start <= match.start())
                found.append(f"{path}:{at}: {match.group(0)}")
            block = []
        if number > 0:
            block.append((number, part))
    return found


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8"
    )


def base_commit(root: Path, given: str | None) -> str:
    """The commit a change is read against: *given* (the gate's ``BASE_SHA``), or else the merge
    base of ``HEAD`` with ``origin/main``. One that cannot be found fails, naming why."""
    if given:
        found = _git(root, "rev-parse", "--verify", "--quiet", f"{given}^{{commit}}")
        assert found.returncode == 0, (
            f"BASE_SHA {given} is not a commit in this clone (a shallow fetch?), so no change "
            "can be read against it: fetch it, or the rail cannot pass"
        )
        return found.stdout.strip()
    merged = _git(root, "merge-base", "HEAD", "origin/main")
    assert merged.returncode == 0 and merged.stdout.strip(), (
        "no BASE_SHA, and no merge base with origin/main "
        f"({merged.stderr.strip() or 'none found'}): no change can be read, so the rail cannot pass"
    )
    return merged.stdout.strip()


def _unquoted(path: str) -> str:
    if path.startswith('"') and path.endswith('"'):
        return codecs.escape_decode(path[1:-1].encode("utf-8"))[0].decode("utf-8")
    return path


def changed_lines(diff: str) -> dict[str, list[int]]:
    """Each file's added or edited lines in a ``--unified=0`` diff, by its new path."""
    found: dict[str, list[int]] = {}
    path: str | None = None
    header = False
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            header, path = True, None
        elif header and line.startswith("+++ "):
            target = _unquoted(line[4:])
            path = target[2:] if target.startswith("b/") else None
        elif line.startswith("@@ "):
            header = False
            hunk = _HUNK.match(line)
            if path is not None and hunk:
                start, count = int(hunk.group(1)), int(hunk.group(2) or 1)
                found.setdefault(path, []).extend(range(start, start + count))
    return found


def change(root: Path, base: str) -> dict[str, list[int]]:
    """The lines the working tree adds or edits against *base*, renames found."""
    shown = _git(
        root,
        "diff",
        "-M",
        "--unified=0",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        base,
        "--",
    )
    assert shown.returncode == 0, (
        f"git diff against {base[:12]} failed ({shown.stderr.strip()}): no change can be read, so "
        "the rail cannot pass"
    )
    return changed_lines(shown.stdout)


def pronoun_lines(root: Path, changed: dict[str, list[int]]) -> list[str]:
    """Each added or edited line, read whole, that names someone by a gendered pronoun."""
    found: list[str] = []
    for path, numbers in sorted(changed.items()):
        file = root / path
        if Path(path).suffix not in _READ or path in _NOT_OURS or not file.is_file():
            continue
        lines = file.read_text(encoding="utf-8", errors="replace").split("\n")
        for number in numbers:
            if number <= len(lines) and _PRONOUN.search(lines[number - 1]):
                found.append(f"{path}:{number}: {' '.join(lines[number - 1].split())[:160]}")
    return found


def _tracked(root: Path) -> list[str]:
    listed = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True, text=True
    ).stdout
    return [path for path in listed.split("\0") if path and path not in _NOT_OURS | _HISTORY]


def _texts(root: Path = REPO) -> Iterator[tuple[str, str]]:
    read = 0
    for path in _tracked(root):
        file = root / path
        if Path(path).suffix not in _READ or not file.is_file():
            continue
        read += 1
        yield path, file.read_text(encoding="utf-8", errors="replace")
    assert read >= _FLOOR, f"read {read} files, under the floor of {_FLOOR}: the walk has broken"


def test_no_comment_or_doc_names_a_review_round():
    found = [name for path, text in _texts() for name in review_names(path, text)]
    assert not found, "say what each item was, not its id in a review round:\n" + "\n".join(found)


def test_no_line_this_change_adds_names_anyone_by_a_gendered_pronoun():
    base = base_commit(REPO, os.environ.get("BASE_SHA"))
    found = pronoun_lines(REPO, change(REPO, base))
    lines = "\n".join(found)
    assert not found, f"against {base[:12]}: say they, or name no one, on each of these:\n{lines}"


def _word(index: int) -> str:
    return _WORDS[index]


_DIFF = "\n".join(
    [
        "diff --git a/docs/new.md b/docs/new.md",
        "new file mode 100644",
        "--- /dev/null",
        "+++ b/docs/new.md",
        "@@ -0,0 +1,2 @@",
        "+one",
        "+++ two, an added line that looks like a header",
        "diff --git a/src/kept.py b/src/kept.py",
        "--- a/src/kept.py",
        "+++ b/src/kept.py",
        "@@ -4 +4 @@ def f():",
        "-    old",
        "+    new",
        "@@ -9,2 +8,0 @@",
        "-gone",
        "-gone too",
        "diff --git a/docs/old.md b/docs/moved.md",
        "similarity index 100%",
        "rename from docs/old.md",
        "rename to docs/moved.md",
        "diff --git a/docs/was.md b/docs/now.md",
        "similarity index 90%",
        "rename from docs/was.md",
        "rename to docs/now.md",
        "--- a/docs/was.md",
        "+++ b/docs/now.md",
        "@@ -3 +3,2 @@",
        "-a",
        "+b",
        "+c",
        "diff --git a/docs/dropped.md b/docs/dropped.md",
        "deleted file mode 100644",
        "--- a/docs/dropped.md",
        "+++ /dev/null",
        "@@ -1 +0,0 @@",
        "-x",
        'diff --git "a/docs/caf\\303\\251.md" "b/docs/caf\\303\\251.md"',
        '--- "a/docs/caf\\303\\251.md"',
        '+++ "b/docs/caf\\303\\251.md"',
        "@@ -1 +1 @@",
        "-y",
        "+z",
    ]
)


def test_a_diff_gives_each_file_its_added_and_edited_lines_by_its_new_path():
    assert changed_lines(_DIFF) == {
        "docs/new.md": [1, 2],
        "src/kept.py": [4],
        "docs/now.md": [3, 4],
        "docs/café.md": [1],
    }


def test_only_an_added_or_edited_line_is_read_and_only_in_public_text(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text(
        f"Then {_word(1)} opens it.\nThen it opens.\nThen the hero and herPaste stay.\n",
        encoding="utf-8",
    )
    (tmp_path / "a.json").write_text(f'{{"note": "{_word(1)}"}}\n', encoding="utf-8")
    (tmp_path / "b.tsx").write_text(f"<p>Ask {_word(2)} first</p>\n", encoding="utf-8")
    changed = {"docs/a.md": [2, 3], "a.json": [1], "b.tsx": [1], "gone.md": [1]}
    assert pronoun_lines(tmp_path, changed) == [f"b.tsx:1: <p>Ask {_word(2)} first</p>"]
    first = pronoun_lines(tmp_path, {"docs/a.md": [1]})
    assert first == [f"docs/a.md:1: Then {_word(1)} opens it."]


@pytest.mark.parametrize("given", [None, "0" * 40])
def test_a_base_that_cannot_be_found_fails_and_never_passes(tmp_path, given):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    with pytest.raises(AssertionError, match="cannot pass"):
        base_commit(tmp_path, given)


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("a.py", "x = 1  # the UI review asked\n"),
        ("a.py", 'def f():\n    """As reviewer-2 said."""\n'),
        ("a.ts", "const x = 1 // the review's F3\n"),
        ("a.tsx", "/**\n * the review item F7\n */\nexport const x = 1\n"),
        ("a.tsx", "<div>{/* the UI review */}</div>\n"),
        ("a.css", "/* reviewer-1 */\na { color: red }\n"),
        ("a.md", "As the UI review found.\n"),
        ("a.yml", "on: push  # reviewer-3\n"),
        ("a.sh", "# the UI review\nexit 0\n"),
        ("a.html", "<!-- the review's F2 -->\n"),
    ],
)
def test_a_planted_review_name_is_found_in_each_kind_of_file(path, text):
    assert len(review_names(path, text)) == 1, text


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("a.py", "label = 'the UI review'\nreviewer_2 = 1  # the paste\n"),
        ("a.ts", 'const s = "reviewer-2" // the tab\n'),
        ("a.ts", "const u = 'https://x.test/a'\nconst r = /\\/\\/UI review/\n"),
        ("a.tsx", "const t = `review's F3 ${n} // UI review`\n"),
        ("a.json", '{"note": "the UI review"}\n'),
    ],
)
def test_a_review_name_outside_a_comment_or_doc_is_not_found(path, text):
    assert review_names(path, text) == [], text


def test_a_review_name_wrapped_across_comment_lines_is_found_once_at_its_first_line():
    text = "// as the UI\n// review's F3 asked\nconst x = 1\n// the review F1/F2\n"
    assert review_names("a.ts", text) == ["a.ts:1: UI review", "a.ts:4: review F1"]


def test_a_key_a_number_type_or_a_plain_review_is_not_a_review_name():
    text = "# press F12 for the tools; F32/F16 weights; a review of the plan; F2 renames\n"
    assert review_names("a.py", text) == []
