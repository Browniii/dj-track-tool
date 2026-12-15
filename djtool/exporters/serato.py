"""Serato: dynamic beatgrid + section cues written into the file's own tags.

Format reference: Holzhaus/serato-tags (docs/serato_beatgrid.md,
serato_markers2.md, fileformats.md). serato-tools on PyPI only supports ID3
files, so this small encoder also covers FLAC and M4A.

Serato BeatGrid supports variable tempo natively: every marker except the last
stores "beats until the next marker", the last one stores a BPM.
"""
from __future__ import annotations

import base64
import struct
from pathlib import Path

import mutagen
from mutagen.flac import FLAC
from mutagen.id3 import GEOB
from mutagen.mp4 import MP4, MP4FreeForm

from ..models import Analysis
from ..tempo import beats_between
from . import cue_name, hot_cue_sections, section_color

MIME = "application/octet-stream"


# --------------------------------------------------------------- encoders ---

def beatgrid_bytes(a: Analysis) -> bytes:
    m = a.grid
    out = bytearray(b"\x01\x00")
    out += struct.pack(">I", len(m))
    for k, mk in enumerate(m):
        if k + 1 < len(m):
            out += struct.pack(">fI", mk.time, beats_between(m, k))
        else:
            out += struct.pack(">ff", mk.time, mk.bpm)
    out += b"\x00"                                 # footer byte (meaning unknown)
    return bytes(out)


def _entry(name: str, data: bytes) -> bytes:
    return name.encode("ascii") + b"\x00" + struct.pack(">I", len(data)) + data


def markers2_payload(cues: list[tuple[int, float, tuple[int, int, int], str]],
                     track_color=(0xFF, 0xFF, 0xFF), bpm_lock=True) -> bytes:
    body = bytearray(b"\x01\x01")
    body += _entry("COLOR", b"\x00" + bytes(track_color))
    for idx, pos_s, rgb, name in cues:
        nm = name.encode("utf-8")[:50] + b"\x00"
        data = b"\x00" + bytes([idx]) + struct.pack(">I", max(0, int(round(pos_s * 1000)))) + \
            b"\x00" + bytes(rgb) + b"\x00\x00" + nm
        body += _entry("CUE", data)
    body += _entry("BPMLOCK", b"\x01" if bpm_lock else b"\x00")
    body += b"\x00"
    return bytes(body)


def _b64_lines(raw: bytes, fill_a: bool = True) -> bytes:
    b = base64.b64encode(raw)
    b = b.replace(b"=", b"A") if fill_a else b.rstrip(b"=")
    return b"\n".join(b[i:i + 72] for i in range(0, len(b), 72))


def markers2_geob(payload: bytes) -> bytes:
    data = b"\x01\x01" + _b64_lines(payload)
    return data + b"\x00" * max(0, 470 - len(data))


def autotags_bytes(bpm: float) -> bytes:
    return b"\x01\x01" + f"{bpm:.2f}".encode() + b"\x00" + b"0.000\x00" + b"0.000\x00"


ANALYSIS = b"\x02\x01"


def vorbis_value(field_name: str, data: bytes) -> str:
    """FLAC/MP4 wrapping: base64(mime\\0 \\0 name\\0 data), no padding, LF every 72."""
    raw = MIME.encode() + b"\x00\x00" + field_name.encode() + b"\x00" + data
    return _b64_lines(raw, fill_a=False).decode("ascii")


# ----------------------------------------------------------------- writer ---

def build_cues(a: Analysis, cfg) -> list:
    cues = []
    for i, s in enumerate(hot_cue_sections(a, 8)):
        cues.append((i, s.start, section_color(s.label), cue_name(a, s, cfg)))
    return cues


def write(a: Analysis, cfg) -> None:
    if not a.grid:
        return
    path = Path(a.path)
    grid = beatgrid_bytes(a)
    m2 = markers2_geob(markers2_payload(build_cues(a, cfg)))
    f = mutagen.File(str(path))
    if f is None:
        raise ValueError(f"Unsupported file: {path}")

    if isinstance(f, FLAC):
        f["SERATO_ANALYSIS"] = vorbis_value("Serato Analysis", ANALYSIS)
        f["SERATO_BEATGRID"] = vorbis_value("Serato BeatGrid", grid)
        f["SERATO_MARKERS_V2"] = vorbis_value("Serato Markers2", m2)
        f.save()
        return
    if isinstance(f, MP4):
        def ff(name, field_name, data):
            f[f"----:com.serato.dj:{name}"] = [MP4FreeForm(vorbis_value(field_name, data).encode())]
        ff("analysisVersion", "Serato Analysis", ANALYSIS)
        ff("beatgrid", "Serato BeatGrid", grid)
        ff("markersv2", "Serato Markers2", m2)
        f.save()
        return
    if f.tags is None:
        f.add_tags()
    tags = f.tags
    if not hasattr(tags, "setall"):
        raise ValueError(f"Serato tags not supported for {path.suffix} files")

    def geob(desc, data):
        tags.delall(f"GEOB:{desc}")
        tags.add(GEOB(encoding=0, mime=MIME, filename="", desc=desc, data=data))
    geob("Serato Analysis", ANALYSIS)
    geob("Serato Autotags", autotags_bytes(a.bpm))
    geob("Serato BeatGrid", grid)
    geob("Serato Markers2", m2)
    f.save()
