from __future__ import annotations

import re
from pathlib import Path
from typing import TypeAlias


NaturalToken: TypeAlias = tuple[int, int | str]
NaturalTextKey: TypeAlias = tuple[NaturalToken, ...]
NaturalPathKey: TypeAlias = tuple[NaturalTextKey, ...]

_NUMBER_PATTERN = re.compile(r"(\d+)")


def natural_text_key(value: str) -> NaturalTextKey:
    """Return a stable key where P2 sorts before P10 and text is case-insensitive."""
    tokens: list[NaturalToken] = []
    for part in _NUMBER_PATTERN.split(value):
        if not part:
            continue
        if part.isdigit():
            tokens.append((0, int(part)))
        else:
            tokens.append((1, part.casefold()))
    return tuple(tokens)


def natural_path_key(path: Path, root: Path | None = None) -> NaturalPathKey:
    """Sort every component of a relative path naturally, chapter before page."""
    relative = path.relative_to(root) if root is not None else path
    return tuple(natural_text_key(part) for part in relative.parts)
