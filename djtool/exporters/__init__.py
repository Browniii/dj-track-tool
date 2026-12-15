"""Writers for file tags and each DJ program's format."""
from __future__ import annotations

from .. import keys as K
from ..models import Analysis


def cue_name(a: Analysis, section, cfg) -> str:
    key = K.format_key(section.key or a.key_at(section.start), cfg["tags"]["key_notation"])
    name = cfg["export"]["cue_names"].format(label=section.label, key=key,
                                             bpm=f"{a.bpm_at(section.start):.0f}")
    return " ".join(name.split())[:50]


def key_summary(a: Analysis, cfg) -> str:
    notation = cfg["tags"]["key_notation"]
    if len(a.key_regions) <= 1:
        return K.format_key(a.key, notation)
    return "→".join(K.format_key(r.key, notation) for r in a.key_regions)


def section_summary(a: Analysis, cfg) -> str:
    notation = cfg["tags"]["key_notation"]
    out = []
    for s in a.sections:
        m, sec = divmod(int(s.start), 60)
        k = K.format_key(s.key, notation) if len(a.key_regions) > 1 else ""
        label = s.label.upper() if s.is_drop else s.label
        out.append(f"{m}:{sec:02d} {label}" + (f" {k}" if k else ""))
    return ", ".join(out)


def _fields(a: Analysis, cfg) -> dict:
    return {"keys": key_summary(a, cfg), "sections": section_summary(a, cfg),
            "bpm": f"{a.bpm_min:.0f}-{a.bpm_max:.0f} BPM" if a.variable_tempo else "",
            "genres": ", ".join(a.genres), "moods": ", ".join(a.moods),
            "energy": a.energy_level or "", "drops": drop_summary(a),
            "lufs": f"{a.loudness['lufs']:.1f} LUFS" if a.loudness.get("lufs") is not None else ""}


def drop_summary(a: Analysis) -> str:
    return ", ".join(f"{int(s.start // 60)}:{int(s.start % 60):02d}" for s in a.drops)


def grouping_text(a: Analysis, cfg) -> str:
    if not a.energy_level and "{energy}" in cfg["tags"]["grouping_format"]:
        return ", ".join(a.moods)
    return " ".join(cfg["tags"]["grouping_format"].format(**_fields(a, cfg)).split()).strip(" |")


def comment_text(a: Analysis, cfg) -> str:
    f = _fields(a, cfg)
    bpm = f["bpm"]
    txt = cfg["tags"]["comment_format"].format(**f)
    if bpm and "{bpm}" not in cfg["tags"]["comment_format"]:
        txt = f"{bpm} | {txt}"
    return " | ".join(p.strip() for p in txt.split("|") if p.strip())


# Colors for section cues (RGB), by label
SECTION_COLORS = {
    "Drop": (0xE0, 0x00, 0x00), "Build": (0xFF, 0x88, 0x00), "Main": (0xCC, 0x44, 0x00),
    "Intro": (0x00, 0x88, 0xCC), "Verse": (0x22, 0xAA, 0x44), "Chorus": (0xCC, 0x00, 0x88),
    "Break": (0x88, 0x00, 0xCC), "Bridge": (0xCC, 0x88, 0x00), "Inst": (0x00, 0xAA, 0xAA),
    "Solo": (0xCC, 0x44, 0x88), "Outro": (0x00, 0x55, 0x99), "Phrase": (0x77, 0x77, 0x77),
}


def section_color(label: str) -> tuple[int, int, int]:
    return SECTION_COLORS.get(label.split(" ")[0], (0xCC, 0xCC, 0x00))


def hot_cue_sections(a: Analysis, n: int = 8) -> list:
    """Pick up to n sections for hot cues: drops first, then the first section,
    builds/breaks/outro, then the rest - returned in time order."""
    secs = a.sections
    if len(secs) <= n:
        return list(secs)
    def prio(i_s):
        i, s = i_s
        if s.is_drop:
            return 0
        if i == 0:
            return 1
        if s.label.split(" ")[0] in ("Build", "Break", "Outro", "Bridge"):
            return 2
        return 3
    chosen = sorted(enumerate(secs), key=lambda x: (prio(x), x[0]))[:n]
    return [s for _, s in sorted(chosen, key=lambda x: x[0])]
