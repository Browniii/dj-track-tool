"""Standard tags every DJ program reads, written with mutagen:

  BPM, key, genre, mood, energy (ENERGY tag + Grouping), comment (energy, keys,
  sections with drops), ReplayGain 2.0 volume tags, and cleaned metadata
  (title with mix name, artist, album, year, label, remixer, catalog no., ISRC).

Variable tempo and per-section keys can't be expressed in standard tags, so they
go into the comment and the program-specific exporters; the grid and sections
are also stored as compact JSON in custom tags.
"""
from __future__ import annotations

import json
from pathlib import Path

import mutagen
from mutagen.flac import FLAC
from mutagen.id3 import (COMM, TALB, TBPM, TCON, TDRC, TIT1, TIT2, TKEY, TMOO, TPE1, TPE4, TPUB,
                         TSRC, TXXX)
from mutagen.mp4 import MP4, MP4FreeForm
from mutagen.oggvorbis import OggVorbis

from .. import keys as K
from .. import originals
from ..models import Analysis
from . import comment_text, grouping_text

ID3_EXTS = {".mp3", ".aiff", ".aif", ".wav"}


def fields(a: Analysis, cfg) -> dict:
    """Everything to write, as {name: value or list}. Empty values are skipped."""
    t, m = cfg["tags"], a.meta or {}
    bpm = round(a.bpm, t["bpm_decimals"]) if t["bpm_decimals"] else int(round(a.bpm))
    f = {
        "bpm": str(bpm),
        "key": K.format_key(a.key, t["key_notation"]),
        "genre": a.genres if t["write_genre"] else [],
        "mood": a.moods if t["write_mood"] else [],
        "comment": comment_text(a, cfg),
        "grouping": grouping_text(a, cfg) if t.get("write_energy", True) else "",
        "energy": a.energy_level if t.get("write_energy", True) else "",
        "djtool_grid": json.dumps([[round(x.time, 4), round(x.bpm, 3)] for x in a.grid], separators=(",", ":")),
        "djtool_sections": json.dumps([[s.start, s.label, K.to_camelot(s.key), round(s.energy, 2), int(s.is_drop)]
                                       for s in a.sections], ensure_ascii=False, separators=(",", ":")),
    }
    if t.get("write_replaygain", True) and "rg_gain_db" in a.loudness:
        f["replaygain_track_gain"] = f"{a.loudness['rg_gain_db']:+.2f} dB"
        f["replaygain_track_peak"] = f"{a.loudness['rg_peak']:.6f}"
        f["loudness_lufs"] = f"{a.loudness['lufs']:.1f}"
    if cfg["metadata"]["enabled"] and m:
        if cfg["metadata"].get("write_title_artist", True):
            f["title"], f["artist"] = m.get("title", ""), m.get("artist", "")
        for k in ("album", "date", "label", "remixer", "catalog", "isrc"):
            f[k] = m.get(k, "")
    return {k: v for k, v in f.items() if v not in ("", None, [])}


def _id3_file(path: Path):
    f = mutagen.File(str(path))
    if f is None:
        raise ValueError(f"Unsupported file: {path}")
    if f.tags is None:
        f.add_tags()
    return f


FRAMES = {"bpm": TBPM, "key": TKEY, "genre": TCON, "mood": TMOO, "grouping": TIT1, "title": TIT2,
          "artist": TPE1, "album": TALB, "date": TDRC, "label": TPUB, "remixer": TPE4, "isrc": TSRC}


def _write_id3(path: Path, f: dict, overwrite: bool) -> None:
    target = _id3_file(path)
    tags = target.tags
    protect = {"bpm", "key", "genre"}
    for name, cls in FRAMES.items():
        if name not in f:
            continue
        fid = cls.__name__
        if name in protect and not overwrite and tags.getall(fid):
            continue
        tags.setall(fid, [cls(encoding=3, text=f[name])])
    if "comment" in f:
        for k in [k for k, c in tags.items() if k.startswith("COMM") and not c.desc]:      # named ones belong to other programs
            del tags[k]
        tags.add(COMM(encoding=3, lang="eng", desc="", text=f["comment"]))
    for name, desc in (("energy", "ENERGY"), ("catalog", "CATALOGNUMBER"),
                       ("replaygain_track_gain", "REPLAYGAIN_TRACK_GAIN"),
                       ("replaygain_track_peak", "REPLAYGAIN_TRACK_PEAK"),
                       ("loudness_lufs", "LOUDNESS_LUFS"),
                       ("djtool_grid", "DJTOOL_GRID"), ("djtool_sections", "DJTOOL_SECTIONS")):
        if name in f:
            tags.delall(f"TXXX:{desc}")
            tags.add(TXXX(encoding=3, desc=desc, text=f[name]))
    target.save()


