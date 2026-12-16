"""Turn detected beat times into a DJ beatgrid with tempo-change markers.

Beat trackers give one timestamp per beat. DJ software wants a few grid markers,
each with a BPM that stays constant until the next marker. This module:
  0. moves each beat onto the hit it belongs to (the tracker only answers in 20 ms steps),
     and uses a single marker when one steady tempo explains the whole track,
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
from .util import log


def _median_filter(x: np.ndarray, k: int) -> np.ndarray:
    if len(x) < 3:
        return x.copy()
    k = max(1, k | 1)
    pad = k // 2
    xp = np.pad(x, pad, mode="edge")
    return np.array([np.median(xp[i:i + k]) for i in range(len(x))])


def attacks(audio: np.ndarray, sr: int) -> np.ndarray:
    """How hard something is hit, for every millisecond of the track."""
    n = int(len(audio) / sr * 1000)
    if n < 100:
        return np.zeros(0)
    c = np.concatenate([[0.0], np.cumsum(np.square(audio, dtype=np.float64))])

    def mean(a, b):                                      # average power from a to b ms around every step
        i = np.arange(n)
        lo, hi = (np.clip(((i + x) * sr / 1000).astype(int), 0, len(audio)) for x in (a, b))
        return (c[hi] - c[lo]) / np.maximum(hi - lo, 1)
    after, before = mean(0, 8), mean(-12, 0)
    floor = float(np.percentile(after, 95)) * 1e-4 + 1e-12
    return np.log10((after + floor) / (before + floor)).clip(0) * np.sqrt(after)


def _hit(attack: np.ndarray, times: np.ndarray) -> float:
    i = np.round(times * 1000).astype(int)
    i = i[(i >= 1) & (i < len(attack) - 1)]
    return float(np.mean(np.maximum(np.maximum(attack[i - 1], attack[i]), attack[i + 1]))) if len(i) else 0.0


def _align(attack: np.ndarray, t0: float, period: float, count: int) -> tuple[float, float]:
    """Slide and stretch a steady grid a little until its lines sit on the hits."""
    n = np.arange(count)
    reach = min(0.08, period * 0.2)
    for shifts, drifts in ((np.arange(-reach, reach, 0.002), np.arange(-0.06, 0.0601, 0.004)),
                           (np.arange(-0.004, 0.0041, 0.001), np.arange(-0.004, 0.0041, 0.001))):
        # the stretch pivots around the middle, so both corrections stay independent
        best = max(((_hit(attack, t0 + a + period * n + d * (n / count - 0.5)), a, d) for a in shifts for d in drifts))
        t0, period = t0 + best[1] - best[2] / 2, period + best[2] / count
    return t0, period


def refine_beats(beats, attack: np.ndarray, reach: float = 0.03) -> np.ndarray:
    """Move every beat to the hardest hit close to it. Beats without a clear one stay."""
    out = np.asarray(beats, dtype=float).copy()
    if len(attack) < 100 or not len(out):
        return out
    shifts = np.arange(-0.07, 0.0701, 0.002)             # the tracker can be late or early all the way through
    out += shifts[int(np.argmax([_hit(attack, out + x) - abs(x) * 1e-6 for x in shifts]))]
    clear, r = np.percentile(attack, 97), int(reach * 1000)
    for k, b in enumerate(out):
        i = int(round(b * 1000))
        lo, hi = max(0, i - r), min(len(attack), i + r + 1)
        if hi - lo > 3:
            j = lo + int(np.argmax(attack[lo:hi]))
            if attack[j] >= clear:
                out[k] = j / 1000
    return out


def _steady(beats: np.ndarray, within: float = 0.045) -> tuple[float, float] | None:
    """(t0, period) when one constant tempo explains the whole track, also if the tracker
    skipped or invented a few beats, for example in a breakdown without drums."""
    if len(beats) < 32:
        return None
    middle = float(np.median(np.diff(beats)))
    # a tracker that keeps switching between normal and double time only fits a grid twice as fine
    return _steady_near(beats, middle, within) or _steady_near(beats, middle / 2, within)


def _steady_near(beats: np.ndarray, rough: float, within: float) -> tuple[float, float] | None:
    within = min(within, rough * 0.15)
    ibi = np.diff(beats)
    good = ibi[np.abs(ibi - rough) < rough * 0.15]
    rough = float(good.mean()) if len(good) else rough
    span = beats[-1] - beats[0]
    step = rough * 0.1 * rough / span                    # fine enough to shift the last beat by a tenth
    periods = np.arange(rough * 0.97, rough * 1.03, step)
    turns = np.exp(2j * np.pi * beats[None, :] / periods[:, None]).mean(axis=1) if len(periods) * len(beats) < 3e7 else None
    if turns is None:
        return None
    period = float(periods[int(np.argmax(np.abs(turns)))])
    t0 = float(np.angle(np.exp(2j * np.pi * beats / period).mean()) / (2 * np.pi) * period)
    for _ in range(4):                                   # least squares on the beats that agree
        idx = np.round((beats - t0) / period)
        ok = np.abs(beats - t0 - idx * period) <= within
        if ok.sum() < 16:
            return None
        t0, period, _ = _fit(beats[ok], idx[ok])
    off = np.abs(beats - t0 - np.round((beats - t0) / period) * period) <= within
    parts = [p.mean() for p in np.array_split(off, 4)]   # a tempo change would leave one end of the track off
    return (t0, period) if off.mean() >= 0.7 and min(parts) >= 0.5 else None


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
            return float(r)
    return round(float(bpm), 2)


def _follow(beats: np.ndarray, pos: np.ndarray, meter: int, tolerance_pct: float,
            round_bpm: bool, drift_rms: float) -> list[GridMarker]:
    """Markers for music without a steady tempo: live drums, ramps, rubato."""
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
    return markers


def _exact(attack: np.ndarray, t0: float, period: float, count: int) -> float:
    """How much of the hits near a grid's lines is right on them: near 1 for a machine, lower for a drummer."""
    lines = t0 + period * np.arange(count)
    near = [attack[max(0, i - 30):i + 31].max(initial=0.0) for i in np.round(lines * 1000).astype(int) if i >= 0]
    return _hit(attack, lines) / (float(np.mean(near)) + 1e-12) if near else 0.0


