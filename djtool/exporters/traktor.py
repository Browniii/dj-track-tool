"""Traktor: an NML collection to import (File > Import Another Collection), or merge
into collection.nml directly.

Traktor Pro 4 FlexiGrids: several grid markers (CUE_V2 TYPE=4), tempo between two
markers is set by the whole number of beats between them - the same rule the
other exporters use, so the grids match. Traktor 3 only keeps one tempo per
track: there the first marker's BPM is used.
"""
from __future__ import annotations

import datetime as dt
import uuid
from pathlib import Path, PureWindowsPath
from xml.etree import ElementTree as ET

from .. import keys as K
from ..models import Analysis
from ..tempo import effective_bpm
from ..util import log, to_windows_path
from . import comment_text, cue_name, hot_cue_sections

PLAYLIST = "DJ Track Tool"


def _location(win_path: str) -> dict:
    p = PureWindowsPath(win_path)
    parts = p.parts[1:-1]                       # skip "D:\" and the file name
    return {"DIR": "/:" + "".join(f"{x}/:" for x in parts), "FILE": p.name,
            "VOLUME": p.drive, "VOLUMEID": p.drive}


def _primary_key(win_path: str) -> str:
    loc = _location(win_path)
    return f"{loc['VOLUME']}{loc['DIR']}{loc['FILE']}"


def entry_element(a: Analysis, cfg) -> ET.Element:
    win = to_windows_path(a.path)
    now = dt.datetime.now()
    e = ET.Element("ENTRY", {"MODIFIED_DATE": f"{now.year}/{now.month}/{now.day}",
                             "MODIFIED_TIME": str(now.hour * 3600 + now.minute * 60 + now.second),
                             "TITLE": a.title or Path(a.path).stem, "ARTIST": a.artist})
    ET.SubElement(e, "LOCATION", _location(win))
    m = a.meta or {}
    date = m.get("date", "")
    info = {"GENRE": ", ".join(a.genres), "COMMENT": comment_text(a, cfg)[:250],
            "KEY": K.format_key(a.key, cfg["tags"]["key_notation"]),
            "PLAYTIME": str(int(round(a.duration))), "PLAYTIME_FLOAT": f"{a.duration:.6f}",
            "LABEL": m.get("label") or a.db_tags.get("discogs", {}).get("label", ""),
            "MIX": m.get("mix", ""), "REMIXER": m.get("remixer", ""), "CATALOG_NO": m.get("catalog", ""),
            "RELEASE_DATE": "/".join(str(int(x)) for x in date.split("-")) if date[:4].isdigit() else ""}
    if m.get("album"):
        ET.SubElement(e, "ALBUM", {"TITLE": m["album"]})
    ET.SubElement(e, "INFO", {k: v for k, v in info.items() if v})
    ET.SubElement(e, "TEMPO", {"BPM": f"{a.bpm:.6f}", "BPM_QUALITY": "100.000000"})
    kv = K.traktor_key_value(a.key)
    if kv is not None:
        ET.SubElement(e, "MUSICAL_KEY", {"VALUE": str(kv)})
    for k, m in enumerate(a.grid):
        c = ET.SubElement(e, "CUE_V2", {"NAME": "AutoGrid" if k == 0 else f"Grid {k + 1}",
                                       "DISPL_ORDER": "0", "TYPE": "4",
                                       "START": f"{m.time * 1000:.6f}", "LEN": "0.000000",
                                       "REPEATS": "-1", "HOTCUE": "-1"})
        ET.SubElement(c, "GRID", {"BPM": f"{effective_bpm(a.grid, k):.6f}"})
    hot_list = hot_cue_sections(a, 8) if cfg["export"]["hot_cues"] else []
    for s in a.sections:
        hot = str(hot_list.index(s)) if s in hot_list else "-1"
        ET.SubElement(e, "CUE_V2", {"NAME": cue_name(a, s, cfg), "DISPL_ORDER": "0", "TYPE": "0",
                                    "START": f"{s.start * 1000:.6f}", "LEN": "0.000000",
                                    "REPEATS": "-1", "HOTCUE": hot})
    return e


def write_all(analyses: list[Analysis], cfg) -> Path:
    out = Path(cfg.path("traktor_nml", "export"))
    out.parent.mkdir(parents=True, exist_ok=True)
    nml = ET.Element("NML", {"VERSION": "20"})
    ET.SubElement(nml, "HEAD", {"COMPANY": "www.native-instruments.com", "PROGRAM": "Traktor"})
    ET.SubElement(nml, "MUSICFOLDERS")
    items = [a for a in analyses if a.grid]
    coll = ET.SubElement(nml, "COLLECTION", {"ENTRIES": str(len(items))})
    keys = []
    for a in items:
        coll.append(entry_element(a, cfg))
        keys.append(_primary_key(to_windows_path(a.path)))
    ET.SubElement(nml, "SETS", {"ENTRIES": "0"})
    pls = ET.SubElement(nml, "PLAYLISTS")
    root = ET.SubElement(pls, "NODE", {"TYPE": "FOLDER", "NAME": "$ROOT"})
    sub = ET.SubElement(root, "SUBNODES", {"COUNT": "1"})
    node = ET.SubElement(sub, "NODE", {"TYPE": "PLAYLIST", "NAME": PLAYLIST})
    pl = ET.SubElement(node, "PLAYLIST", {"ENTRIES": str(len(keys)), "TYPE": "LIST",
                                          "UUID": uuid.uuid4().hex})
    for k in keys:
        en = ET.SubElement(pl, "ENTRY")
        ET.SubElement(en, "PRIMARYKEY", {"TYPE": "TRACK", "KEY": k})
    ET.indent(nml, space="  ")
    data = ET.tostring(nml, encoding="unicode")
    out.write_text('<?xml version="1.0" encoding="UTF-8" standalone="no" ?>\n' + data, encoding="utf-8")
    log.info("Traktor NML: %d tracks -> %s", len(items), to_windows_path(out))
    return out
