"""ffprobe/ffmpeg wrappers."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .util import require, run

LOSSLESS_CODECS = {"flac", "alac", "pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_f32le",
                   "pcm_s16be", "pcm_s24be", "pcm_s32be", "wavpack", "ape"}


@dataclass
class AudioInfo:
    path: str
    duration: float
    codec: str
    sample_rate: int
    channels: int
    bit_rate: int          # bits/s (0 if unknown)
    bits_per_sample: int
    tags: dict

    @property
    def lossless(self) -> bool:
        return self.codec in LOSSLESS_CODECS or self.codec.startswith("pcm_")

    @property
    def kbps(self) -> int:
        return round(self.bit_rate / 1000) if self.bit_rate else 0


def probe(path: str | Path, cfg=None) -> AudioInfo:
    exe = require("ffprobe", (cfg or {}).get("tools", {}).get("ffprobe") if cfg else None)
    out = run([exe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
               "-select_streams", "a:0", str(path)]).stdout
    data = json.loads(out)
    st = (data.get("streams") or [{}])[0]
    fmt = data.get("format", {})
    tags = {k.lower(): v for k, v in {**fmt.get("tags", {}), **st.get("tags", {})}.items()}
    return AudioInfo(
        path=str(path),
        duration=float(st.get("duration") or fmt.get("duration") or 0),
        codec=st.get("codec_name", ""),
        sample_rate=int(st.get("sample_rate") or 0),
        channels=int(st.get("channels") or 0),
        bit_rate=int(st.get("bit_rate") or fmt.get("bit_rate") or 0),
        bits_per_sample=int(st.get("bits_per_raw_sample") or st.get("bits_per_sample") or 0),
        tags=tags,
    )


HALF = "volume=0.5"                # loud songs go over full scale when decoded; at half volume nothing is cut off


def to_wav(src: str | Path, dst: str | Path, sr: int | None = None, mono: bool = False,
           start: float | None = None, duration: float | None = None, cfg=None, half: bool = False) -> Path:
    """Decode anything ffmpeg can read to WAV (some tools only accept WAV)."""
    exe = require("ffmpeg", (cfg or {}).get("tools", {}).get("ffmpeg") if cfg else None)
    cmd = [exe, "-v", "error", "-y"]
    if start is not None:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(src)]
    if duration is not None:
        cmd += ["-t", f"{duration:.3f}"]
    if sr:
        cmd += ["-ar", str(sr)]
    if mono:
        cmd += ["-ac", "1"]
    if half:
        cmd += ["-af", HALF]
    cmd += ["-c:a", "pcm_s16le", str(dst)]
    run(cmd)
    return Path(dst)
