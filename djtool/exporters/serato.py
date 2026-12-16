"""Serato: dynamic beatgrid + section cues written into the file's own tags.

Format reference: Holzhaus/serato-tags (docs/serato_beatgrid.md,
serato_markers2.md, fileformats.md). serato-tools on PyPI only supports ID3
files, so this small encoder also covers FLAC and M4A.

Serato BeatGrid supports variable tempo natively: every marker except the last
stores "beats until the next marker", the last one stores a BPM.
"""
from __future__ import annotations

import base64
import hashlib
import json
import struct
from pathlib import Path

import mutagen
from mutagen.flac import FLAC
from mutagen.id3 import GEOB
from mutagen.mp4 import MP4, MP4FreeForm

from .. import originals
from ..models import Analysis
from ..tempo import beats_between
from ..util import log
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


# ---------------------------------------------------------- what's there now ---

def _unwrap(text: bytes) -> bytes:
    """Base64 as Serato writes it: line breaks, and no or odd padding."""
    text = b"".join(text.split(b"\x00")[0].split()).rstrip(b"=")
    if len(text) % 4 == 1:
        text = text[:-1]
    return base64.b64decode(text + b"=" * (-len(text) % 4))


def existing(f) -> bytes:
    """The Serato Markers2 data in a file, b"" if there is none."""
    if isinstance(f, FLAC):
        v = f.get("SERATO_MARKERS_V2")
        return _unwrap(v[0].encode()).split(b"Serato Markers2\x00", 1)[-1] if v else b""
    if isinstance(f, MP4):
        v = (f.tags or {}).get("----:com.serato.dj:markersv2")
        return _unwrap(bytes(v[0])).split(b"Serato Markers2\x00", 1)[-1] if v else b""
    g = f.tags.getall("GEOB:Serato Markers2") if hasattr(f.tags, "getall") else []
    return g[0].data if g else b""


def read_markers2(data: bytes) -> list[tuple[str, bytes]]:
    """[(entry name, content)], for example CUE, LOOP and BPMLOCK."""
    if len(data) < 4:
        return []
    raw, out, i = _unwrap(data[2:]), [], 2
    while i < len(raw) and raw[i]:
        end = raw.index(b"\x00", i)
        size = struct.unpack(">I", raw[end + 1:end + 5])[0]
        out.append((raw[i:end].decode("ascii", "replace"), raw[end + 5:end + 5 + size]))
        i = end + 5 + size
    return out


def made_by_tool(f) -> str:
    """The hash of the cues in a file if every one of them sits on a section this tool stored in the same file."""
    try:
        if isinstance(f, MP4):
            text = bytes((f.tags or {})["----:com.apple.iTunes:DJTOOL_SECTIONS"][0]).decode()
        elif isinstance(f, FLAC):
            text = f["DJTOOL_SECTIONS"][0]
        else:
            text = str(f.tags["TXXX:DJTOOL_SECTIONS"])
        starts, entries = [s[0] for s in json.loads(text)], read_markers2(existing(f))
        cues = [struct.unpack(">I", d[2:6])[0] / 1000 for n, d in entries if n == "CUE"]
        others = any(n in ("LOOP", "FLIP") for n, _ in entries)
        ours = cues and not others and all(min(abs(c - s) for s in starts) < 0.002 for c in cues)
        return hashlib.sha1(existing(f)).hexdigest() if ours else ""
    except (KeyError, TypeError, ValueError, IndexError, struct.error):
        return ""


def _mine(f, path: Path, cfg) -> tuple[bool, bool]:
    """(the user has own cues or loops, the user locked the beatgrid). Cues this tool wrote don't count."""
    data = existing(f)
    last = originals.wrote(path, cfg, "serato")
    if not data or cfg["tags"].get("replace_cues") or (last and last == hashlib.sha1(data).hexdigest()):
        return False, False
    try:
        entries = read_markers2(data)
    except (ValueError, struct.error):
        return True, True                                # unreadable: leave it alone
    return any(n in ("CUE", "LOOP", "FLIP") for n, _ in entries), any(n == "BPMLOCK" and d[:1] == b"\x01" for n, d in entries)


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
    own_cues, own_grid = _mine(f, path, cfg)
    if own_cues or own_grid:
        log.info("  Serato: kept your own %s", " and ".join(w for w, on in (("cue points", own_cues), ("locked beatgrid", own_grid)) if on))
    if own_grid and own_cues:
        return
    _write(f, path, a, grid, m2, own_cues, own_grid)
    if not own_cues:
        originals.remember(path, cfg, "serato", hashlib.sha1(existing(mutagen.File(str(path)))).hexdigest())


def _write(f, path: Path, a: Analysis, grid: bytes, m2: bytes, own_cues: bool, own_grid: bool) -> None:
    if isinstance(f, FLAC):
        f["SERATO_ANALYSIS"] = vorbis_value("Serato Analysis", ANALYSIS)
        if not own_grid:
            f["SERATO_BEATGRID"] = vorbis_value("Serato BeatGrid", grid)
        if not own_cues:
            f["SERATO_MARKERS_V2"] = vorbis_value("Serato Markers2", m2)
        f.save()
        return
    if isinstance(f, MP4):
        def ff(name, field_name, data):
            f[f"----:com.serato.dj:{name}"] = [MP4FreeForm(vorbis_value(field_name, data).encode())]
        ff("analysisVersion", "Serato Analysis", ANALYSIS)
        if not own_grid:
            ff("beatgrid", "Serato BeatGrid", grid)
        if not own_cues:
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
    if not own_grid:
        geob("Serato Autotags", autotags_bytes(a.bpm))
        geob("Serato BeatGrid", grid)
    if not own_cues:
        geob("Serato Markers2", m2)
    f.save()
