"""Turn the steady stretches of a song (tempo_search.py) into a DJ beatgrid.

DJ software wants a few grid markers, each with a BPM that stays the same until the next one. This module
  1. picks how the beats are counted (87 or 174 BPM), and where the drums count twice as fast,
  2. rounds 127.98 -> 128.00 when the rounded grid still fits,
  3. finds the first beat of the bars,
  4. joins the stretches so that every marker is a whole number of beats after the one before.
"""
from __future__ import annotations

import numpy as np

from .models import GridMarker
from .tempo_search import Stretch, apart, frames_from_beats, stretches

SMALL = 0.05                      # tempos with less of the song than this are "others" and don't count for matching


def _round_bpm(bpm: float) -> float:
    for step, tol in ((1.0, 0.06), (0.5, 0.03)):
        r = round(bpm / step) * step
        if abs(bpm - r) <= tol:
            return float(r)
    return round(float(bpm), 2)


def _fold(period: float, bpm_range) -> float:
    """Half or double until the BPM is in the range."""
    lo, hi = bpm_range
    while 60 / period > hi * 1.001 and 30 / period >= lo * 0.999:
        period *= 2
    while 60 / period < lo * 0.999 and 120 / period <= hi * 1.001:
        period /= 2
    return period


def _double_time(beats: np.ndarray, parts: list[Stretch], end: float) -> list[tuple[float, float]]:
    """Where the tracker counts the beats twice as fast as the grid. (Half as fast is common in breakdowns and means nothing.)"""
    cells = int(end) + 1
    vote = np.zeros(cells)                               # per second: above 0 counts double, below 0 normal
    for a, b in zip(beats[:-1], beats[1:]):
        p = next((x.period for x in parts if x.start <= a < x.end), None)
        if p and abs((b - a) / p - 0.5) < 0.06:
            vote[int(a)] += b - a
        elif p and abs((b - a) / p - 1) < 0.12:
            vote[int(a)] -= b - a
    price, state, came = 4.0, np.zeros(2), np.zeros((cells, 2), int)
    for i, v in enumerate(vote):
        go = state.max() - price
        came[i] = [k if state[k] >= go else int(np.argmax(state)) for k in (0, 1)]
        state = np.maximum(state, go) + [-v, v]
    at, where = int(np.argmax(state)), np.zeros(cells, bool)
    for i in range(cells - 1, -1, -1):
        where[i] = at
        at = came[i, at]
    edge = np.flatnonzero(np.diff(np.r_[0, where.astype(int), 0]))
    return [(float(a), float(b)) for a, b in zip(edge[::2], edge[1::2])]


def _bars(line: np.ndarray, down: np.ndarray, meter: int) -> np.ndarray:
    """Per position in the bar: how strongly the tracker heard a first beat there."""
    i = np.round(line * 50).astype(int)
    v = np.max([down[np.clip(i + k, 0, len(down) - 1)] for k in (-1, 0, 1, 2)], axis=0)
    return np.array([v[k::meter].mean() if len(v) > k else 0.0 for k in range(meter)])


def _pieces(parts: list[Stretch], beats: np.ndarray, down: np.ndarray, bpm_range, round_bpm: bool):
    """(marker, its beats) for every stretch."""
    begin, end = beats[0] - 0.03, beats[-1] + 0.03
    grids = []
    main = max(parts, key=lambda s: s.end - s.start).period
    for s in parts:
        t, p = s.at, _fold(s.period, bpm_range)
        if apart(s.period, main) <= 0.12:                # 98 and 102 must not end up as 196 and 102
            p = s.period * 2.0 ** round(np.log2(_fold(main, bpm_range) / s.period))
        if 60 / p > 60 / s.period * 1.5:
            pass                                         # twice as many lines: the old ones are still on the beat
        elif 60 / p < 60 / s.period * 0.75:              # half as many: keep the lines where the bars start
            q = t + np.arange(np.ceil((s.start - t) / s.period), np.floor((s.end - t) / s.period)) * s.period
            t = q[int(np.argmax(_bars(q, down, 2)))] if len(q) > 1 else t
        a, b = max(s.start, begin), min(s.end, end)
        n = (b - a) / p
        if n < 3:
            continue
        if round_bpm:
            r = 60 / _round_bpm(60 / p)
            if abs(r - p) * n / 2 <= 0.015:
                c = t + round(((a + b) / 2 - t) / p) * p
                t, p = c, r
        line = t + np.arange(np.ceil((a - t) / p - 1e-6), np.floor((b - t) / p + 1e-6) + 1) * p
        line = line[line >= 0]
        if grids:
            before, q = grids[-1]
            ahead = before[0] + np.round((line - before[0]) / q) * q
            if abs(p / q - 1) < 0.002 and np.abs(ahead - line).max() <= 0.012:      # the same grid goes on
                grids[-1] = np.arange(before[0], line[-1] + q / 2, q), q
                continue
        grids.append((line, p))
    if not grids:
        return []
    of3, of4 = (max((np.ptp(_bars(x, down, m)) * len(x) for x, _ in grids), default=0) for m in (3, 4))
    meter = 3 if of3 > 1.3 * of4 else 4
    out = []
    for line, p in grids:
        votes = _bars(line, down, meter)
        first = int(np.argmax(votes))
        if out and len(line) < 4 * meter:                # too short to tell: go on counting from the part before
            m, old = out[-1]
            gone = int(round((line[0] - old[0]) * m.bpm / 60))
            first = int(-(m.bar_beat - 1 + gone) % meter)
        out.append((GridMarker(time=round(float(line[0]), 4), bpm=round(60 / p, 3), beat_index=0,
                               bar_beat=int(-first % meter) + 1, meter=meter), line))
    return out


