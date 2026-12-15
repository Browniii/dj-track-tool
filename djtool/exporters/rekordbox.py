"""Rekordbox: collection XML with dynamic beatgrid (one TEMPO per tempo region)
and section cues. Written with pyrekordbox.

Import in Rekordbox: Preferences > Advanced > Database > rekordbox xml > choose
the file, then in the browser open "rekordbox xml" and import the playlist
"DJ Track Tool". Beatgrids from XML are applied to tracks that are new to the
collection (Rekordbox keeps its own grid for tracks it already analyzed).
"""
from __future__ import annotations

from pathlib import Path

from pyrekordbox import RekordboxXml

from .. import keys as K
from ..models import Analysis
from ..tempo import effective_bpm
from ..util import log, to_windows_path
from . import comment_text, cue_name, grouping_text, hot_cue_sections, section_color

PLAYLIST = "DJ Track Tool"


def _kind(path: Path) -> str:
    return {".mp3": "MP3 File", ".flac": "FLAC File", ".wav": "WAV File", ".aiff": "AIFF File",
            ".aif": "AIFF File", ".m4a": "M4A File"}.get(path.suffix.lower(), "")


def write_all(analyses: list[Analysis], cfg) -> Path:
    out = Path(cfg.path("rekordbox_xml", "export"))
    out.parent.mkdir(parents=True, exist_ok=True)
    xml = RekordboxXml(name="rekordbox", version="6.8.5", company="AlphaTheta")
    ids = []
    for a in analyses:
        if not a.grid:
            continue
        p = Path(a.path)
        m = a.meta or {}
        kw = {
            "Name": a.title or p.stem, "Artist": a.artist, "Genre": ", ".join(a.genres),
            "Album": m.get("album", ""), "Label": m.get("label", ""), "Remixer": m.get("remixer", ""),
            "Mix": m.get("mix", ""), "Year": m.get("year", ""),
            "Kind": _kind(p), "Size": str(p.stat().st_size) if p.exists() else "0",
            "TotalTime": str(int(a.duration)), "AverageBpm": f"{a.bpm:.2f}",
            "Tonality": K.to_musical(a.key), "SampleRate": str(a.sample_rate),
            "Comments": comment_text(a, cfg)[:250], "Grouping": grouping_text(a, cfg),
        }
        kw = {k: v for k, v in kw.items() if v not in ("", None)}
        try:
            tr = xml.add_track(to_windows_path(p), **kw)
        except Exception as e:  # noqa: BLE001  (duplicates etc.)
            log.warning("Rekordbox XML: skipped %s: %s", p.name, e)
            continue
        ids.append(tr["TrackID"])
        for k, gm in enumerate(a.grid):
            tr.add_tempo(Inizio=round(gm.time, 3), Bpm=round(effective_bpm(a.grid, k), 2),
                         Metro=f"{gm.meter}/4", Battito=gm.bar_beat)
        for s in a.sections:                                                       # memory cues
            tr.add_mark(Name=cue_name(a, s, cfg), Type="cue", Start=round(s.start, 3), Num=-1)
        for i, s in enumerate(hot_cue_sections(a, 8) if cfg["export"]["hot_cues"] else []):
            hot = tr.add_mark(Name=cue_name(a, s, cfg), Type="cue", Start=round(s.start, 3), Num=i)
            r, g, b = section_color(s.label)
            try:  # colour attributes aren't in pyrekordbox's helper, set them directly
                for attr, val in (("Red", r), ("Green", g), ("Blue", b)):
                    hot._element.set(attr, str(val))
            except AttributeError:
                pass
    try:
        pl = xml.add_playlist(PLAYLIST)
        for tid in ids:
            pl.add_track(tid)
    except Exception as e:  # noqa: BLE001
        log.warning("Rekordbox XML: couldn't add playlist: %s", e)
    xml.save(str(out))
    log.info("Rekordbox XML: %d tracks -> %s", len(ids), to_windows_path(out))
    return out
