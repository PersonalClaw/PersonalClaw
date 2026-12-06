"""The rule that a test's existence checks and attacker files name no shared temp path, on
sources of its own (``tests/shared_temp_paths.py``; the real tree is the rail's,
``tests/rails/test_a_test_checks_only_temp_files_of_its_own_tree.py``).

The first red cases are the three shapes main held until the fix that added the rule: a payload
that removes ``/tmp/pwned`` and an assert that it is absent, a ref of ``--output=/tmp/pwned``, an
archive member named ``/tmp/pwned.txt``. The rest are the other spellings of the same check: the
shared folder (or ``tempfile.gettempdir()``) with a name joined to it, and ``exists`` imported by
name. Each green case is a string a test only reads, the folder alone, or a file of the test's own.

Sources here spell the temp folder as ``@T`` and swap it in, so this module names no shared temp
path itself and the rail reads it like any other.

Test list first: the closest existing test is
``tests/rails/test_a_nested_pytest_keeps_a_basetemp_of_its_own_tree.py``, which keeps a nested
pytest's temp folder its own. It is not extended because it reads workflow and command text for a
``--basetemp``, while this rule reads a test's own Python for a check or a payload.
"""

from __future__ import annotations

import pytest
import shared_temp_paths as stp

pytestmark = pytest.mark.quick

T = "/" + "tmp"
G = "gettempdir()"


def _found(source: str) -> list[tuple[int, str, str]]:
    return [(f.line, f.kind, f.text) for f in stp.findings(source.replace("@T", T))]


RED = [
    pytest.param(
        "from pathlib import Path\n\n\ndef test_it():\n"
        "    evil = '\"; rm -rf @T/pwned; echo \"'\n"
        "    run(evil)\n"
        "    assert not Path('@T/pwned').exists()\n",
        [
            (5, "hostile value", T + "/pwned"),
            (7, "existence check", T + "/pwned"),
            (7, "hostile value", T + "/pwned"),
        ],
        id="a payload that removes the path its check reads",
    ),
    pytest.param(
        "def test_it(repo):\n    assert refused(repo, '--output=@T/pwned')\n",
        [(2, "hostile value", T + "/pwned")],
        id="an option a refused ref would hand git",
    ),
    pytest.param(
        "def test_it(tmp_path):\n    name = '@T/pwned.txt'\n"
        "    extract(member(name), tmp_path)\n",
        [(2, "hostile value", T + "/pwned.txt")],
        id="an archive member named as the attacker's file",
    ),
    pytest.param(
        "import os\n\n\ndef test_it():\n    assert not os.path.exists('@T/report.txt')\n",
        [(5, "existence check", T + "/report.txt")],
        id="os.path.exists of a shared path",
    ),
    pytest.param(
        "from pathlib import Path\n\nMARK = Path('@T/marker')\n\n\n"
        "def test_it():\n    assert not (MARK / 'x').is_file()\n",
        [(7, "existence check", T + "/marker")],
        id="a shared path bound at module level and joined",
    ),
    pytest.param(
        "@pytest.mark.parametrize('cmd', ['touch @T/hijacked'])\ndef test_it(cmd):\n"
        "    run(cmd)\n",
        [(1, "hostile value", T + "/hijacked")],
        id="a payload in a decorator",
    ),
    pytest.param(
        "def test_it():\n    assert not (Path('@T') / 'pwned').exists()\n",
        [(2, "existence check", T + "/pwned")],
        id="the folder with a name joined by /",
    ),
    pytest.param(
        "def test_it():\n    assert not os.path.exists(os.path.join('@T', 'pwned'))\n",
        [(2, "existence check", T + "/pwned")],
        id="the folder with a name joined by os.path.join",
    ),
    pytest.param(
        "def test_it():\n"
        "    assert not os.path.exists(os.path.join(tempfile.gettempdir(), 'pwned'))\n",
        [(2, "existence check", G + "/pwned")],
        id="gettempdir with a name joined by os.path.join",
    ),
    pytest.param(
        "def test_it():\n    p = Path(tempfile.gettempdir()) / 'pwned'\n"
        "    assert not p.exists()\n",
        [(3, "existence check", G + "/pwned")],
        id="gettempdir in Path with a name joined, bound to a name",
    ),
    pytest.param(
        "from os.path import exists\n\n\ndef test_it():\n    assert not exists('@T/pwned')\n",
        [(5, "existence check", T + "/pwned"), (5, "hostile value", T + "/pwned")],
        id="exists imported by name",
    ),
    pytest.param(
        "D = tempfile.gettempdir()\n\n\ndef test_it():\n"
        "    assert not os.path.isfile(os.path.join(D, 'canary'))\n",
        [(5, "existence check", G + "/canary")],
        id="the folder bound at module level, joined in the check",
    ),
    pytest.param(
        "def test_it(name):\n    assert not Path(f'@T/{name}').exists()\n",
        [(2, "existence check", T + "/{...}")],
        id="an f-string that starts with the folder",
    ),
    pytest.param(
        "def test_it(name):\n    assert not os.path.lexists('/var@T/' + name)\n",
        [(2, "existence check", "/var" + T + "/...")],
        id="the folder with a name added as text",
    ),
    pytest.param(
        "def test_it():\n    assert not Path('/private@T').joinpath('pwned').is_file()\n",
        [(2, "existence check", "/private" + T + "/pwned")],
        id="the folder with a name joined by joinpath",
    ),
    pytest.param(
        "def test_it():\n    assert not os.path.isfile(str((Path('@T') / 'x').resolve()))\n",
        [(2, "existence check", T + "/x")],
        id="a joined path respelled by str and resolve",
    ),
]


