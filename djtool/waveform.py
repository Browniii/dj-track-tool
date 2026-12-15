"""Three-band waveform (bass / mids / highs) for the app, 150 columns per second like club players."""
from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np

from .util import file_id, require

SR = 22050
RATE = 150                    # columns per second
HOP = SR // RATE              # 147 samples
CHUNK = HOP * RATE * 60       # one minute at a time keeps memory small
PAD = HOP * 30                # overlap so the filters have no seams


def _bands(x: np.ndarray) -> list[np.ndarray]:
    """Split into <150 Hz, 150-2500 Hz and >2500 Hz with soft edges."""
    spec = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / SR)
    low = 1 / (1 + (f / 150) ** 8)
    high = 1 - 1 / (1 + (f / 2500) ** 8)
    return [np.fft.irfft(spec * g, len(x)) for g in (low, 1 - low - high, high)]


def bands(audio: np.ndarray) -> np.ndarray:
    """uint8 array (columns, 3): peak level of each band, relative to the loudest one."""
    cols = len(audio) // HOP
    out = np.zeros((cols, 3), dtype=np.float32)
    for start in range(0, cols * HOP, CHUNK):
        end = min(cols * HOP, start + CHUNK)
        a, b = max(0, start - PAD), min(len(audio), end + PAD)
        for i, band in enumerate(_bands(audio[a:b])):
            part = np.abs(band[start - a:end - a])
            out[start // HOP:end // HOP, i] = part.reshape(-1, HOP).max(axis=1)
    peak = float(out.max()) if cols else 0.0
    return (out / peak * 255).astype(np.uint8) if peak > 0 else out.astype(np.uint8)


def get(path: Path, cfg) -> bytes:
    """Waveform as raw bytes (low, mid, high, low, mid, high...). Cached per file and change time."""
    path = Path(path)
    cache = cfg.library / "waveforms" / f"{file_id(path)}-{int(path.stat().st_mtime)}.bin"
    if cache.exists():
        return cache.read_bytes()
    exe = require("ffmpeg", cfg["tools"].get("ffmpeg"))
    proc = subprocess.run([exe, "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=600)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode("utf-8", "replace")[-400:])
    data = bands(np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768).tobytes()
    cache.parent.mkdir(parents=True, exist_ok=True)
    for old in cache.parent.glob(f"{file_id(path)}-*.bin"):
        old.unlink()
    cache.write_bytes(data)
    return data
