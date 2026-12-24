"""A line the reader cuts into parts holds every claim each part's reading makes.

A subshell, a group and a command or process substitution each run a command of their own. The
line they sit in is read part by part, and the line's reading carries each part's whole reading:
where it reaches the network and what it sends, what it writes and removes, and the commit
identity it gives git.
"""

from __future__ import annotations

import pytest

from personalclaw.command_effects import command_effects

pytestmark = [pytest.mark.security, pytest.mark.quick]

#: Each way a line holds a command of its own, with ``{}`` where the command goes.
PARTS = {
    "subshell": "({})",
    "group": "{{ {}; }}",
    "substitution": "echo $({})",
    "backticks": "echo `{}`",
    "process substitution": "cat <({})",
}

#: Each claim, read off a command that makes it alone.
CLAIMS = {
    "network": ("curl -o page.html https://far.example.net/x", lambda e: (e.network, e.hosts)),
    "sends": ("curl -d @notes.txt https://far.example.net/x", lambda e: e.sends),
    "deletes": ("rm -rf ~/work/old", lambda e: (e.deletes, {r.path for r in e.removes})),
    "identity": ("git -c user.email=a@example.com commit -m x", lambda e: e.identity),
    "writes": ("cp notes.txt ~/work/copy.txt", lambda e: (e.writes, e.targets)),
}


def _holds(line, alone) -> bool:
    """Whether *line*'s claim includes *alone*'s, claim by claim."""
    if isinstance(alone, tuple):
        return all(_holds(a, b) for a, b in zip(line, alone, strict=True))
    if isinstance(alone, frozenset | set):
        return set(alone) <= set(line)
    return bool(line) or not alone


@pytest.mark.parametrize("part", PARTS)
@pytest.mark.parametrize("claim", CLAIMS)
def test_the_line_holds_each_claim_of_a_part(claim, part):
    """The line's reading makes each claim the part's own reading makes."""
    command, read = CLAIMS[claim]
    alone = read(command_effects(command))
    assert alone and all(alone if isinstance(alone, tuple) else [alone]), alone
    line = read(command_effects(PARTS[part].format(command)))
    assert _holds(line, alone), (PARTS[part].format(command), line, alone)


@pytest.mark.parametrize("part", PARTS)
def test_a_part_that_changes_nothing_adds_nothing(part):
    """The control: a part that only reads leaves the line naming no host, delete or identity."""
    effects = command_effects(PARTS[part].format("git status"))
    assert not effects.network and not effects.removes and not effects.identity
