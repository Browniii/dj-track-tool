"""What the user typed in the app: title, artist, genre and so on.

Edits are kept with the analysis ({"title": {"now": ..., "was": ...}}), so analyzing the song again never
brings the old value back, and putting the original tags back can undo them."""
from __future__ import annotations

import re
from pathlib import Path

from . import metadata
from .models import Analysis

FIELDS = ("title", "artist", "album", "genres", "year", "label", "remixer")


def clean(values: dict) -> dict:
    """Check what came from the page. Raises ValueError with a message for the user."""
    out = {}
    for name, value in values.items():
        if name not in FIELDS or not isinstance(value, str) or len(value) > 500:
            raise ValueError("That can't be changed.")
        value = " ".join(value.split())
        if name == "title" and not value:
            raise ValueError("A song needs a title.")
        if name == "year" and not re.fullmatch(r"(\d{4}(-\d\d){0,2})?", value):
            raise ValueError("Write the year with four digits, like 2021.")
        if name == "genres":
            seen = {}
            for g in filter(None, map(str.strip, re.split(r"[,;]", value))):
                seen.setdefault(g.lower(), g)
            value = list(seen.values())
        out[name] = value
    return out


def _get(a: Analysis, name: str):
    if name in ("title", "artist", "genres"):
        return getattr(a, name)
    return a.meta.get("date" if name == "year" else name, "")


def _put(a: Analysis, name: str, value) -> None:
    if name in ("title", "artist", "genres"):
        setattr(a, name, value)
    if name == "genres":
        return
    if name == "year":
        a.meta["date"], a.meta["year"] = value, value[:4]
        return
    if a.meta or name not in ("title", "artist"):
        a.meta[name] = value
    if name == "title" and a.meta:
        a.meta["mix"] = metadata.split_mix(value)[1]


def change(a: Analysis, values: dict) -> None:
    for name, value in values.items():
        was = a.edits[name]["was"] if name in a.edits else _get(a, name)
        a.edits[name] = {"now": value, "was": was}
        _put(a, name, value)


def again(a: Analysis, edits: dict) -> None:
    """Put the user's edits on top of a new analysis."""
    a.edits = {}
    change(a, {k: e["now"] for k, e in edits.items() if k in FIELDS})


def undo(a: Analysis) -> bool:
    had = bool(a.edits)
    for name, e in a.edits.items():
        _put(a, name, e["was"])
    a.edits = {}
    return had


def apply(a: Analysis, values: dict, cfg) -> None:
    """Into the file first (its original tags are saved before that), then into the analysis."""
    from . import originals
    from .exporters import tags
    path = Path(a.path)
    originals.keep(path, cfg)
    tags.set_fields(path, {{"genres": "genre", "year": "date"}.get(k, k): v for k, v in values.items()})
    change(a, values)
