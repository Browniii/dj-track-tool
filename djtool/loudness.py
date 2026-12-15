"""Volume levels: EBU R128 loudness measured with ffmpeg's loudnorm filter,
written as ReplayGain 2.0 tags (the audio itself is never changed)."""
from __future__ import annotations

import json
import re
from pathlib import Path

from .util import require, run

RG_REFERENCE = -18.0   # ReplayGain 2.0 reference loudness (LUFS)


def parse_loudnorm(stderr: str) -> dict:
    """Pull the JSON block loudnorm prints at the end of ffmpeg's log."""
    blocks = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr, re.S)
    if not blocks:
        raise RuntimeError("ffmpeg loudnorm printed no measurements")
    d = json.loads(blocks[-1])
    return {"lufs": float(d["input_i"]), "true_peak_db": float(d["input_tp"]),
            "lra": float(d["input_lra"]), "threshold": float(d["input_thresh"])}


def measure(path: str | Path, cfg=None) -> dict:
    exe = require("ffmpeg", (cfg or {}).get("tools", {}).get("ffmpeg") if cfg else None)
    proc = run([exe, "-hide_banner", "-nostats", "-i", str(path),
                "-af", "loudnorm=print_format=json", "-f", "null", "-"], timeout=600, check=False)
    m = parse_loudnorm(proc.stderr)
    m.update(replaygain(m["lufs"], m["true_peak_db"]))
    return m


def replaygain(lufs: float, true_peak_db: float) -> dict:
    return {"rg_gain_db": round(RG_REFERENCE - lufs, 2),
            "rg_peak": round(10 ** (true_peak_db / 20), 6)}
