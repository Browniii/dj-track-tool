"""Turn detected beat times into a DJ beatgrid with tempo-change markers.

Beat trackers give one timestamp per beat. DJ software wants a few grid markers,
each with a BPM that stays constant until the next marker. This module:
  1. fixes double/half tempo so the result lands in the configured BPM range,
  2. splits the track where the tempo really changes (not on jitter),
  3. fits each stretch with least squares so the grid doesn't drift,
  4. falls back to one marker per bar where the tempo drifts continuously
     (live drummers, rubato intros),
  5. optionally rounds 127.98 -> 128.00 when the rounded grid still fits.
"""
from __future__ import annotations

import numpy as np

from .models import GridMarker


def _median_filter(x: np.ndarray, k: int) -> np.ndarray:
    if len(x) < 3:
        return x.copy()
    k = max(1, k | 1)
    pad = k // 2
    xp = np.pad(x, pad, mode="edge")
    return np.array([np.median(xp[i:i + k]) for i in range(len(x))])


def fix_octave(beats: np.ndarray, downbeats: np.ndarray, lo: float, hi: float):
    """Double or halve the beat rate if the median tempo falls outside [lo, hi]."""
    if len(beats) < 4:
        return beats, downbeats
    bpm = 60.0 / np.median(np.diff(beats))
    if bpm < lo and bpm * 2 <= hi * 1.05:
        mids = (beats[:-1] + beats[1:]) / 2
        beats = np.sort(np.concatenate([beats, mids]))
    elif bpm > hi and bpm / 2 >= lo * 0.95:
        # keep the phase that contains the downbeats
        db = set(np.round(downbeats, 3))
        even = sum(1 for b in beats[0::2] if round(b, 3) in db)
        odd = sum(1 for b in beats[1::2] if round(b, 3) in db)
        beats = beats[0::2] if even >= odd else beats[1::2]
    return beats, downbeats


def bar_positions(beats: np.ndarray, downbeats: np.ndarray) -> tuple[np.ndarray, int]:
    """Position (1..meter) of every beat, and the meter."""
    n = len(beats)
    if n == 0:
        return np.array([], dtype=int), 4
    if len(downbeats) >= 2:
        idx = np.searchsorted(beats, downbeats - 0.07)
        idx = idx[(idx < n)]
        gaps = np.diff(idx)
        meter = int(np.bincount(gaps[gaps > 0]).argmax()) if len(gaps) and gaps.max() > 0 else 4
        meter = meter if 2 <= meter <= 7 else 4
        first = int(idx[0]) if len(idx) else 0
    else:
        meter, first = 4, 0
    pos = ((np.arange(n) - first) % meter) + 1
    return pos.astype(int), meter


def _fit(times: np.ndarray, idx: np.ndarray) -> tuple[float, float, float]:
    """Least-squares grid: time = t0 + period * idx. Returns (t0, period, rms error)."""
    A = np.vstack([np.ones_like(idx, dtype=float), idx.astype(float)]).T
    (t0, period), *_ = np.linalg.lstsq(A, times, rcond=None)
    rms = float(np.sqrt(np.mean((A @ np.array([t0, period]) - times) ** 2)))
    return float(t0), float(period), rms


def _sse(times: np.ndarray, a: int, b: int) -> float:
    if b - a < 3:
        return 0.0
    _, _, rms = _fit(times[a:b], np.arange(a, b))
    return rms * rms * (b - a)


def _refine_splits(beats: np.ndarray, pos: np.ndarray, meter: int, splits: list[int]) -> list[int]:
    """Move each rough split to the beat where two straight-line grids fit best
    (prefer a downbeat when it's nearly as good), and drop splits that don't help."""
    out = [splits[0]]
    for k in range(1, len(splits) - 1):
        a, c, b = out[-1], splits[k], splits[k + 1]
        lo, hi = max(a + 3, c - 3 * meter), min(b - 3, c + 3 * meter)
        if lo >= hi:
            continue
        errs = {j: _sse(beats, a, j) + _sse(beats, j, b) for j in range(lo, hi + 1)}
        best = min(errs, key=errs.get)
        downs = [j for j in errs if pos[j] == 1 and errs[j] <= errs[best] * 1.5 + 1e-6]
        j = min(downs, key=lambda x: abs(x - best)) if downs else best
        if _sse(beats, a, b) > errs[j] * 1.5 + 1e-6:      # the split must actually help
            out.append(j)
    out.append(splits[-1])
    return out


def _round_bpm(bpm: float) -> float:
    for step, tol in ((1.0, 0.06), (0.5, 0.03)):
        r = round(bpm / step) * step
        if abs(bpm - r) <= tol:
            return r
    return round(bpm, 2)


