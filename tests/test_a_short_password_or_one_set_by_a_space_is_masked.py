"""A password's value is masked when it is short, and when a space sets it.

The mask read a ``password = value`` credential by its name and took a value of eight or more
characters, so a shorter password (``password: admin``, ``DB_PASSWORD=s3cret``,
``"password": "hunter2"``) stayed. A password set by a space stayed too: a ``.netrc`` line, a
command's flag, an SQL statement, a server's config line, and one said in a sentence. Each is masked
now, keeping its name. A type, a null or a placeholder after the name is no password and stays, and
so do words after the name that set nothing.
"""

from __future__ import annotations

import json

import pytest

from personalclaw.security import (
    keep_masked_lines,
    keep_masked_spans,
    masked_edit,
    redact_credentials,
    redact_for_display,
    restore_masked_spans,
)

pytestmark = [pytest.mark.security, pytest.mark.quick]

MASK = "[REDACTED: credential]"


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        ("password: admin", MASK),
        ("password=s3cret", MASK),
        ("DB_PASSWORD=s3cret", f"DB_{MASK}"),
        ("passwd = qwerty", MASK),
        ("passphrase: x7", MASK),
        ("PGPASSWORD=pg1 psql", f"PG{MASK} psql"),
        ("connect(user='ada', password=pw)", f"connect(user='ada', {MASK})"),
        ("Server=db;Pwd=s3cret;Database=app", f"Server=db;{MASK};Database=app"),
        ("MYSQL_PWD=root1 mysql", f"MYSQL_{MASK} mysql"),
        ("password: a", MASK),
        # The rows that pinned these unmasked moved to api_key, whose floor of eight stands.
        ("password:=1234567", MASK),
        ('password=abcdefg" now', f'{MASK}" now'),
        ("password=hunter2", MASK),
    ],
    ids=[
        "yaml",
        "an env line",
        "a name that ends in it",
        "passwd",
        "passphrase",
        "an env prefix",
        "code",
        "a connection string's pwd",
        "pwd at the end of a name",
        "one character",
        "seven characters after :=",
        "seven characters before a plain quote",
        "the old vacuity floor's sample",
    ],
)
def test_a_short_value_after_a_passwords_name_is_masked(text: str, masked: str) -> None:
    assert redact_credentials(text)[0] == masked


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        ('{"password": "hunter2"}', f'{{"password": "{MASK}"}}'),
        ("password: 'admin'", f"password: '{MASK}'"),
        ('DB_PASSWORD="s3cret"', f'DB_PASSWORD="{MASK}"'),
        ('{"passphrase": "x7"}', f'{{"passphrase": "{MASK}"}}'),
    ],
    ids=["json", "yaml in quotes", "an env file", "passphrase"],
)
def test_a_short_value_in_quotes_is_masked_by_its_name(text: str, masked: str) -> None:
    assert redact_credentials(text)[0] == masked


def test_a_long_passphrase_is_masked_by_its_name() -> None:
    assert redact_credentials("passphrase=correct-horse-battery")[0] == MASK
    assert redact_credentials('{"passphrase": "correct-horse"}')[0] == f'{{"passphrase": "{MASK}"}}'


