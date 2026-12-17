"""What the user typed in the app: title, artist, genre and so on.

Edits are kept with the analysis ({"title": {"now": ..., "was": ...}}), so analyzing the song again never
brings the old value back, and putting the original tags back can undo them."""
from __future__ import annotations

import re
from pathlib import Path

from . import keys, metadata
from .models import Analysis, GridMarker, KeyRegion
from .tempo import bar_lines, beat_lines, summary, with_bpm

FIELDS = ("title", "artist", "album", "genres", "year", "label", "remixer", "bpm", "key")
MEASURED = ("bpm", "key")                                # these change the beatgrid and keys in the DJ software too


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
        if name == "bpm":
            try:
                value = float(value.replace(",", "."))
            except ValueError:
                value = 0.0
            if not 30 <= value <= 400:
                raise ValueError("Write the BPM as a number between 30 and 400.")
        if name == "key":
            value = keys.to_musical(value)
            if not value:
                raise ValueError("Write the key like 8A, 1m or Am.")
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
    if name == "bpm":
        return [[m.time, m.bpm, m.beat_index, m.bar_beat, m.meter] for m in a.grid]
    if name == "key":
        return {"key": a.key, "regions": [[r.start, r.end, r.key, r.strength] for r in a.key_regions], "sections": [s.key for s in a.sections]}
    return a.meta.get("date" if name == "year" else name, "")


def _put(a: Analysis, name: str, value) -> None:
    if name == "bpm":                                    # a number from the user, or the grid from before
        a.grid = [GridMarker(*m) for m in value] if isinstance(value, list) else with_bpm(a.grid, value, a.duration)
        s = summary(a.grid, a.duration)
        a.bpm, a.bpm_min, a.bpm_max, a.variable_tempo = s["bpm"], s["bpm_min"], s["bpm_max"], s["variable"]
        a.beats, a.downbeats = ([round(float(t), 4) for t in x] for x in (beat_lines(a.grid, a.duration), bar_lines(a.grid, a.duration)))
        return
    if name == "key":
        old = isinstance(value, dict)
        a.key = value["key"] if old else value
        a.key_regions = [KeyRegion(*r) for r in value["regions"]] if old else [KeyRegion(0.0, a.duration, value, 1.0)]
        for i, s in enumerate(a.sections):
            s.key = value["sections"][i] if old and i < len(value["sections"]) else a.key
        return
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
    for k, e in edits.items():
        if k in FIELDS:
            try:
                change(a, {k: e["now"]})
            except ValueError:                           # a typed BPM can't be used on a song that now has several
                pass


def missing(a: Analysis, found: dict) -> dict:
    """What a lookup found for fields that are still empty."""
    have = {"artist": a.artist, "album": a.meta.get("album"), "year": a.meta.get("date") or a.meta.get("year"), "label": a.meta.get("label"), "genres": a.genres}
    new = {**found, "year": found.get("date") or found.get("year"), "genres": found.get("genre")}
    return clean({k: str(new[k])[:500] for k, v in have.items() if not v and new.get(k)})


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
    if "bpm" in values:
        with_bpm(a.grid, values["bpm"], a.duration)      # says no before anything is written
    originals.keep(path, cfg)
    words = {{"genres": "genre", "year": "date"}.get(k, k): v for k, v in values.items() if k not in MEASURED}
    if words:
        tags.set_fields(path, words)
    change(a, values)
    if len(words) < len(values):
        from .cli import export_file
        export_file(a, cfg, cfg["export"]["targets"])
