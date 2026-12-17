"""What the app shows about analyzed tracks. Built for thousands of them: each track's few
list fields are kept in one index file, so opening the app doesn't read every analysis."""
from __future__ import annotations

import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .. import keys as K
from ..models import Analysis
from ..tempo import SMALL, effective_bpm, section_bpm, shares
from ..util import read_json, to_windows_path, write_json

_ID = re.compile(r"^[0-9a-f]{16}$")
INDEX = 6                                        # raise when _summary changes, old index files are then rebuilt
SAVE_AFTER = 25                                  # changed tracks before the index file is written again


class _Library:
    """One analysis folder: id -> {"mtime", "path", "version", "row"}."""

    def __init__(self, root: Path):
        self.folder, self.file = root / "analysis", root / "index.json"
        self.lock = threading.RLock()
        self.missing: set[str] = set()
        self.unsaved = 0
        d = read_json(self.file)
        self.items: dict[str, dict] = d["tracks"] if isinstance(d, dict) and d.get("format") == INDEX else {}

    def put(self, tid: str, a: Analysis, mtime: float) -> dict:
        row = _summary(tid, a, mtime)
        with self.lock:
            self.items[tid] = {"mtime": mtime, "path": a.path, "version": a.version if a.grid else 0, "row": row}
            self.missing.discard(tid)
            self.unsaved += 1
        return row

    def refresh(self) -> None:
        """Match the index to the folder; only files that changed are read."""
        with self.lock:
            found = {}
            try:
                with os.scandir(self.folder) as it:
                    found = {e.name[:-5]: e.stat().st_mtime for e in it if e.name.endswith(".json")}
            except FileNotFoundError:
                pass
            for gone in self.items.keys() - found.keys():
                del self.items[gone]
                self.unsaved += 1
            for tid, mtime in found.items():
                if tid not in self.items or self.items[tid]["mtime"] != mtime:
                    d = read_json(self.folder / f"{tid}.json")
                    if d:
                        self.put(tid, Analysis.from_dict(d), mtime)
            if self.unsaved >= SAVE_AFTER:
                self.save()

    def save(self) -> None:
        with self.lock:
            if self.unsaved:
                write_json(self.file, {"format": INDEX, "tracks": self.items}, indent=None)
                self.unsaved = 0


_open: dict[str, _Library] = {}
_open_lock = threading.Lock()


def _library(cfg) -> _Library:
    with _open_lock:
        key = str(cfg.library)
        if key not in _open:
            _open[key] = _Library(cfg.library)
        return _open[key]


def load(cfg, tid: str) -> Analysis | None:
    """An analyzed track by id. Ids are the only way the page can name a file."""
    if not _ID.match(tid or ""):
        return None
    d = read_json(cfg.library / "analysis" / f"{tid}.json")
    return Analysis.from_dict(d) if d and Path(d["path"]).exists() else None


def _key(key: str) -> dict:
    return {"camelot": K.to_camelot(key), "openkey": K.to_openkey(key), "musical": K.to_musical(key)}


def _summary(tid: str, a: Analysis, added: float) -> dict:
    return {
        "id": tid, "artist": a.artist, "title": a.title or Path(a.path).stem, "duration": round(a.duration, 2),
        "format": Path(a.path).suffix.lstrip(".").upper(),
        "bpm": a.bpm, "bpm_min": a.bpm_min, "bpm_max": a.bpm_max, "variable": a.variable_tempo,
        "tempos": [t for i, t in enumerate(shares(a.grid, a.duration)) if i == 0 or t[1] >= SMALL], "tempo_sure": "bpm" in a.edits or a.tempo.get("sure", True),
        "key": _key(a.key), "energy": a.energy_level, "energy_score": a.energy_score, "lufs": a.loudness.get("lufs"),
        "genres": a.genres, "moods": a.moods, "drops": len(a.drops), "added": added,
        "lossless": a.quality.get("lossless"), "kbps": a.quality.get("kbps", 0), "fake": a.quality.get("fake"),
    }


# every key in wheel order, for the key filter
KEYS = [_key(f"{n}{side}") for n in range(1, 13) for side in "AB"]


def tracks(cfg) -> list[dict]:
    """The list, newest first, without tracks whose file is known to be gone."""
    lib = _library(cfg)
    lib.refresh()
    with lib.lock:
        rows = [i["row"] if i["version"] >= Analysis.version else {**i["row"], "old": True}
                for tid, i in lib.items.items() if tid not in lib.missing]
    return sorted(rows, key=lambda t: -t["added"])