def build_grid(beats, downbeats, bpm_range=(70, 180), tolerance_pct=0.6,
               round_bpm=True, drift_rms=0.025) -> tuple[list[GridMarker], dict]:
    beats = np.asarray(beats, dtype=float)
    downbeats = np.asarray(downbeats, dtype=float)
    if len(beats) < 8:
        return [], {"bpm": 0.0, "bpm_min": 0.0, "bpm_max": 0.0, "variable": False}
    beats, downbeats = fix_octave(beats, downbeats, *bpm_range)
    pos, meter = bar_positions(beats, downbeats)
    ibi = np.diff(beats)
    local = 60.0 / _median_filter(ibi, 9)

    # 1) split where the smoothed tempo departs from the running region's median
    splits = [0]
    start, i, run_len = 0, 1, 0
    while i < len(local):
        ref = np.median(local[start:max(start + 1, i)])
        if abs(local[i] - ref) / ref * 100 > tolerance_pct:
            run_len += 1
            if run_len >= 4:                        # sustained change, not jitter
                cut = i - run_len + 1
                # move the cut to the nearest downbeat
                db = [j for j in range(max(start + 1, cut - meter), min(len(beats) - 1, cut + meter) + 1)
                      if pos[j] == 1]
                cut = min(db, key=lambda j: abs(j - cut)) if db else cut
                if cut - start >= meter * 2:
                    splits.append(cut)
                    start = cut
                run_len = 0
        else:
            run_len = 0
        i += 1
    splits.append(len(beats))
    splits = _refine_splits(beats, pos, meter, splits)

    # 2) fit each region; very unsteady regions get one marker per bar
    regions: list[tuple[int, float, float]] = []       # (start beat idx, t0 at that beat, period)
    for a, b in zip(splits[:-1], splits[1:]):
        idx = np.arange(a, b)
        t0, period, rms = _fit(beats[a:b], idx)
        if rms > drift_rms and b - a > meter * 2:
            bar_starts = [j for j in range(a, b) if pos[j] == 1] or [a]
            if bar_starts[0] != a:
                bar_starts.insert(0, a)
            bar_starts.append(b)
            for s, e in zip(bar_starts[:-1], bar_starts[1:]):
                e2 = min(e + 1, len(beats))            # include the next bar's first beat
                if e2 - s >= 2:
                    t, p, _ = _fit(beats[s:e2], np.arange(s, e2))
                    regions.append((s, t + p * s, p))
        else:
            regions.append((a, t0 + period * a, period))

    # 3) rounding + merging of near-identical neighbours
    markers: list[GridMarker] = []
    for n, (s, t, p) in enumerate(regions):
        bpm = 60.0 / p
        end = regions[n + 1][0] if n + 1 < len(regions) else len(beats)
        if round_bpm:
            rb = _round_bpm(bpm)
            if rb != round(bpm, 2):
                idx = np.arange(s, end)
                # refit only the offset with the rounded period
                rp = 60.0 / rb
                t_alt = float(np.mean(beats[s:end] - rp * (idx - s)))
                err = float(np.sqrt(np.mean((t_alt + rp * (idx - s) - beats[s:end]) ** 2)))
                if err <= drift_rms:
                    bpm, t = rb, t_alt
        if markers and abs(markers[-1].bpm - bpm) < 0.02:
            continue
        markers.append(GridMarker(time=round(t, 4), bpm=round(bpm, 3), beat_index=int(s),
                                  bar_beat=int(pos[s]), meter=meter))

    # make every marker land on a whole number of beats after the previous one
    for k in range(1, len(markers)):
        prev, cur = markers[k - 1], markers[k]
        cur.beat_index = max(cur.beat_index, prev.beat_index + 1)

    # main tempo = tempo covering the most beats
    weights: dict[float, int] = {}
    for k, m in enumerate(markers):
        nxt = markers[k + 1].beat_index if k + 1 < len(markers) else len(beats)
        weights[m.bpm] = weights.get(m.bpm, 0) + (nxt - m.beat_index)
    main = max(weights, key=weights.get) if weights else 0.0
    bpms = [m.bpm for m in markers]
    summary = {"bpm": main, "bpm_min": min(bpms), "bpm_max": max(bpms),
               "variable": (max(bpms) - min(bpms)) > 0.5, "meter": meter,
               "beats": beats.tolist()}
    return markers, summary


def beats_between(markers: list[GridMarker], k: int) -> int:
    """Whole beats from marker k to marker k+1 (0 for the last marker)."""
    if k + 1 >= len(markers):
        return 0
    m, n = markers[k], markers[k + 1]
    return max(1, int(round((n.time - m.time) * m.bpm / 60.0)))


def effective_bpm(markers: list[GridMarker], k: int) -> float:
    """BPM that makes marker k land exactly on marker k+1 after a whole number of
    beats. Serato, Engine and Traktor derive tempo this way, so all exporters use
    it to keep every format's grid identical."""
    if k + 1 >= len(markers):
        return markers[k].bpm
    n = beats_between(markers, k)
    dt = markers[k + 1].time - markers[k].time
    return 60.0 * n / dt if dt > 0 else markers[k].bpm


def first_downbeat(markers: list[GridMarker]) -> float:
    """Time of the first downbeat at/after the first marker (some formats anchor there)."""
    m = markers[0]
    shift = (m.meter - m.bar_beat + 1) % m.meter
    return m.time + shift * 60.0 / effective_bpm(markers, 0)