def _with_double(pieces, spans):
    """Use where the tracker counts double. Up to 125 BPM it means that the tempo is really twice as high (measured:
    105 was 210 in nearly every song). Above that the song itself changes, like 130 to 260 and back."""
    marks = []
    for m, line in pieces:
        marks.append(np.zeros(len(line), bool))
        for a, b in spans if m.bpm <= 165 else ():
            marks[-1] |= (line >= a) & (line < b)
    out = []
    for m, line in pieces:
        same = np.concatenate([w for (o, _), w in zip(pieces, marks) if apart(o.bpm, m.bpm) <= 0.006 or max(o.bpm, m.bpm) < 126])
        part = float(same.mean())
        twice = next(w for (o, _), w in zip(pieces, marks) if o is m)
        if m.bpm < 126 and part >= 0.06:
            twice = np.ones(len(line), bool)
        elif m.bpm < 126 or not 0.06 <= part <= 0.94:
            twice = np.zeros(len(line), bool)
        pos = (m.bar_beat - 1 + np.arange(len(line))) % m.meter
        cuts = [0] + [k for k in range(1, len(line)) if twice[k] != twice[k - 1]] + [len(line)]
        cuts = [c for i, c in enumerate(cuts) if i in (0, len(cuts) - 1) or c >= 2 and len(line) - c >= 2]
        for a, b in zip(cuts[:-1], cuts[1:]):
            on, p = bool(twice[(a + b) // 2]), 60 / m.bpm
            part = line[a:b] if not on else line[a] + np.arange(2 * (b - a)) * p / 2
            place = int(pos[a]) if not on else int(2 * pos[a]) % m.meter
            out.append((GridMarker(time=round(float(line[a]), 4), bpm=round(m.bpm * (1 + on), 3), beat_index=0,
                                   bar_beat=place + 1, meter=m.meter), part))
    return out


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


def beat_lines(markers: list[GridMarker], end: float) -> np.ndarray:
    """The time of every beat of a grid."""
    out: list[float] = []
    for k, m in enumerate(markers):
        period = 60.0 / effective_bpm(markers, k)
        out += [m.time + i * period for i in range(beats_between(markers, k) or max(1, int(round((end - m.time) / period)) + 1))]
    return np.array(out)


def _fits(line: np.ndarray, beats: np.ndarray) -> float:
    """Share of the tracker's beats that are on a grid (0..1); beats halfway count too."""
    if len(line) < 2 or not len(beats):
        return 0.0
    line = np.sort(np.concatenate([line, (line[:-1] + line[1:]) / 2]))
    i = np.clip(np.searchsorted(line, beats), 1, len(line) - 1)
    return float(np.mean(np.minimum(np.abs(line[i] - beats), np.abs(line[i - 1] - beats)) <= 0.035))


def shares(markers: list[GridMarker], duration: float) -> list[tuple[float, float]]:
    """Every tempo and its part of the song (0..1), most of it first. Tempos that show as the same BPM are one."""
    found: list[list[float]] = []                        # bpm, seconds, the longest single stretch
    for k, m in enumerate(markers):
        start = m.time if k else 0.0
        long = max(0.0, (markers[k + 1].time if k + 1 < len(markers) else max(duration, m.time)) - start)
        bpm = effective_bpm(markers, k)
        same = next((f for f in found if abs(f[0] - bpm) < max(0.5, bpm * 0.006)), None)
        if same:
            same[1] += long
            if long > same[2]:
                same[0], same[2] = bpm, long
        else:
            found.append([bpm, long, long])
    total = sum(f[1] for f in found) or 1.0
    return sorted(((round(b, 2), round(s / total, 4)) for b, s, _ in found), key=lambda x: -x[1])


def with_bpm(markers: list[GridMarker], bpm: float, duration: float) -> list[GridMarker]:
    """The grid with the BPM the user typed. Half and double work for every song, other numbers only with one tempo."""
    part = shares(markers, duration)
    if not part:
        raise ValueError("Analyze this song first.")
    factor = next((f for f in (1, 2, 0.5, 4, 0.25) if abs(bpm / (part[0][0] * f) - 1) < 0.004), 0)
    if part[0][1] >= 1 - SMALL:
        m = markers[0]
        return [GridMarker(m.time, round(bpm, 3), 0, m.bar_beat if factor == 1 else 1, m.meter)]
    if not factor:
        raise ValueError("This song has more than one BPM, so it can only be doubled or halved.")
    out: list[GridMarker] = []
    for k, m in enumerate(markers):
        n, now = beats_between(markers, k), effective_bpm(markers, k)
        left = n % round(1 / factor) if factor < 1 else 0                       # beats that don't fill a longer one
        if n != left or not n:
            out.append(GridMarker(m.time, round(now * factor, 3), 0, m.bar_beat if factor == 1 else 1, m.meter))
        for i in range(n - left, n):
            out.append(GridMarker(round(m.time + i * 60 / now, 4), round(now, 3), 0, 1, m.meter))
    for k in range(1, len(out)):
        out[k].beat_index = out[k - 1].beat_index + beats_between(out, k - 1)
    return out


def summary(markers: list[GridMarker], duration: float) -> dict:
    """The numbers shown for a grid: the most common BPM, and the lowest and highest one that matter."""
    part = shares(markers, duration)
    real = [b for b, s in part if s >= SMALL] or [part[0][0]]
    return {"bpm": part[0][0], "bpm_min": min(real), "bpm_max": max(real), "variable": part[0][1] < 1 - SMALL}


def build_grid(beats, downbeats, bpm_range=(100, 200), round_bpm=True, hits: np.ndarray | None = None,
               frames=None) -> tuple[list[GridMarker], dict]:
    """One marker when the whole song has one tempo, otherwise one per part. `hits` is tempo_search.onsets(),
    `frames` the tracker's beat and downbeat values at 50 per second; without them only the beats are used."""
    beats = np.asarray(beats, dtype=float)
    nothing = {"bpm": 0.0, "bpm_min": 0.0, "bpm_max": 0.0, "variable": False, "confidence": {}}
    if len(beats) < 8:
        return [], nothing
    if hits is None or len(hits) < beats[-1] * 1000:
        hits = np.zeros(int(beats[-1] * 1000) + 500)
        for d in range(-4, 5):
            at = np.clip(np.round(beats * 1000).astype(int) + d, 0, len(hits) - 1)
            hits[at] = np.maximum(hits[at], 1 - abs(d) / 5)
    if not frames or not len(frames[0]):
        frames = frames_from_beats(beats, downbeats, len(hits) / 1000)
    frames = [np.asarray(x, dtype=float) for x in frames]
    parts = stretches(hits, *frames, beats)
    pieces = _pieces(parts, beats, 1 / (1 + np.exp(-frames[1])), bpm_range, round_bpm)
    if not pieces:
        return [], nothing
    pieces = _with_double(pieces, _double_time(
        beats, [Stretch(x[0], x[-1], x[0], 60 / m.bpm) for m, x in pieces if m.bpm <= 165], float(beats[-1])))
    markers, line = [pieces[0][0]], pieces[0][1]
    for (left, old), (right, new) in zip(pieces[:-1], pieces[1:]):
        for m in _join(left, old, right, new):
            markers = [x for x in markers if x.time < m.time - 0.02] + [m]
    for k in range(1, len(markers)):                     # every marker is a whole number of beats after the one before
        markers[k].beat_index = markers[k - 1].beat_index + beats_between(markers, k - 1)

    line = beat_lines(markers, float(beats[-1]))
    longest = max(pieces, key=lambda x: len(x[1]))
    p = 60 / longest[0].bpm
    one = _fits(np.arange(longest[1][0] % p, beats[-1] + p, p), beats)
    fit = _fits(line, beats)
    return markers, {**summary(markers, float(beats[-1])), "meter": markers[0].meter, "beats": line.tolist(),
                     "confidence": {"one": round(one, 3), "chosen": round(fit, 3), "sure": bool(fit >= 0.7)}}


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