def outdated(cfg) -> list[str]:
    """Files analyzed by an older version, which may have a worse tempo or sections."""
    lib = _library(cfg)
    lib.refresh()
    with lib.lock:
        return [i["path"] for tid, i in lib.items.items() if i["version"] < Analysis.version and tid not in lib.missing]


def add(cfg, a: Analysis) -> dict:
    """Put a track that was just analyzed into the index; returns its row."""
    from ..analysis import store_path
    f = store_path(cfg, Path(a.path))
    thumb_path(cfg, f.stem).unlink(missing_ok=True)      # its cover may have changed
    return _library(cfg).put(f.stem, a, f.stat().st_mtime)


def paths_of(cfg, ids) -> list[str]:
    """The files of these tracks, without reading every analysis."""
    lib = _library(cfg)
    lib.refresh()
    with lib.lock:
        return [lib.items[i]["path"] for i in ids if i in lib.items]


def keep(cfg, a: Analysis) -> dict:
    """Save a track whose details changed. It keeps its place in the list."""
    from ..analysis import store_path
    f = store_path(cfg, Path(a.path))
    added = f.stat().st_mtime
    write_json(f, a.to_dict(), indent=None)
    os.utime(f, (added, added))
    return add(cfg, a)


def remove(cfg, ids) -> list[str]:
    """Take tracks off the list. The music file isn't touched; the analysis moves to "removed", so it can come back."""
    gone = cfg.library / "removed"
    gone.mkdir(parents=True, exist_ok=True)
    lib, out = _library(cfg), []
    with lib.lock:
        for tid in filter(_ID.match, ids):
            try:
                (cfg.library / "analysis" / f"{tid}.json").replace(gone / f"{tid}.json")
            except FileNotFoundError:
                continue
            thumb_path(cfg, tid).unlink(missing_ok=True)
            if lib.items.pop(tid, None):
                lib.unsaved += 1
            out.append(tid)
        lib.save()
    return out


def bring_back(cfg, ids) -> list[str]:
    """Undo `remove`."""
    out = []
    for tid in filter(_ID.match, ids):
        f, to = cfg.library / "removed" / f"{tid}.json", cfg.library / "analysis" / f"{tid}.json"
        if f.exists() and not to.exists():
            f.replace(to)
            out.append(tid)
    return out


def thumb_path(cfg, tid: str) -> Path:
    return cfg.library / "thumbs" / f"{tid}.jpg"


def save(cfg) -> None:
    _library(cfg).save()


def analyzed(cfg) -> set[str]:
    """Ids of tracks that don't need analyzing again."""
    lib = _library(cfg)
    lib.refresh()
    with lib.lock:
        return {tid for tid, i in lib.items.items() if i["version"] >= Analysis.version}


def check_files(cfg) -> bool:
    """Look whether the music files still exist. Slow on Windows drives, so it runs in the background.
    True when something changed."""
    lib = _library(cfg)
    with lib.lock:
        paths = {tid: i["path"] for tid, i in lib.items.items()}
    with ThreadPoolExecutor(16) as pool:
        missing = {tid for tid, ok in zip(paths, pool.map(os.path.exists, paths.values())) if not ok}
    with lib.lock:
        changed, lib.missing = missing != lib.missing, missing
    return changed


def detail(tid: str, a: Analysis) -> dict:
    d = _summary(tid, a, 0)
    d["sections"] = [{"start": s.start, "end": s.end, "label": s.label, "key": _key(s.key or a.key),
                      "energy": s.energy, "drop": s.is_drop, "bpm": section_bpm(a.grid, s.start, s.end)} for s in a.sections]
    d["key_regions"] = [{"start": r.start, "end": r.end, "key": _key(r.key)} for r in a.key_regions]
    # the same grid every DJ program gets: straight lines between markers
    d["grid"] = [{"time": m.time, "bpm": effective_bpm(a.grid, i), "bar_beat": m.bar_beat, "meter": m.meter}
                 for i, m in enumerate(a.grid)]
    d["edited"] = list(a.edits)
    d["path"] = to_windows_path(a.path)
    d["meta"] = {k: v for k, v in a.meta.items() if v and isinstance(v, (str, int, float))}
    d["loudness"] = a.loudness
    d["tempo"] = a.tempo
    d["score"] = a.quality.get("score")
    d["checks"] = a.identity.get("verify", {}).get("checks", [])
    d["source"] = a.identity.get("source", "")
    return d
