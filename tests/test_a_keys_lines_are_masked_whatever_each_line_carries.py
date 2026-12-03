"""A private key's lines are masked when each line carries more than the line.

The block pattern reads a key whose lines are only its lines, with an indent or a diff's or a
quote's mark. A key printed with a line number on each line (``cat -n``), a file name (``grep -A``),
a time a log puts there or a ``//`` comment, or held as a list of strings, its lines joined by
``; `` or ``<br>``, kept every line after its header. So did PGP's older ``SECRET KEY BLOCK``, an
SSH2 key's four-dash lines, a PuTTY key file's private lines, and a key kept as base64 and wrapped
onto lines, whose lines after the first decode to the rest of the key. Each line's body is masked
now, and the END line once a body was; what each line carries before its body stays.

No key is written in this file. Each block is assembled when the test runs, its header split and its
body the base64 of counted bytes, so the source holds no key a scanner would report.
"""

from __future__ import annotations

import base64
import json
import time

import pytest

from personalclaw.security import (
    keep_masked_lines,
    keep_masked_spans,
    redact_credentials,
    redact_for_display,
    restore_masked_spans,
)

pytestmark = [pytest.mark.security, pytest.mark.deep]

DASHES = "-" * 5
MASK = "[REDACTED: private key]"
ENCODED = "[REDACTED: encoded credential]"


def _body(seed: int = 11, size: int = 290) -> list[str]:
    """Base64 lines of 64, as a PEM body is wrapped; 290 bytes end in a short line padded with =."""
    raw = bytes((seed * 29 + i * 13) % 256 for i in range(size))
    text = base64.b64encode(raw).decode()
    return [text[i : i + 64] for i in range(0, len(text), 64)]


def _lines(label: str = "PRIVATE KEY", body: list[str] | None = None) -> list[str]:
    return [f"{DASHES}BEGIN {label}{DASHES}", *(_body() if body is None else body), _end(label)]


def _end(label: str = "PRIVATE KEY") -> str:
    return f"{DASHES}END {label}{DASHES}"


def _gone(masked: str, body: list[str] | None = None) -> None:
    for line in _body() if body is None else body:
        assert line not in masked, (line, masked)
    assert "BEGIN" not in masked and "END " not in masked, masked


FORMS = {
    "cat -n": lambda ls: "\n".join(f"{i + 1:6}\t{line}" for i, line in enumerate(ls)),
    "grep -A": lambda ls: "\n".join(f"deploy/key.pem-{line}" for line in ls),
    "grep -n -A": lambda ls: "\n".join(f"key.pem-{i + 3}-{line}" for i, line in enumerate(ls)),
    "a log": lambda ls: "\n".join(
        f"2026-11-27T10:00:0{i % 10}Z INFO {line}" for i, line in enumerate(ls)
    ),
    "a // comment": lambda ls: "\n".join(f"// {line}" for line in ls),
    "a python list": lambda ls: repr(ls),
    "a json array": lambda ls: json.dumps(ls),
    "an indented json array": lambda ls: json.dumps(ls, indent=4),
    "joined by ; ": lambda ls: "; ".join(ls),
    "joined by <br>": lambda ls: "<br>".join(ls),
    "a table": lambda ls: "\n".join(f"| {line} |" for line in ls),
    "cat -A": lambda ls: "\n".join(f"{line}$" for line in ls),
}


@pytest.mark.parametrize("form", list(FORMS), ids=list(FORMS))
@pytest.mark.parametrize("label", ["PRIVATE KEY", "RSA PRIVATE KEY", "OPENSSH PRIVATE KEY"])
def test_each_lines_body_and_the_end_line_are_masked(form: str, label: str) -> None:
    text = FORMS[form](_lines(label))
    masked, warnings = redact_credentials(f"before\n{text}\nafter")
    _gone(masked)
    assert masked.startswith("before\n") and masked.endswith("\nafter"), masked
    assert any(label in w for w in warnings), warnings


def test_what_each_line_carries_before_its_body_stays() -> None:
    lines = _lines()
    masked, _ = redact_credentials(FORMS["cat -n"](lines))
    assert masked == "\n".join(f"{i + 1:6}\t{MASK}" for i in range(len(lines)))


def test_a_list_keeps_its_quotes_and_still_parses() -> None:
    masked, _ = redact_credentials(json.dumps({"lines": _lines(), "note": "rotated"}))
    assert json.loads(masked) == {"lines": [MASK] * len(_lines()), "note": "rotated"}


def test_a_json_escaped_cat_n_is_masked_and_still_parses() -> None:
    doc = json.dumps({"output": FORMS["cat -n"](_lines()) + "\n"})
    masked, _ = redact_credentials(doc)
    _gone(masked)
    assert json.loads(masked)["output"] == FORMS["cat -n"]([MASK] * len(_lines())) + "\n"


def test_a_cut_key_with_numbered_lines_is_masked_through_its_last_body_line() -> None:
    lines = _lines()[:-1]
    masked, _ = redact_credentials(FORMS["cat -n"](lines) + "\n     9\tDone")
    _gone(masked, _body())
    assert masked.endswith("\n     9\tDone"), masked


