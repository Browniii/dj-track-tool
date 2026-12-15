"""Energy: a Low / Medium / High rating per track, energy per section, and drops.

Section energy comes from loudness and bass (kick + sub) level. Drops are found
bar by bar: the downbeat where the bass jumps in and stays among the loudest
parts of the track. Section boundaries are then moved onto (or split at) each drop.

The track rating mixes Essentia's mood models (danceable, aggressive, party,
relaxed), tempo and loudness. Without the models it uses tempo and loudness only.
"""
from __future__ import annotations

import numpy as np

from .models import Section

FRAME, HOP = 4096, 2048


def frame_features(audio: np.ndarray, sr: int = 44100) -> tuple[np.ndarray, np.ndarray, float]:
    """Per-frame loudness (dB RMS) and bass level (dB, 30-150 Hz). Returns (rms_db, bass_db, fps)."""
    audio = np.asarray(audio, dtype=np.float32)
    n = max(0, 1 + (len(audio) - FRAME) // HOP)
    if n == 0:
        return np.zeros(0), np.zeros(0), sr / HOP
    win = np.hanning(FRAME).astype(np.float32)
    freqs = np.fft.rfftfreq(FRAME, 1 / sr)
    band = (freqs >= 30) & (freqs <= 150)
    rms = np.empty(n, dtype=np.float32)
    bass = np.empty(n, dtype=np.float32)
    for c in range(0, n, 512):                       # chunks keep memory small
        idx = np.arange(c, min(n, c + 512))
        frames = np.lib.stride_tricks.sliding_window_view(audio, FRAME)[idx * HOP]
        rms[idx] = np.sqrt(np.mean(frames ** 2, axis=1))
        spec = np.abs(np.fft.rfft(frames * win, axis=1)) ** 2
        bass[idx] = spec[:, band].sum(axis=1) / (win ** 2).sum()
    to_db = lambda x: 10 * np.log10(np.maximum(x, 1e-10))  # noqa: E731
    return to_db(rms ** 2), to_db(bass), sr / HOP


def _seg_stat(x: np.ndarray, fps: float, start: float, end: float, q: float = 75) -> float:
    a, b = int(start * fps), max(int(start * fps) + 1, int(end * fps))
    seg = x[a:b]
    return float(np.percentile(seg, q)) if len(seg) else float("nan")


def section_energy(sections: list[Section], rms_db, bass_db, fps) -> list[tuple[float, float]]:
    """Fill Section.energy (0..1 within the track). Returns raw (loud dB, bass dB) per section."""
    raw = [(_seg_stat(rms_db, fps, s.start, s.end, 60), _seg_stat(bass_db, fps, s.start, s.end, 60))
           for s in sections]
    loud = np.array([r[0] for r in raw])
    bass = np.array([r[1] for r in raw])

    def norm(v, span_min):
        lo, hi = np.nanmin(v), np.nanmax(v)
        return np.clip((v - lo) / max(hi - lo, span_min), 0, 1)
    e = 0.5 * norm(loud, 6.0) + 0.5 * norm(bass, 9.0)
    for s, val in zip(sections, e):
        s.energy = round(float(np.nan_to_num(val)), 3)
    return raw


def find_drop_times(downbeats: list[float], rms_db, bass_db, fps, min_bass_jump: float = 4.0,
                    min_gap_bars: int = 16) -> list[float]:
    """Downbeats where the bass comes in hard and stays: bass over the next 4 bars
    is >= min_bass_jump dB above the 2 bars before, and among the loudest bars of
    the track. Works on bars, so it doesn't depend on where sections were cut."""
    db = np.asarray(downbeats, dtype=float)
    if len(db) < 8:
        return []
    bars = list(zip(db[:-1], db[1:]))
    bb = np.array([_seg_stat(bass_db, fps, a, b, 50) for a, b in bars])
    rr = np.array([_seg_stat(rms_db, fps, a, b, 50) for a, b in bars])
    loud_bass, loud_rms = np.nanpercentile(bb, 60), np.nanpercentile(rr, 50)
    cands = []
    for i in range(2, len(bars) - 3):
        pre = np.nanmean(bb[i - 2:i])
        post = np.nanmean(bb[i:i + 4])
        if post - pre >= min_bass_jump and post >= loud_bass and np.nanmean(rr[i:i + 4]) >= loud_rms:
            cands.append((post - pre, i))
    picked: list[int] = []
    for jump, i in sorted(cands, reverse=True):              # strongest first, keep them apart
        if all(abs(i - j) >= min_gap_bars for j in picked):
            picked.append(i)
    return [float(bars[i][0]) for i in sorted(picked)]


def apply_drops(sections: list[Section], drop_times: list[float], bar: float, min_energy: float = 0.5) -> list[int]:
    """Mark the section each drop starts. A drop within 2 bars of a boundary moves
    that boundary onto the drop; otherwise the section is split at the drop."""
    for t in drop_times:
        k = min(range(len(sections)), key=lambda j: abs(sections[j].start - t))
        if abs(sections[k].start - t) <= 2 * bar + 1e-6 and k > 0:
            sections[k - 1].end = sections[k].start = round(t, 3)
            sections[k].is_drop = True
            continue
        k = next((j for j, s in enumerate(sections) if s.start <= t < s.end), None)
        if k is None:
            continue
        s = sections[k]
        if t - s.start < bar:                                 # first section, drop right at its start
            s.is_drop = True
            continue
        new = Section(start=round(t, 3), end=s.end, label=s.label, key=s.key, key_strength=s.key_strength,
                      energy=max(s.energy, min_energy), is_drop=True)
        s.end = round(t, 3)
        sections.insert(k + 1, new)
    # a drop cut off after a few bars by a phrase boundary continues into the next section
    i = 0
    while i < len(sections) - 1:
        cur, nxt = sections[i], sections[i + 1]
        if cur.is_drop and not nxt.is_drop and cur.end - cur.start < 4 * bar - 1e-6:
            cur.end = nxt.end
            sections.pop(i + 1)
        else:
            i += 1
    return [i for i, s in enumerate(sections) if s.is_drop]


def label_sections(sections: list[Section], drops: list[int], from_phrases: bool,
                   rename_drops: bool = True) -> None:
    """Name drops ("Drop 1"...). For plain 16-bar phrases (no All-In-One), also
    name the rest by energy: Intro / Build / Break / Main / Outro."""
    for n, i in enumerate(drops, 1):
        sections[i].is_drop = True
        if rename_drops:
            sections[i].label = f"Drop {n}"
    if not from_phrases:
        return
    # quiet phrases before the first loud part are all intro, after the last one all outro
    def loud(x):
        return x.is_drop or x.energy >= 0.6
    first = next((i for i, x in enumerate(sections) if loud(x)), None)
    last_loud = max((i for i, x in enumerate(sections) if loud(x)), default=None)
    if first is not None and first > 1:
        merge_end = first - (1 if first in drops else 0)    # keep the phrase right before a drop as Build
        if merge_end > 1:
            sections[0].end = sections[merge_end - 1].end
            del sections[1:merge_end]
            drops[:] = [d - (merge_end - 1) for d in drops]
            last_loud = last_loud - (merge_end - 1)
    if last_loud is not None and last_loud < len(sections) - 2:
        sections[last_loud + 1].end = sections[-1].end
        del sections[last_loud + 2:]
    count: dict[str, int] = {}
    last = len(sections) - 1
    for i, s in enumerate(sections):
        if s.is_drop:
            continue
        nxt_drop = i + 1 in drops
        if i == 0 and s.energy < 0.6:
            name = "Intro"
        elif i == last and s.energy < 0.6:
            name = "Outro"
        elif nxt_drop:
            name = "Build"
        elif s.energy < 0.45:
            name = "Break"
        else:
            name = "Main"
        count[name] = count.get(name, 0) + 1
        s.label = name if name in ("Intro", "Outro") else f"{name} {count[name]}"


def track_level(moods_ml: dict, bpm: float, lufs: float | None, cfg_energy: dict) -> tuple[str, float]:
    """Low / Medium / High plus the 0..1 score behind it."""
    def m(*names):
        for n in names:
            if n in moods_ml:
                return float(moods_ml[n])
        return None
    tempo = float(np.clip((bpm - 90) / 50, 0, 1)) if bpm else 0.5
    loud = float(np.clip((lufs + 16) / 8, 0, 1)) if lufs is not None else 0.5
    dance, aggr, party, relax = m("danceable", "danceability"), m("aggressive"), m("party"), m("relaxed")
    parts = [(0.35, dance), (0.30, aggr), (0.20, party), (0.15, None if relax is None else 1 - relax)]
    have = [(w, v) for w, v in parts if v is not None]
    if have:
        ml = sum(w * v for w, v in have) / sum(w for w, _ in have)
        score = 0.6 * ml + 0.25 * tempo + 0.15 * loud
    else:
        score = 0.6 * tempo + 0.4 * loud
    hi, lo = cfg_energy.get("high", 0.6), cfg_energy.get("low", 0.35)
    level = "High" if score >= hi else "Low" if score < lo else "Medium"
    return level, round(score, 3)