@pytest.mark.parametrize(("source", "expected"), RED)
def test_each_shape_is_named_by_line(source: str, expected: list) -> None:
    assert _found(source) == expected


def test_the_rail_parses_every_red_shape() -> None:
    """The rail skips a file with none of the rule's markers, so every red shape must carry one."""
    for case in RED:
        source = str(case.values[0]).replace("@T", T)
        assert any(marker in source for marker in stp.MARKERS), case.id


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            "def test_it():\n    assert scanner.flags('rm -rf @T/build')\n", id="a scanner's corpus"
        ),
        pytest.param(
            "def test_it():\n    assert screen('cd @T/x && make; rm -rf @T/x') is None\n",
            id="a command a classifier judges",
        ),
        pytest.param("def test_it():\n    assert ws() == '@T/ws'\n", id="an expected path"),
        pytest.param(
            "def test_it():\n    assert refused('@T/evil.git')\n", id="a refused source, only read"
        ),
        pytest.param(
            'def test_it():\n    """It once checked @T/pwned."""\n', id="a docstring is prose"
        ),
        pytest.param(
            "def test_it(tmp_path):\n    pwned = tmp_path / 'pwned'\n"
            "    run(f'\"; touch {pwned}; echo \"')\n    assert not pwned.exists()\n",
            id="the fix: a file of the test's own",
        ),
        pytest.param(
            "FOLDER = '@T/shared'\n\n\ndef test_it(tmp_path):\n    FOLDER = tmp_path\n"
            "    assert FOLDER.exists()\n",
            id="a local name shadows the module's",
        ),
        pytest.param(
            "FOLDER = '@T/shared'\n\n\ndef test_it(FOLDER):\n    assert FOLDER.exists()\n",
            id="a parameter shadows the module's",
        ),
        pytest.param(
            "def test_it():\n    assert Path('~/tmp/pwned').exists() is False\n",
            id="a path that only ends in tmp is not shared",
        ),
        pytest.param(
            "def test_it():\n    assert Path(tempfile.gettempdir()).exists()\n",
            id="gettempdir alone",
        ),
        pytest.param("def test_it():\n    assert os.path.isdir('@T/')\n", id="the folder alone"),
        pytest.param(
            "def test_it(tmp_path):\n    assert not (tmp_path / 'pwned').exists()\n",
            id="tmp_path with a name joined",
        ),
        pytest.param(
            "def test_it(tmp_path):\n    assert not os.path.exists(str(tmp_path) + '@T/x')\n",
            id="a tmp folder under the test's own",
        ),
    ],
)
def test_a_string_a_test_only_reads_passes(source: str) -> None:
    assert _found(source) == []