def _stretches(beats: np.ndarray, attack: np.ndarray | None, follow_hits: bool) -> list[tuple[int, int, float, float]]:
    """Parts with one steady tempo, as (first beat, end beat, t0, period). For songs that jump between tempos.
    The tempo comes from the hits in the sound or only from the tracker's beats; which is better depends on the song."""
    out, i, n = [], 0, len(beats)
    hits = follow_hits

    def agree(part, t0, period):
        return np.abs(part - t0 - np.round((part - t0) / period) * period) <= min(0.03, period * 0.15)

    while i + 32 <= n:
        part = beats[i:i + 32]
        middle = float(np.median(np.diff(part)))
        fit = _steady_near(part, middle, 0.03) or _steady_near(part, middle / 2, 0.03)
        if not fit:
            i += 4
            continue
        t0, period = fit
        t0 += np.round((part[0] - t0) / period) * period
        if hits:
            t0, period = _align(attack, t0, period, int(np.round((part[-1] - t0) / period)) + 1)
        end = j = i + 32
        while j < n and j - end < 48:                    # a breakdown may confuse the tracker for a while
            if agree(beats[j:j + 8], t0, period).mean() >= 0.6:
                end = min(n, j + 8)
                if not hits:
                    ok = agree(beats[i:end], t0, period)
                    t0, period, _ = _fit(beats[i:end][ok], np.round((beats[i:end][ok] - t0) / period))
            j += 8
        part = beats[i:end]
        ok = agree(part, t0, period)
        good = np.flatnonzero(ok)
        steady = ok.mean() >= 0.6
        if steady and hits:
            count = int(np.round((part[-1] - t0) / period)) + 1
            steady = _exact(attack, t0, period, count) >= 0.7
        elif steady:                                     # in a slow ramp the beats bend away from the line
            idx = np.round((part[ok] - t0) / period)
            steady = abs(np.polyfit(idx, part[ok] - t0 - idx * period, 2)[0]) * (np.ptp(idx) / 2) ** 2 <= 0.006
        if not steady:
            i += 8
            continue
        out.append((i + int(good[0]), i + int(good[-1]) + 1, t0, period))
        i = end
    return out