VORBIS = {"bpm": "BPM", "genre": "GENRE", "mood": "MOOD", "grouping": "GROUPING", "comment": "COMMENT",
          "title": "TITLE", "artist": "ARTIST", "album": "ALBUM", "date": "DATE", "label": "LABEL",
          "remixer": "REMIXER", "catalog": "CATALOGNUMBER", "isrc": "ISRC", "energy": "ENERGY",
          "replaygain_track_gain": "REPLAYGAIN_TRACK_GAIN", "replaygain_track_peak": "REPLAYGAIN_TRACK_PEAK",
          "loudness_lufs": "LOUDNESS_LUFS", "djtool_grid": "DJTOOL_GRID", "djtool_sections": "DJTOOL_SECTIONS"}

MP4_STD = {"title": "\xa9nam", "artist": "\xa9ART", "album": "\xa9alb", "date": "\xa9day",
           "genre": "\xa9gen", "comment": "\xa9cmt", "grouping": "\xa9grp"}
MP4_FREE = {"key": "initialkey", "mood": "MOOD", "label": "LABEL", "remixer": "REMIXER",
            "catalog": "CATALOGNUMBER", "isrc": "ISRC", "energy": "ENERGY",
            "replaygain_track_gain": "replaygain_track_gain", "replaygain_track_peak": "replaygain_track_peak",
            "loudness_lufs": "LOUDNESS_LUFS", "djtool_grid": "DJTOOL_GRID", "djtool_sections": "DJTOOL_SECTIONS"}


def set_fields(path: Path, values: dict) -> None:
    """Change only these tags (names as in `fields`). An empty value takes the tag out."""
    path = Path(path)
    if path.suffix.lower() in ID3_EXTS:
        f = _id3_file(path)
        for name, value in values.items():
            cls = FRAMES[name]
            f.tags.setall(cls.__name__, [cls(encoding=3, text=value)] if value else [])
        f.save()
        return
    f = mutagen.File(str(path))
    if not isinstance(f, (FLAC, OggVorbis, MP4)):
        raise ValueError(f"Don't know how to tag {path.name}")
    if f.tags is None:
        f.add_tags()
    for name, value in values.items():
        many = value if isinstance(value, list) else [value] if value else []
        if isinstance(f, MP4):
            tag = MP4_STD.get(name) or f"----:com.apple.iTunes:{MP4_FREE[name]}"
            many = many if name in MP4_STD else [MP4FreeForm(v.encode("utf-8")) for v in many]
        else:
            tag = VORBIS[name]
        if many:
            f[tag] = many
        elif tag in f:
            del f[tag]
    f.save()


def _comment(path: Path) -> tuple[str, bool]:
    """The comment in the file now, and whether this tool has written to the file before."""
    f = mutagen.File(str(path))
    tags = f.tags if f is not None and f.tags is not None else {}
    if isinstance(f, MP4):
        return str((tags.get("\xa9cmt") or [""])[0]), "----:com.apple.iTunes:DJTOOL_GRID" in tags
    if isinstance(f, (FLAC, OggVorbis)):
        return str((f.get("COMMENT") or [""])[0]), "DJTOOL_GRID" in f
    found = next((str(c) for k, c in tags.items() if k.startswith("COMM") and not c.desc), "")
    return found, "TXXX:DJTOOL_GRID" in tags


def _with_own_comment(ours: str, path: Path, cfg) -> str:
    """The user's own comment stays, behind the tool's."""
    now, seen = _comment(path)
    last = originals.wrote(path, cfg, "comment")
    if last and now.startswith(last):
        own = now[len(last):]
    else:
        own = now if not seen else now.partition("||")[2]      # no memory of it, but the tool was here before
    own = own.strip().removeprefix("||").strip()
    originals.remember(path, cfg, "comment", ours)
    return f"{ours} || {own}" if own else ours


def write(a: Analysis, cfg) -> None:
    path = Path(a.path)
    f = fields(a, cfg)
    if "comment" in f:
        f["comment"] = _with_own_comment(f["comment"], path, cfg)
    over = cfg["tags"]["overwrite_existing"]
    if path.suffix.lower() in ID3_EXTS:
        _write_id3(path, f, over)
        return

    mf = mutagen.File(str(path))
    if isinstance(mf, (FLAC, OggVorbis)):
        if mf.tags is None:
            mf.add_tags()
        for name, tag in VORBIS.items():
            if name not in f or (name in ("bpm", "genre") and not over and tag in mf):
                continue
            mf[tag] = f[name] if isinstance(f[name], list) else [f[name]]
        if "key" in f and (over or "INITIALKEY" not in mf):
            mf["INITIALKEY"] = [f["key"]]
            mf["KEY"] = [f["key"]]
        mf.save()
        return

    if isinstance(mf, MP4):
        if mf.tags is None:
            mf.add_tags()
        mf["tmpo"] = [int(round(a.bpm))]
        for name, atom in MP4_STD.items():
            if name in f:
                mf[atom] = f[name] if isinstance(f[name], list) else [f[name]]
        for name, key in MP4_FREE.items():
            if name in f:
                vals = f[name] if isinstance(f[name], list) else [f[name]]
                mf[f"----:com.apple.iTunes:{key}"] = [MP4FreeForm(v.encode("utf-8")) for v in vals]
        mf.save()
        return

    raise ValueError(f"Don't know how to tag {path.name}")
