"""Engine DJ: write the dynamic beatgrid and section cues straight into the
Engine library database (Engine Library/Database2/m.db).

Engine's XML/rekordbox import only keeps one tempo per track, so this is the only
way to get a variable grid into Engine. Tracks must already be in Engine's
collection (drag them in and let Engine analyze once); this then replaces the
grid and fills empty hot cue pads. Close Engine DJ first. A backup of m.db is made
on every run.

Blob layouts follow libdjinterop (src/djinterop/engine/v2/beat_data_blob.cpp,
quick_cues_blob.cpp): zlib with a 4-byte big-endian length prefix; header
values big-endian, beatgrid markers little-endian.
"""
from __future__ import annotations

import datetime as dt
import shutil
import sqlite3
import struct
import zlib
from pathlib import Path

from ..models import Analysis
from ..tempo import beats_between
from ..util import log, to_local_path
from . import cue_name, hot_cue_sections, section_color


# --------------------------------------------------------------- blobs ---

def qcompress(raw: bytes) -> bytes:
    return struct.pack(">i", len(raw)) + zlib.compress(raw)


def quncompress(blob: bytes | None) -> bytes:
    if not blob or len(blob) < 4 or struct.unpack(">i", blob[:4])[0] == 0:
        return b""
    return zlib.decompress(blob[4:])


def decode_beatdata(blob: bytes) -> dict:
    raw = quncompress(blob)
    sr, samples = struct.unpack(">dd", raw[:16])
    is_set = raw[16]
    pos = 17
    grids = []
    for _ in range(2):
        (n,) = struct.unpack(">q", raw[pos:pos + 8])
        pos += 8
        g = []
        for _ in range(n):
            off, beat, nbeats, unk = struct.unpack("<dqii", raw[pos:pos + 24])
            g.append({"sample_offset": off, "beat_number": beat, "number_of_beats": nbeats, "unknown": unk})
            pos += 24
        grids.append(g)
    return {"sample_rate": sr, "samples": samples, "is_set": is_set,
            "default": grids[0], "adjusted": grids[1], "extra": raw[pos:]}


def encode_beatdata(d: dict) -> bytes:
    out = bytearray(struct.pack(">dd", d["sample_rate"], d["samples"]))
    out += bytes([d["is_set"]])
    for g in (d["default"], d["adjusted"]):
        out += struct.pack(">q", len(g))
        for m in g:
            out += struct.pack("<dqii", m["sample_offset"], m["beat_number"], m["number_of_beats"], m["unknown"])
    out += d.get("extra", b"")
    return qcompress(bytes(out))


def grid_markers(a: Analysis, sample_rate: float, unknown: int = 0) -> list[dict]:
    """Engine needs at least two markers; the last one has number_of_beats = 0."""
    m = a.grid
    out, beat = [], 0
    for k, mk in enumerate(m):
        n = beats_between(m, k)
        out.append({"sample_offset": mk.time * sample_rate, "beat_number": beat,
                    "number_of_beats": n, "unknown": unknown})
        beat += n
    last = m[-1]
    tail = int((a.duration - last.time) * last.bpm / 60.0)
    out[-1]["number_of_beats"] = tail
    out.append({"sample_offset": (last.time + tail * 60.0 / last.bpm) * sample_rate,
                "beat_number": beat + tail, "number_of_beats": 0, "unknown": unknown})
    return out


def decode_quickcues(blob: bytes) -> dict:
    raw = quncompress(blob)
    if not raw:
        return {"cues": [], "adjusted_main": 0.0, "is_adjusted": 0, "default_main": 0.0, "extra": b""}
    (n,) = struct.unpack(">q", raw[:8])
    pos, cues = 8, []
    for _ in range(n):
        ln = raw[pos]
        label = raw[pos + 1:pos + 1 + ln].decode("utf-8", "replace")
        pos += 1 + ln
        (off,) = struct.unpack(">d", raw[pos:pos + 8])
        a, r, g, b = raw[pos + 8:pos + 12]
        pos += 12
        cues.append({"label": label, "sample_offset": off, "argb": (a, r, g, b)})
    adj, = struct.unpack(">d", raw[pos:pos + 8])
    is_adj = raw[pos + 8]
    dflt, = struct.unpack(">d", raw[pos + 9:pos + 17])
    return {"cues": cues, "adjusted_main": adj, "is_adjusted": is_adj, "default_main": dflt,
            "extra": raw[pos + 17:]}


