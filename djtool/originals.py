"""Your own tags and cue points, saved before the tool changes a file for the first time.

One small file per song in <library>/originals. Covers aren't stored: existing covers are never replaced
by default, and thousands of copies would take gigabytes. `written` remembers what the tool itself wrote,
so the next run can tell its own comment and cues from yours.
"""
from __future__ import annotations

import base64
from io import BytesIO
from pathlib import Path

import mutagen
from mutagen.flac import FLAC
from mutagen.id3 import ID3
from mutagen.mp4 import MP4, MP4Cover, MP4FreeForm
from mutagen.oggvorbis import OggVorbis

from .util import file_id, log, read_json, write_json


def store(cfg, path: Path) -> Path:
    return cfg.library / "originals" / f"{file_id(path)}.json"


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _snapshot(f) -> dict:
    if isinstance(f, (FLAC, OggVorbis)):
        return {"kind": "vorbis", "tags": [[k, v] for k, v in (f.tags or [])]}
    if isinstance(f, MP4):
        out = []
        for key, values in (f.tags or {}).items():
            if key == "covr":
                continue
            if not isinstance(values, list):
                out.append([key, "one", values])
            elif values and isinstance(values[0], MP4FreeForm):
                out.append([key, "free", [[_b64(bytes(v)), int(v.dataformat)] for v in values]])
            elif values and isinstance(values[0], (bytes, bytearray)):
                out.append([key, "bytes", [_b64(bytes(v)) for v in values]])
            else:
                out.append([key, "list", [list(v) if isinstance(v, tuple) else v for v in values]])
        return {"kind": "mp4", "tags": out}
    tags, data = ID3(), BytesIO()
    for frame in (f.tags.values() if f.tags is not None else ()):
        if frame.FrameID != "APIC":
            tags.add(frame)
    if len(tags):
        tags.save(data)
    return {"kind": "id3", "tags": _b64(data.getvalue())}


def keep(path: Path, cfg) -> dict:
    """Save the tags as they are now, unless that happened before. Raises if it can't, so nothing gets lost."""
    path, d = Path(path), read_json(store(cfg, path))
    if d:
        return d
    f = mutagen.File(str(path))
    if f is None:
        raise ValueError(f"Unsupported file: {path.name}")
    from .exporters.serato import made_by_tool
    d = {"path": str(path), "written": {}, **_snapshot(f)}
    if mark := made_by_tool(f):                          # analyzed by a version that didn't remember what it wrote
        d["written"]["serato"] = mark
    store(cfg, path).parent.mkdir(parents=True, exist_ok=True)
    write_json(store(cfg, path), d, indent=None)
    if not read_json(store(cfg, path)):
        raise OSError("couldn't save the original tags")
    return d


def wrote(path: Path, cfg, what: str) -> str | None:
    """What the tool wrote into this file last time ("" if it never did)."""
    return ((read_json(store(cfg, path)) or {}).get("written") or {}).get(what, "")


def remember(path: Path, cfg, what: str, value: str) -> None:
    d = read_json(store(cfg, path))
    if d:
        d.setdefault("written", {})[what] = value
        write_json(store(cfg, path), d, indent=None)


def restore(path: Path, cfg) -> bool:
    """Put the original tags back. The cover that is in the file now stays."""
    path, d = Path(path), read_json(store(cfg, path))
    if not d:
        return False
    f = mutagen.File(str(path))
    if d["kind"] == "vorbis":
        if f.tags is None:
            f.add_tags()
        f.tags.clear()
        f.tags.extend((k, v) for k, v in d["tags"])
    elif d["kind"] == "mp4":
        covers = f.tags.get("covr") if f.tags else None
        if f.tags is None:
            f.add_tags()
        f.tags.clear()
        for key, kind, values in d["tags"]:
            f.tags[key] = (values if kind == "one" else
                           [MP4FreeForm(base64.b64decode(v), dataformat=n) for v, n in values] if kind == "free" else
                           [base64.b64decode(v) for v in values] if kind == "bytes" else
                           [tuple(v) if isinstance(v, list) else v for v in values])
        if covers:
            f.tags["covr"] = [MP4Cover(bytes(c), imageformat=c.imageformat) for c in covers]
    else:
        if f.tags is None:
            f.add_tags()
        for key in [k for k in f.tags.keys() if not k.startswith("APIC")]:
            del f.tags[key]
        raw = base64.b64decode(d["tags"])
        for frame in (ID3(BytesIO(raw)).values() if raw else ()):
            f.tags.add(frame)
    f.save()
    store(cfg, path).unlink()                            # the next analysis saves them again
    log.info("Original tags are back: %s", path.name)
    return True
