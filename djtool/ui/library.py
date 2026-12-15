"""What the app shows about analyzed tracks."""
from __future__ import annotations

import re
import threading
from pathlib import Path

from .. import keys as K
from ..models import Analysis
from ..tempo import effective_bpm
from ..util import read_json, to_windows_path

_ID = re.compile(r"^[0-9a-f]{16}$")
_cache: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()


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
        "id": tid, "artist": a.artist, "title": a.title or Path(a.path).stem, "duration": a.duration,
        "format": Path(a.path).suffix.lstrip(".").upper(),
        "bpm": a.bpm, "bpm_min": a.bpm_min, "bpm_max": a.bpm_max, "variable": a.variable_tempo,
        "key": _key(a.key), "key_changes": max(0, len(a.key_regions) - 1),
        "energy": a.energy_level, "energy_score": a.energy_score, "lufs": a.loudness.get("lufs"),
        "genres": a.genres, "moods": a.moods, "drops": len(a.drops), "added": added,
        "sections": [{"start": s.start, "end": s.end, "energy": s.energy, "drop": s.is_drop} for s in a.sections],
    }


def tracks(cfg) -> list[dict]:
    out = []
    with _lock:
        for f in (cfg.library / "analysis").glob("*.json"):
            mtime = f.stat().st_mtime
            hit = _cache.get(str(f))
            if not hit or hit[0] != mtime:
                d = read_json(f)
                if not d:
                    continue
                hit = (mtime, _summary(f.stem, Analysis.from_dict(d), mtime) | {"_path": d["path"]})
                _cache[str(f)] = hit
            if Path(hit[1]["_path"]).exists():
                out.append({k: v for k, v in hit[1].items() if k != "_path"})
    return sorted(out, key=lambda t: -t["added"])


def detail(tid: str, a: Analysis) -> dict:
    d = _summary(tid, a, 0)
    d["sections"] = [{"start": s.start, "end": s.end, "label": s.label, "key": _key(s.key or a.key),
                      "energy": s.energy, "drop": s.is_drop} for s in a.sections]
    d["key_regions"] = [{"start": r.start, "end": r.end, "key": _key(r.key)} for r in a.key_regions]
    # the same grid every DJ program gets: straight lines between markers
    d["grid"] = [{"time": m.time, "bpm": effective_bpm(a.grid, i), "bar_beat": m.bar_beat, "meter": m.meter}
                 for i, m in enumerate(a.grid)]
    d["path"] = to_windows_path(a.path)
    d["meta"] = {k: v for k, v in a.meta.items() if v and isinstance(v, (str, int, float))}
    d["loudness"] = a.loudness
    d["checks"] = a.identity.get("verify", {}).get("checks", [])
    d["source"] = a.identity.get("source", "")
    return d