@pytest.mark.parametrize(
    "text",
    [
        "def login(user: str, password: str) -> None:",
        "password=None",
        "password: null",
        "password: true",
        "password: string;",
        "password: ***",
        "password=...",
        "password=<pw>",
        "password: {pw}",
        "password=%s",
        "password=$PW",
        "password=${PW}",
        "password=$(cat pw.txt)",
        "password = ?",
        "password = :pw",
        "password=@pw",
        "if password == pw:",
        "password: unset",
        '{"password": "null"}',
        "PWD=.",
    ],
    ids=[
        "a type",
        "None",
        "null",
        "a flag's word",
        "a typescript type",
        "stars",
        "dots",
        "a placeholder",
        "a template",
        "a format",
        "a variable",
        "a braced variable",
        "a command",
        "an sql parameter",
        "a named sql parameter",
        "an sql variable",
        "a comparison",
        "a word that says it is missing",
        "null in quotes",
        "the shell's folder",
    ],
)
def test_a_type_a_null_or_a_placeholder_after_the_name_stays(text: str) -> None:
    assert redact_credentials(text) == (text, [])


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        ("mysqladmin --password s3cret status", f"mysqladmin --password {MASK} status"),
        ("cli --db-password hunter2 --verbose", f"cli --db-password {MASK} --verbose"),
        ("tool -password x7", f"tool -password {MASK}"),
        ('cli --password "s3cret" go', f'cli --password "{MASK}" go'),
        (
            "machine example.com login ada password s3cret",
            f"machine example.com login ada password {MASK}",
        ),
        (
            "machine example.com\n  login ada\n  password foobared\n",
            f"machine example.com\n  login ada\n  password {MASK}\n",
        ),
        ("requirepass foobared\nport 6379", f"requirepass {MASK}\nport 6379"),
        ("masterauth foobared", f"masterauth {MASK}"),
        (
            "CREATE USER ada WITH PASSWORD 's3cret';",
            f"CREATE USER ada WITH PASSWORD '{MASK}';",
        ),
        ("ALTER USER 'ada' IDENTIFIED BY 'hunter2';", f"ALTER USER 'ada' IDENTIFIED BY '{MASK}';"),
        ('the password is "hunter2"', f'the password is "{MASK}"'),
        ("my password is hunter2.", f"my password is {MASK}."),
        ("The password was: s3cret!", f"The password was: {MASK}!"),
    ],
    ids=[
        "a flag",
        "a flag with a prefix",
        "a flag with one dash",
        "a flag's value in quotes",
        "a netrc line",
        "a netrc entry over lines",
        "a redis config",
        "redis's other name",
        "sql",
        "mysql",
        "said, in quotes",
        "said",
        "said with a colon",
    ],
)
def test_a_password_set_by_a_space_is_masked_and_its_name_stays(text: str, masked: str) -> None:
    out, warnings = redact_credentials(text)
    assert out == masked
    assert warnings and all("s3cret" not in w and "hunter2" not in w for w in warnings)


@pytest.mark.parametrize(
    "text",
    [
        "The password is incorrect.",
        "Your password was reset",
        "Password reset",
        "Open the password manager",
        "docker login --password-stdin",
        "cli --password --verbose",
        "cli --password $DB_PASSWORD",
        "Enter the password for the account below.",
        "--no-password",
        "machine example.com login ada",
    ],
    ids=[
        "a sentence about it",
        "another",
        "a heading",
        "a phrase",
        "a flag of another name",
        "a flag with no value",
        "a flag's variable",
        "a sentence that names it",
        "a flag on its own",
        "a netrc line with no password",
    ],
)
def test_words_after_the_name_that_set_nothing_stay(text: str) -> None:
    assert redact_credentials(text) == (text, [])


def test_a_json_escaped_netrc_line_is_masked_and_still_parses() -> None:
    doc = json.dumps({"netrc": "machine db login ada password s3cret\n", "note": "x"})
    masked, _ = redact_credentials(doc)
    assert json.loads(masked) == {"netrc": f"machine db login ada password {MASK}\n", "note": "x"}


def test_a_second_pass_changes_nothing() -> None:
    once = redact_for_display(
        "password: admin\n--password s3cret\nrequirepass foobared\n"
        "machine db login ada password x7\n"
    )
    assert once.count(MASK) == 4, once
    assert redact_credentials(once) == (once, [])


def test_the_masked_view_restores_each_value() -> None:
    stored = "title: db\npassword: admin\nmachine db login ada password s3cret\n"
    edited = redact_for_display(stored).replace("title: db", "title: main db")
    assert "admin" not in edited and "s3cret" not in edited, edited
    assert restore_masked_spans(edited, stored) == stored.replace("title: db", "title: main db")
    assert keep_masked_spans(edited, stored) == stored.replace("title: db", "title: main db")


def test_a_whole_file_write_keeps_the_value_on_its_unchanged_line() -> None:
    stored = "bind 127.0.0.1\nrequirepass foobared\n"
    shown = redact_for_display(stored)
    assert shown == f"bind 127.0.0.1\nrequirepass {MASK}\n"
    written = keep_masked_lines(shown.replace("bind 127.0.0.1", "bind ::1"), stored)
    assert written == stored.replace("bind 127.0.0.1", "bind ::1")


def test_an_edit_beside_the_value_lands_with_the_value_kept() -> None:
    stored = "DB_HOST=db\nDB_PASSWORD=s3cret\n"
    assert redact_for_display(stored) == f"DB_HOST=db\nDB_{MASK}\n"
    text, count = masked_edit(stored, "DB_HOST=db", "DB_HOST=db2")
    assert count == 1 and text == stored.replace("DB_HOST=db", "DB_HOST=db2")
