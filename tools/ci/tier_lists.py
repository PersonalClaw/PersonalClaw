from __future__ import annotations

import functools
import re
from pathlib import Path

LINE = re.compile(r"^(quick|deep)[ \t]+(\S+)(?:[ \t]+#[ \t]*(.*?))?[ \t]*$")
TAG = re.compile(r"^[ \t]*//[ \t]*@tier[ \t]+(quick|deep)\b[ \t]*(.*)$", re.M)


def read_list(text: str) -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    for raw in text.splitlines():
        m = LINE.match(raw.strip())
        if m and m.group(2) not in out:
            out[m.group(2)] = (m.group(1), m.group(3) or "")
    return out


@functools.lru_cache(maxsize=8)
def listed(path: Path) -> dict[str, tuple[str, str]]:
    return read_list(path.read_text(encoding="utf-8")) if path.is_file() else {}


def tagged(text: str) -> tuple[str, str] | None:
    m = TAG.search(text)
    return (m.group(1), re.sub(r"^[—-][ \t]*", "", m.group(2)).strip()) if m else None


def tier_of(entries: dict[str, tuple[str, str]], rel: str, text: str) -> tuple[str | None, str]:
    line = entries.get(rel)
    tag = tagged(text)
    if line and tag:
        return None, ""
    return line or tag or (None, "")


# why: docs/architecture/tooling.md#javascript-deep-runs
def is_security_rail(note: str) -> bool:
    return re.match(r"^(a )?security rail\b", note) is not None