def _steady_marker(beats, downbeats, t0: float, period: float, meter: int, bpm_range, round_bpm: bool,
                   attack: np.ndarray | None) -> tuple[GridMarker, np.ndarray]:
    """One marker for a steady part, and the time of each of its beats."""
    if attack is not None and len(attack):
        start = int(np.round((beats[0] - t0) / period))
        count = int(np.round((beats[-1] - t0) / period)) - start + 1
        t0, period = _align(attack, t0 + start * period, period, count)
    # a tracker that counted double in some parts leaves every other line half empty
    lines = np.unique(np.round((beats - t0) / period).astype(int))
    count = lines[-1] - lines[0] + 1
    even, odd = (np.sum(lines % 2 == k) / (count / 2) for k in (0, 1))
    switching = max(even, odd) >= 0.85 and min(even, odd) <= 0.6
    if (switching or 60.0 / period > bpm_range[1]) and 30.0 / period >= bpm_range[0]:
        t0, period = t0 + (odd > even) * period, period * 2
        meter = 4
    bpm = 60.0 / period
    if round_bpm:
        rp = 60.0 / _round_bpm(bpm)
        idx = np.round((beats - t0) / period)
        if abs(rp - period) * (idx.max() - idx.min()) <= 0.04:      # the round number still fits at both ends
            t0, period, bpm = t0 + (period - rp) * (idx.max() + idx.min()) / 2, rp, _round_bpm(bpm)
    first = int(np.round((beats[0] - t0) / period))
    first += int(t0 + first * period < 0)
    last = int(np.round((beats[-1] - t0) / period))
    line = t0 + period * np.arange(first, last + 1)
    start = 0
    near = downbeats[(downbeats >= beats[0] - 0.1) & (downbeats <= beats[-1] + 0.1)]
    if len(near):                                        # the bar starts where most detected downbeats are
        votes = np.bincount(np.round((near - line[0]) / period).astype(int) % meter, minlength=meter)
        start = int(np.argmax(votes))
    return GridMarker(time=round(float(line[0]), 4), bpm=round(bpm, 3), beat_index=0,
                      bar_beat=int((-start) % meter) + 1, meter=meter), line


def _join(left: GridMarker, line: np.ndarray, right: GridMarker, line2: np.ndarray) -> list[GridMarker]:
    """Continue two steady parts towards each other until they meet. Returns the marker(s) at the change."""
    p, q = 60.0 / left.bpm, 60.0 / right.bpm
    lo, hi = line[-1] - 4 * p, line2[0] + 4 * q
    a = np.arange(0, int((hi - line[0]) / p) + 2) * p + line[0]
    back = int((line2[0] - lo) / q) + 2
    b = np.arange(-back, len(line2)) * q + line2[0]
    a, b = a[(a >= lo) & (a <= hi)], b[(b >= lo) & (b <= hi)]
    gap = np.abs(a[:, None] - b[None, :])
    m, n = np.unravel_index(int(np.argmin(gap)), gap.shape)
    at = int(np.round((b[n] - line2[0]) / q))
    new = GridMarker(time=round(float(b[n]), 4), bpm=right.bpm, beat_index=0,
                     bar_beat=int((right.bar_beat - 1 + at) % right.meter) + 1, meter=right.meter)
    if gap[m, n] <= 0.005:
        return [new]
    # they never meet exactly: one beat of its own length in between keeps both parts in time
    before = a[m] - p if b[n] - a[m] < 0.5 * p else a[m]
    k = int(np.round((before - line[0]) / p))
    bridge = GridMarker(time=round(float(before), 4), bpm=round(60.0 / float(b[n] - before), 3), beat_index=0,
                        bar_beat=int((left.bar_beat - 1 + k) % left.meter) + 1, meter=left.meter)
    return [bridge, new]


def _lines(markers: list[GridMarker], end: float) -> np.ndarray:
    out: list[float] = []
    for k, m in enumerate(markers):
        period = 60.0 / effective_bpm(markers, k)
        out += [m.time + i * period for i in range(beats_between(markers, k) or max(1, int(round((end - m.time) / period)) + 1))]
    return np.array(out)


def _score(markers: list[GridMarker], beats: np.ndarray, attack: np.ndarray) -> float:
    """How well a grid fits the song: its lines are on the hits and agree with the tracker, with few markers."""
    lines = _lines(markers, float(beats[-1]))
    apart = np.abs(lines[:, None] - beats[None, :])
    together = (np.mean(apart.min(axis=1) <= 0.035) + np.mean(apart.min(axis=0) <= 0.035)) / 2
    near = [attack[max(0, i - 35):i + 36].max(initial=0.0) for i in np.round(lines * 1000).astype(int) if i >= 0]
    return together + _hit(attack, lines) / (float(np.mean(near)) + 1e-12) - 0.002 * len(markers)


