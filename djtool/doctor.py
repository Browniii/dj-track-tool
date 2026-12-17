"""What's installed and filled in. Used by `djtool doctor` and the app's Setup page."""
from __future__ import annotations

import importlib.util

from . import backends as B
from .util import run, which

PROGRAMS = (("ffmpeg", "ffmpeg"), ("ffprobe", "ffprobe"), ("fpcalc", "fpcalc"), ("fakeflac-go", "fakeflac"),
            ("yt-dlp", "yt_dlp"), ("spotdl", "spotdl"), ("allin1", "allin1"))
LIBRARIES = ("beat_this", "essentia", "mutagen", "pyrekordbox", "acoustid", "rapidfuzz")


def _row(name: str, ok, note: str = "", optional: bool = False) -> dict:
    return {"name": name, "ok": bool(ok), "note": note, "optional": optional}


def _library(mod: str, quick: bool) -> dict:
    if quick:                                   # only look for it; importing torch/essentia takes seconds
        return _row(mod, importlib.util.find_spec(mod) is not None)
    try:
        __import__(mod)
        return _row(mod, True)
    except Exception as e:  # noqa: BLE001
        return _row(mod, False, type(e).__name__)


def checkup(cfg, quick: bool = False) -> list[dict]:
    """Groups of {name, ok, note, optional}."""
    programs = []
    for exe, key in PROGRAMS:
        p = which(exe, cfg["tools"].get(key))
        programs.append(_row(exe, p, p or ""))
    p = which("sockseek", cfg["soulseek"].get("sockseek_path") or None)
    # start it for real: it can be installed and still crash when a system library is missing
    works = bool(p) and run([p, "--version"], timeout=30, check=False).returncode == 0
    programs.append(_row("sockseek", works, p if works else "installed but won't start, run Setup again" if p else ""))
    from . import sources
    s_ok, s_note = sources.status(cfg)
    programs.append(_row("alt_sources", s_ok, s_note, optional=True))

    libraries = [_library(m, quick) for m in LIBRARIES]
    have = (B.models_dir(cfg) / f"{B.EFFNET}.pb").exists()
    libraries.append(_row("genre/mood models", have, "" if have else "run: djtool models"))

    s, d = cfg["soulseek"], cfg["databases"]
    settings = [_row("soulseek login", s["username"] and s["password"]),
                _row("music_dir", cfg["music_dir"], cfg["music_dir"])]
    for k in ("acoustid_key", "lastfm_key", "discogs_token"):
        settings.append(_row(k, d.get(k), "" if d.get(k) else "(optional)", optional=True))
    settings.append(_row("engine_library", cfg["export"].get("engine_library"), "(only for Engine DJ)", optional=True))
    return [{"title": "Programs", "rows": programs}, {"title": "Python libraries", "rows": libraries},
            {"title": "Settings", "rows": settings}]