def encode_quickcues(d: dict) -> bytes:
    out = bytearray(struct.pack(">q", len(d["cues"])))
    for c in d["cues"]:
        lab = c["label"].encode("utf-8")[:255]
        out += bytes([len(lab)]) + lab + struct.pack(">d", c["sample_offset"]) + bytes(c["argb"])
    out += struct.pack(">d", d["adjusted_main"]) + bytes([d["is_adjusted"]]) + struct.pack(">d", d["default_main"])
    out += d.get("extra", b"")
    return qcompress(bytes(out))


# ------------------------------------------------------------- database ---

def _db_path(cfg) -> Path:
    lib = cfg["export"].get("engine_library")
    if not lib:
        raise RuntimeError("Set export.engine_library in config.yaml (the 'Engine Library' folder).")
    p = Path(to_local_path(str(lib))).expanduser()
    db = p / "Database2" / "m.db"
    if not db.exists():
        raise RuntimeError(f"Engine database not found at {db}")
    return db


def write_all(analyses: list[Analysis], cfg) -> int:
    db = _db_path(cfg)
    backup = db.with_name(f"m.backup-{dt.datetime.now():%Y%m%d-%H%M%S}.db")
    shutil.copy2(db, backup)
    log.info("Engine: backup saved as %s", backup.name)
    con = sqlite3.connect(str(db))
    cols = {r[1] for r in con.execute("PRAGMA table_info(Track)")}
    if "beatData" not in cols:
        con.close()
        raise RuntimeError("This Engine database version isn't supported (no Track.beatData column).")
    updated = 0
    for a in analyses:
        if not a.grid:
            continue
        p = Path(a.path)
        size = p.stat().st_size if p.exists() else None
        q = "SELECT id, beatData, quickCues FROM Track WHERE filename = ?"
        args: list = [p.name]
        if size and "fileBytes" in cols:
            q += " AND (fileBytes = ? OR fileBytes IS NULL)"
            args.append(size)
        rows = con.execute(q, args).fetchall()
        if not rows:
            log.info("Engine: %s isn't in the Engine collection yet - add it in Engine first", p.name)
            continue
        for tid, bd_blob, qc_blob in rows:
            if not bd_blob:
                log.info("Engine: %s hasn't been analyzed by Engine yet - skipped", p.name)
                continue
            bd = decode_beatdata(bd_blob)
            sr = bd["sample_rate"] or a.sample_rate
            unk = bd["adjusted"][0]["unknown"] if bd["adjusted"] else 0
            bd["adjusted"] = grid_markers(a, sr, unk)
            bd["default"] = grid_markers(a, sr, unk)
            bd["is_set"] = 1
            sets = {"beatData": encode_beatdata(bd)}
            if "bpmAnalyzed" in cols:
                sets["bpmAnalyzed"] = float(a.bpm)
            if "isBeatGridLocked" in cols:
                sets["isBeatGridLocked"] = 1
            if qc_blob is not None and "quickCues" in cols:
                qc = decode_quickcues(qc_blob)
                cues = qc["cues"] + [{"label": "", "sample_offset": -1.0, "argb": (0, 0, 0, 0)}] * (8 - len(qc["cues"]))
                free = [i for i, c in enumerate(cues[:8]) if c["sample_offset"] < 0]
                for slot, s in zip(free, hot_cue_sections(a, len(free))):
                    r, g, b = section_color(s.label)
                    cues[slot] = {"label": cue_name(a, s, cfg), "sample_offset": s.start * sr, "argb": (0xFF, r, g, b)}
                qc["cues"] = cues[:8]
                sets["quickCues"] = encode_quickcues(qc)
            con.execute(f"UPDATE Track SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?",
                        [*sets.values(), tid])
            updated += 1
    con.commit()
    con.close()
    log.info("Engine: updated %d track(s)", updated)
    return updated