def _tempo_parts(parts, beats, snapped, downbeats, pos, meter, bpm_range, tolerance_pct, round_bpm, drift_rms, attack):
    """Markers for a song whose tempo changes: steady parts get one marker, the rest is followed bar by bar."""
    markers: list[GridMarker] = []
    at, prev = 0, None                                   # prev: the steady part right before
    for a, b, t0, period in parts:
        m, line = _steady_marker(beats[a:b], downbeats, t0, period, meter, bpm_range, round_bpm, attack)
        if prev and abs(prev[0].bpm - m.bpm) < 0.02:
            p = 60.0 / m.bpm
            if abs((line[0] - prev[1][0] + p / 2) % p - p / 2) <= 0.01:      # the same grid goes on
                at, prev = b, (prev[0], np.arange(prev[1][0], line[-1] + p / 2, p))
                continue
        if prev and a - at <= 64 and abs(prev[0].bpm - m.bpm) >= 0.02:
            markers += _join(*prev, m, line)
        else:
            if a - at >= 8:
                markers += _follow(snapped[at:a], pos[at:a], meter, tolerance_pct, round_bpm, drift_rms)
            markers = [x for x in markers if x.time < line[0] - 0.5 * 60.0 / m.bpm] + [m]
        at, prev = b, (m, line)
    if len(beats) - at >= (32 if parts else 1):
        tail = _follow(snapped[at:], pos[at:], meter, tolerance_pct, round_bpm, drift_rms)
        markers += [x for x in tail if not markers or x.time > markers[-1].time + 0.2]
    return markers


def _one_tempo(beats: np.ndarray, downbeats, meter, bpm_range, round_bpm, attack) -> list[GridMarker]:
    """The best grid with a single tempo, also when the tracker's beats don't agree on one."""
    steady = _steady(beats)
    if not steady:
        if attack is None or not len(attack):
            return []
        middle = float(np.median(np.diff(beats)))
        at = np.flatnonzero(attack >= np.percentile(attack, 98))
        weight, times = attack[at], at / 1000
        step = middle * 0.1 * middle / (beats[-1] - beats[0])
        periods = np.arange(middle * 0.94, middle * 1.06, step)
        pull = [weight @ np.exp(2j * np.pi * times / p) for p in periods]
        k = int(np.argmax(np.abs(pull)))
        steady = float(np.angle(pull[k]) / (2 * np.pi) * periods[k]), float(periods[k])
    return [_steady_marker(beats, downbeats, *steady, meter, bpm_range, round_bpm, attack)[0]]


def _fits(markers: list[GridMarker], beats: np.ndarray) -> float:
    """Share of the tracker's beats that are on a grid (0..1); beats halfway count for a half-time grid."""
    lines = _lines(markers, float(beats[-1]))
    if len(lines) > 1:
        lines = np.sort(np.concatenate([lines, (lines[:-1] + lines[1:]) / 2]))
    return float(np.mean(np.abs(lines[:, None] - beats[None, :]).min(axis=0) <= 0.035))


def _best_grid(beats, downbeats, pos, meter, bpm_range, tolerance_pct, round_bpm, drift_rms, attack):
    """One tempo or several? Builds the grid both ways. Nearly all DJ music has one tempo, so several
    only win when they fit the song clearly better. Also returns how sure that is."""
    heard = attack is not None and len(attack) > 0
    snapped = refine_beats(beats, attack) if heard else beats
    one = _one_tempo(beats, downbeats, meter, bpm_range, round_bpm, attack)
    fit_one = _fits(one, snapped) if one else 0.0
    if one and _steady(beats) and fit_one >= 0.9:
        return one, {"one": round(fit_one, 3), "chosen": round(fit_one, 3), "sure": True}
    plans = [([], drift_rms), (_stretches(beats, attack, False), drift_rms)]
    if heard:
        plans += [(_stretches(beats, attack, True), drift_rms), ([], drift_rms / 3)]
    grids = [_tempo_parts(parts, beats, snapped, downbeats, pos, meter, bpm_range, tolerance_pct, round_bpm,
                          rms, attack) for k, (parts, rms) in enumerate(plans) if parts or k in (0, 3)]
    if heard:
        many = max(grids, key=lambda g: _score(g, snapped, attack))
        better = _score(many, snapped, attack) - (_score(one, snapped, attack) if one else 0)
        log.debug("  grids: one tempo %.2f, others %s", _score(one, snapped, attack) if one else 0,
                  [f"{_score(g, snapped, attack):.2f} ({len(g)})" for g in grids])
    else:
        many = grids[-1]
        better = 0.0 if _steady(beats) else 1.0
    fit_many = _fits(many, snapped)
    # at 100 and 150 BPM every second or third line falls together, so the hits alone can't tell them apart
    several = not one or better >= 0.15 or (better > 0.05 and fit_many - fit_one >= 0.08)
    pick, fit = (many, fit_many) if several else (one, fit_one)
    sure = fit >= 0.85 and (better < 0.05 or better > 0.3)
    return pick, {"one": round(fit_one, 3), "chosen": round(fit, 3), "sure": bool(sure)}


