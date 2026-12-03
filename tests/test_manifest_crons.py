"""Property tests for the manifest's extended CronEntry.

Covers serialization round-trip of every CronEntry field (including the
extended scheduling fields: agent_sequence, env, persistent_session, silent).
"""

import re

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from personalclaw.apps.manifest import AppManifest, CronEntry

pytestmark = pytest.mark.deep


# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------


_LOWER = "abcdefghijklmnopqrstuvwxyz"
_UPPER = _LOWER.upper()
_DIGITS = "0123456789"


def _word(first: str, rest: str, most: int) -> st.SearchStrategy[str]:
    """One character of *first*, then up to *most* of *rest*: what ``[first][rest]{0,most}``
    matches, drawn directly. The regex strategy drew the same words at several times the cost,
    and a loaded runner's property rows ran close to their timeout."""
    return st.builds(
        lambda head, tail: head + tail,
        st.sampled_from(first),
        st.text(alphabet=rest, max_size=most),
    )


#: Each word the rows draw, beside the regex they drew it from before.
_ENV_KEY = _word(_UPPER, _UPPER + _DIGITS + "_", 10)
_CRON_NAME = _word(_LOWER, _LOWER + _DIGITS + "-", 15)
_AGENT = _word(_LOWER, _LOWER + _DIGITS + "-", 10)
_WORDS = {
    "env-key": (_ENV_KEY, r"[A-Z][A-Z0-9_]{0,10}"),
    "cron-name": (_CRON_NAME, r"[a-z][a-z0-9-]{0,15}"),
    "agent": (_AGENT, r"[a-z][a-z0-9-]{0,10}"),
}


def _env_dict() -> st.SearchStrategy[dict[str, str]]:
    """Generate environment variable dicts."""
    key = _ENV_KEY
    val = st.text(
        min_size=0,
        max_size=20,
        alphabet=st.characters(categories=("L", "N", "P")),
    )
    return st.dictionaries(key, val, max_size=3)


def _cron_entry() -> st.SearchStrategy[CronEntry]:
    """Generate CronEntry with extended fields."""
    return st.builds(
        CronEntry,
        name=_CRON_NAME,
        every=st.integers(min_value=0, max_value=86400),
        cron_expr=st.one_of(
            st.just(""),
            st.just("* * * * *"),
            st.just("0 */6 * * *"),
        ),
        agent=st.one_of(
            st.just(""),
            _AGENT,
        ),
        message=st.text(
            min_size=0,
            max_size=50,
            alphabet=st.characters(categories=("L", "N", "P", "Z")),
        ),
        agent_sequence=st.lists(
            _AGENT,
            max_size=3,
        ),
        env=_env_dict(),
        persistent_session=st.booleans(),
        silent=st.booleans(),
    )


# ---------------------------------------------------------------------------
# Round-trip properties
# ---------------------------------------------------------------------------


class TestCronRoundTrip:
    """CronEntry round-trips through serialization, alone and in a manifest."""

    @settings(max_examples=100)
    @given(crons=st.lists(_cron_entry(), min_size=0, max_size=3))
    def test_manifest_crons_round_trip(self, crons: list[CronEntry]) -> None:
        """For any valid manifest with extended crons, serializing then
        deserializing produces an equivalent manifest."""
        manifest = AppManifest(
            name="test-app",
            version="1.0.0",
            displayName="Test App",
            description="A test app",
            crons=crons,
        )
        serialized = manifest.to_dict()
        restored = AppManifest.from_dict(serialized)

        assert len(restored.crons) == len(crons)
        for orig, rest in zip(crons, restored.crons):
            assert rest.name == orig.name
            assert rest.every == orig.every
            assert rest.cron_expr == orig.cron_expr
            assert rest.agent == orig.agent
            assert rest.message == orig.message
            assert rest.agent_sequence == orig.agent_sequence
            assert rest.env == orig.env
            assert rest.persistent_session == orig.persistent_session
            assert rest.silent == orig.silent

    @settings(max_examples=50)
    @given(cron=_cron_entry())
    def test_cron_entry_round_trip(self, cron: CronEntry) -> None:
        """CronEntry round-trips through to_dict/from_dict."""
        d = cron.to_dict()
        restored = CronEntry.from_dict(d)
        assert restored.name == cron.name
        assert restored.every == cron.every
        assert restored.cron_expr == cron.cron_expr
        assert restored.agent == cron.agent
        assert restored.message == cron.message
        assert restored.agent_sequence == cron.agent_sequence
        assert restored.env == cron.env
        assert restored.persistent_session == cron.persistent_session
        assert restored.silent == cron.silent


class TestWordStrategies:
    """Each word strategy draws only words its old regex matched."""

    @pytest.mark.parametrize("which", sorted(_WORDS))
    @given(data=st.data())
    def test_a_drawn_word_is_one_its_regex_matched(self, which: str, data: st.DataObject) -> None:
        words, pattern = _WORDS[which]
        word = data.draw(words)
        assert re.fullmatch(pattern, word), (which, word)