def test_pgps_older_secret_key_block_is_masked_whole() -> None:
    block = "\n".join(_lines("PGP SECRET KEY BLOCK", [*_body(3, 300), "=AbCd"]))
    masked, warnings = redact_credentials(f"a\n{block}\nb")
    assert masked == f"a\n{MASK}\nb"
    assert any("PGP SECRET KEY BLOCK" in w for w in warnings), warnings


@pytest.mark.parametrize("label", ["SSH2 ENCRYPTED PRIVATE KEY", "SSH2 PRIVATE KEY"])
def test_an_ssh2_key_is_masked_whole(label: str) -> None:
    body = [line[:70] for line in _body(5, 400)]
    block = "\n".join(
        [f"---- BEGIN {label} ----", 'Comment: "rsa-key-20261127"', *body, f"---- END {label} ----"]
    )
    masked, _ = redact_credentials(f"a\n{block}\nb")
    _gone(masked, body)
    assert masked == f"a\n{MASK}\nb"


def test_a_putty_key_files_private_lines_are_masked_and_its_public_lines_stay() -> None:
    public, private = _body(1, 100)[:2], _body(2, 200)
    assert len(private[-1]) < 16 or not private[-1].endswith("=")
    text = "\n".join(
        [
            "PuTTY-User-Key-File-3: ssh-ed25519",
            "Encryption: none",
            "Comment: ada@laptop",
            f"Public-Lines: {len(public)}",
            *public,
            f"Private-Lines: {len(private)}",
            *private,
            "Private-MAC: 0011223344556677",
        ]
    )
    masked, warnings = redact_credentials(text)
    for line in private:
        assert line not in masked, line
    assert all(line in masked for line in public)
    assert f"Private-Lines: {len(private)}\n{MASK}\n" in masked
    assert masked.endswith(f"{MASK}\nPrivate-MAC: 0011223344556677"), masked
    assert any("PuTTY" in w for w in warnings), warnings


@pytest.mark.parametrize("width", [64, 76])
def test_a_key_kept_as_base64_and_wrapped_onto_lines_is_masked_on_every_line(width: int) -> None:
    encoded = base64.b64encode("\n".join(_lines()).encode()).decode()
    wrapped = [encoded[i : i + width] for i in range(0, len(encoded), width)]
    masked, _ = redact_credentials("tls.key: |\n  " + "\n  ".join(wrapped) + "\nnext: 1")
    for line in wrapped:
        assert line not in masked, line
    assert masked == "tls.key: |\n  " + "\n  ".join([ENCODED] * len(wrapped)) + "\nnext: 1"


@pytest.mark.parametrize(
    "after",
    [
        "\n     2\tsee the docs for how to make one",
        "\nkey.pem-# rotated on Monday",
        "\nThen run /usr/local/bin/python3 setup.py",
        "', 'abc', 'done']",
    ],
    ids=["a numbered line of words", "a grep line of words", "a path in a sentence", "short items"],
)
def test_a_header_followed_by_words_keeps_the_words(after: str) -> None:
    """Only a line whose body ends its line is read as a key's: a word in a sentence is not."""
    text = f"x{DASHES}BEGIN PRIVATE KEY{DASHES}{after}"
    masked, _ = redact_credentials(text)
    assert masked == f"x{MASK}{after}"


def test_an_end_line_after_a_header_with_no_body_between_stays() -> None:
    text = f'HEADER = ("{DASHES}BEGIN PRIVATE KEY{DASHES}", "{_end()}")'
    masked, _ = redact_credentials(text)
    assert masked == f'HEADER = ("{MASK}", "{_end()}")'


@pytest.mark.parametrize("form", ["cat -n", "a python list", "joined by <br>"])
def test_a_second_pass_changes_nothing(form: str) -> None:
    once = redact_for_display(FORMS[form](_lines()))
    assert once.count(MASK) == len(_lines()), once
    assert redact_for_display(once) == once


@pytest.mark.parametrize("form", ["cat -n", "grep -A", "a json array"])
def test_the_masked_view_restores_every_line(form: str) -> None:
    stored = f"config:\n{FORMS[form](_lines())}\nnext line\n"
    edited = redact_for_display(stored).replace("config:", "settings:")
    _gone(edited)
    assert restore_masked_spans(edited, stored) == stored.replace("config:", "settings:")
    assert keep_masked_spans(edited, stored) == stored.replace("config:", "settings:")


def test_a_whole_file_write_keeps_each_line_on_its_unchanged_line() -> None:
    stored = f"# deploy\n{FORMS['a // comment'](_lines())}\n"
    shown = redact_for_display(stored)
    _gone(shown)
    written = keep_masked_lines(shown.replace("# deploy", "# deploy key"), stored)
    assert written == stored.replace("# deploy", "# deploy key")


def test_many_headers_each_followed_by_a_long_word_are_masked_in_bounded_time() -> None:
    """A coarse floor, not a benchmark: each header's walk tries a bounded gap, so 800 KB of
    headers each followed by a 2,000-character word that no line ends with costs well under a
    second, and every word stays."""
    unit = f"{DASHES}BEGIN PRIVATE KEY{DASHES} #" + "A" * 2000 + " x\n"
    started = time.perf_counter()
    masked, _ = redact_credentials(unit * 400)
    elapsed = time.perf_counter() - started
    assert masked == (f"{MASK} #" + "A" * 2000 + " x\n") * 400
    assert elapsed < 3.0, f"400 headers took {elapsed:.2f}s"