def build_grid(beats, downbeats, bpm_range=(70, 180), tolerance_pct=0.6,
               round_bpm=True, drift_rms=0.025,
               attack: np.ndarray | None = None) -> tuple[list[GridMarker], dict]:
    """One marker when the whole song has one tempo, otherwise one per part."""
    beats = np.asarray(beats, dtype=float)
    downbeats = np.asarray(downbeats, dtype=float)
    if len(beats) < 8:
        return [], {"bpm": 0.0, "bpm_min": 0.0, "bpm_max": 0.0, "variable": False}
    beats, downbeats = fix_octave(beats, downbeats, *bpm_range)
    pos, meter = bar_positions(beats, downbeats)
    markers, confidence = _best_grid(beats, downbeats, pos, meter, bpm_range, tolerance_pct, round_bpm,
                                     drift_rms, attack)

    # every marker lands on a whole number of beats after the previous one
    markers[0].beat_index = 0
    for k in range(1, len(markers)):
        markers[k].beat_index = markers[k - 1].beat_index + beats_between(markers, k - 1)

    # main tempo = tempo covering the most beats
    weights: dict[float, int] = {}
    for k, m in enumerate(markers):
        count = beats_between(markers, k) or max(1, int(round((beats[-1] - m.time) * m.bpm / 60.0)) + 1)
        weights[m.bpm] = weights.get(m.bpm, 0) + count
    total = sum(weights.values())
    main = max(weights, key=weights.get)
    real = [b for b, c in weights.items() if c >= min(8, total)] or [main]      # not the single beat that joins two parts
    summary = {"bpm": main, "bpm_min": min(real), "bpm_max": max(real),
               "variable": (max(real) - min(real)) > 0.5, "meter": markers[0].meter, "confidence": confidence,
               "beats": _lines(markers, float(beats[-1])).tolist()}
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


def section_bpm(markers: list[GridMarker], start: float, end: float) -> tuple[float, float]:
    """Lowest and highest tempo between two times. A tempo that only touches the edge doesn't count."""
    if not markers:
        return 0.0, 0.0
    found, longest = [], (0.0, effective_bpm(markers, 0))
    for k in range(len(markers)):
        a = markers[k].time if k else 0.0
        b = markers[k + 1].time if k + 1 < len(markers) else max(end, a)
        both = min(b, end) - max(a, start)
        bpm = effective_bpm(markers, k)
        longest = max(longest, (both, bpm))
        if both > min(1.0, (end - start) / 2):
            found.append(bpm)
    found = found or [longest[1]]
    return round(min(found), 2), round(max(found), 2)


def bar_lines(markers: list[GridMarker], duration: float) -> np.ndarray:
    """Start of every bar of the finished grid, from the beginning to the end of the track."""
    out: list[float] = []
    for k, m in enumerate(markers):
        bar = m.meter * 60.0 / effective_bpm(markers, k)
        t = m.time + ((m.meter - m.bar_beat + 1) % m.meter) * bar / m.meter
        end = markers[k + 1].time - 0.02 if k + 1 < len(markers) else duration
        if k == 0:
            t -= np.floor(t / bar) * bar                 # the grid also runs before the first detected beat
        count = int(np.ceil((end - t) / bar))
        out += [t + i * bar for i in range(max(0, count))]
    return np.array(out)


def first_downbeat(markers: list[GridMarker]) -> float:
    """Time of the first downbeat at/after the first marker (some formats anchor there)."""
    m = markers[0]
    shift = (m.meter - m.bar_beat + 1) % m.meter
    return m.time + shift * 60.0 / effective_bpm(markers, 0)
