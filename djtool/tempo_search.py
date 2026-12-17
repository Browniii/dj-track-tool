"""Find the stretches of a song that have one steady tempo.

The beat tracker says roughly where beats are (20 ms steps, and it wanders in breakdowns). This module turns that
into steady grids that sit on the hits in the sound:
  1. `_chain`       the most believable chain of beats through the song,
  2. `_candidates`  many possible steady grids, fitted to short and long pieces of that chain,
  3. `_path`        the best way through the song over those grids; every change of grid has a price,
  4. `_tune`        slide and stretch the used grids onto the hits, join neighbours, try round numbers, repeat,
  5. `_settle`      a tempo that differs from the main one stays only when it fits clearly better than going on.
Inside, half, normal and double time are the same grid (100-200 BPM). Tuned on 549 songs with a known tempo map
(osu! maps), checked on others; see CLAUDE.md before changing a number.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

STEP = 0.005                      # seconds between the places a beat can be in the chain
CELL = 0.25                       # seconds: where a tempo can change
SLOWEST = 60 / 200.0              # the shortest beat a grid has here; faster ones are folded to double
LINE_COST = 0.42                  # what a grid line must at least bring in to be worth having
CHANGE = 4.0                      # price of changing to another grid while searching
CHANGE_LAST = 10.0                # and in the final choice
NEED, NEED_TRIPLET = 16.0, 36.0   # how much better a different tempo must fit; 3:2 and 4:3 are easily imagined
NEED_SHIFT = 30.0                 # the same for a new offset with the same tempo, unless one of these two moved:
MOVED_HALF, MOVED_BAR = 0.4, 0.3  # the beat by half a beat, or the first beat of the bar (0..1, see _moved)
CLEAR, CLEAR_MOVE = 0.6, 0.8      # how sure the tracker has to be of the beat on both sides, so that breaks don't count
MOVE_MS, MOVE_PART = 8, 60        # a move has to be heard (ms), and to last (cells)
MAX_GRIDS = 700


@dataclass
class Stretch:
    start: float
    end: float
    at: float                     # time of one of its beats
    period: float                 # seconds per beat


def onsets(audio: np.ndarray, sr: int = 44100) -> np.ndarray:
    """How much new sound starts, for every millisecond: the rise in 32 frequency bands."""
    hop, size, lag = 110, 1024, 4
    n = int(len(audio) / sr * 1000)
    if len(audio) < size * 4:
        return np.zeros(n)
    freq = np.fft.rfftfreq(size, 1 / sr)
    edge = np.concatenate([np.arange(8) * 80.0 + 40, np.logspace(np.log10(700), np.log10(16000), 25)])
    bands = np.zeros((len(edge) - 2, len(freq)), np.float32)
    for i in range(len(bands)):
        a, b, c = edge[i:i + 3]
        bands[i] = np.clip(np.minimum((freq - a) / (b - a), (c - freq) / (c - b)), 0, None)
        if not bands[i].any():
            bands[i, np.abs(freq - b).argmin()] = 1
        bands[i] /= bands[i].sum()
    window = np.hanning(size + 1)[:-1].astype(np.float32)
    x = np.pad(np.asarray(audio, np.float32), size // 2)
    frames = np.lib.stride_tricks.sliding_window_view(x, size)[::hop]
    out, before = np.zeros(len(frames), np.float32), None
    for s in range(0, len(frames), 2000):
        power = np.abs(np.fft.rfft(frames[s:s + 2000] * window, axis=1)).astype(np.float32) ** 2
        level = np.log10(1e-3 + power @ bands.T / (size * 0.1))
        whole = level if before is None else np.concatenate([before, level])
        old = whole[:-lag]
        old = np.maximum(np.maximum(old, np.roll(old, 1, 1)), np.roll(old, -1, 1))
        rise = np.clip(whole[lag:] - old, 0, None).mean(1)
        out[s + len(level) - len(rise):s + len(level)] = rise
        before = whole[-lag:]
    return np.interp(np.arange(n) / 1000, np.arange(len(out)) * hop / sr, out)


def frames_from_beats(beats, downbeats, duration: float) -> tuple[np.ndarray, np.ndarray]:
    """What the tracker would have said per frame, for trackers that only give a list of beats."""
    n = int(duration * 50) + 2
    out = []
    for times in (beats, downbeats):
        x = np.full(n, -8.0)
        for t in np.asarray(times, dtype=float) * 50:
            for k in (int(t), int(t) + 1):
                if 0 <= k < n:
                    x[k] = max(x[k], 4.0 - 6 * abs(t - k))
        out.append(x)
    return out[0], out[1]


# ------------------------------------------------------------ 1. the chain ---

def _usual(x: np.ndarray, reach: int, every: int) -> np.ndarray:
    """What counts as a hard hit around every point."""
    n = len(x)
    top = [np.percentile(x[max(0, i - reach):i + reach:3], 98) for i in range(0, n + every, every) if i - reach < n]
    return np.maximum(np.interp(np.arange(n), np.arange(len(top)) * every, top), np.percentile(x, 98) * 0.15) + 1e-12


def _observe(hits: np.ndarray, said: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    n = len(hits) // 5
    act = np.interp(np.arange(n) * STEP, np.arange(len(said)) * 0.02, said)
    a = hits[:n * 5].reshape(n, 5).max(1)
    h = np.clip(a / _usual(a, 800, 200), 0, 1)
    return act, np.maximum(h, 0.6 * np.maximum(np.r_[0, h[:-1]], np.r_[h[1:], 0]))


def _chain(act: np.ndarray, h: np.ndarray) -> np.ndarray:
    """Beat times, 55-330 BPM. Small changes of the distance are cheap, jumps cost a fixed price."""
    lo, hi = int(60 / 330 / STEP), int(60 / 55 / STEP)
    per = np.arange(lo, hi + 1)
    count, n = len(per), len(act)
    obs = (act * (1 + 0.5 * h) + 0.25 * h - 0.2).astype(np.float32)
    none, jump, wobble = np.float32(-1e9), np.float32(3.0), 0.02
    score, came = np.full((n + 1, count), none, np.float32), np.zeros((n, count), np.int16)
    top, top_at = np.full(n + 1, none, np.float32), np.zeros(n + 1, np.int16)
    ids = np.arange(count)
    for f in range(0, n, lo):                            # all places closer than the shortest beat go in one step
        e = min(n, f + lo)
        now = np.arange(f, e)[:, None]
        src = np.where(now - per >= 0, now - per, n)
        best = score[src, ids]
        arg = np.broadcast_to(ids, best.shape).astype(np.int16)
        for k in range(1, 15):
            price = np.minimum(wobble + 6.0 * (k - 1) / per, jump).astype(np.float32)
            for side in (-k, k):
                q = np.clip(ids + side, 0, count - 1)
                cand = np.where(ids + side == q, score[src, q] - price, none)
                m = cand > best
                best, arg = np.where(m, cand, best), np.where(m, q.astype(np.int16), arg)
        cand = top[src] - jump
        m = cand > best
        best, arg = np.where(m, cand, best), np.where(m, top_at[src], arg)
        fresh = (best < 0) & (now < int(20 / STEP))
        best, arg = np.where(fresh, np.float32(0), best), np.where(fresh, np.int16(-1), arg)
        score[f:e], came[f:e] = best + obs[f:e, None], arg
        top[f:e], top_at[f:e] = score[f:e].max(1), score[f:e].argmax(1)
    first = max(0, n - hi)
    f, p = np.unravel_index(int(np.argmax(score[first:n])), score[first:n].shape)
    f, out = int(f) + first, []
    while f >= 0:
        out.append(f)
        back = came[f, p]
        if back < 0:
            break
        f, p = f - int(per[p]), int(back)
    return np.array(out[::-1]) * STEP


def _snap(beats: np.ndarray, hits: np.ndarray) -> np.ndarray:
    """Beats moved onto a clear hit close by."""
    clear, out = np.percentile(hits, 96), np.array(beats, dtype=float)
    for k, x in enumerate(beats):
        i = int(round(x * 1000))
        lo, hi = max(0, i - 18), min(len(hits), i + 24)
        if hi - lo > 3:
            j = lo + int(np.argmax(hits[lo:hi] * (1 - 0.3 * np.abs(np.arange(lo, hi) - i) / 18)))
            if hits[j] > clear * 0.5:
                out[k] = j / 1000
    return out


# ------------------------------------------------------- 2. possible grids ---

def _line(times: np.ndarray, idx: np.ndarray) -> tuple[float, float]:
    for _ in range(3):
        (t, p), *_ = np.linalg.lstsq(np.c_[np.ones(len(idx)), idx], times, rcond=None)
        off = np.abs(times - t - p * idx)
        ok = off <= max(0.012, float(np.median(off)) * 2)
        if ok.all() or ok.sum() < max(3, len(times) * 0.5):
            break
        times, idx = times[ok], idx[ok]
    return float(t), float(p)


def _candidates(chains: list[np.ndarray]) -> list[tuple[float, float, float]]:
    """(time of a beat, period, half the length it was fitted to), folded to 100-200 BPM."""
    out = []
    for b in chains:
        n = len(b)
        for size, step in ((4, 2), (8, 4), (16, 8), (32, 16), (64, 32), (128, 64), (n, n)):
            for k in range(0, n - size + 1, step):
                x = b[k:k + size]
                middle = float(np.median(np.diff(x)))
                if middle <= 0:
                    continue
                t, p = _line(x, np.r_[0, np.cumsum(np.maximum(0, np.round(np.diff(x) / middle)))])
                if not 0.17 < p < 1.1:
                    continue
                t, r = t + p * np.round(((x[0] + x[-1]) / 2 - t) / p), (x[-1] - x[0]) / 2 + 1
                if p < SLOWEST * 0.999:                  # which of the two halves is the beat is open
                    while p < SLOWEST * 0.999:
                        p *= 2
                    out += [(t, p, r), (t + p / 2, p, r)]
                else:
                    out.append((t, p / 2 if p > 2 * SLOWEST else p, r))
    out.sort(key=lambda c: -c[2])                        # long ones first; skip what one of them already says
    kept, n = np.zeros((MAX_GRIDS, 3)), 0
    for t, p, r in out:
        b = kept[:n][np.abs(kept[:n, 1] / p - 1) < 0.004]
        if len(b):
            def apart(x, b=b, t=t, p=p):
                return np.abs((((x - b[:, 0]) / b[:, 1] - (x - t) / p) + 0.5) % 1 - 0.5) * p
            if ((apart(t - r) < 0.005) & (apart(t + r) < 0.005)).any():
                continue
        kept[n] = t, p, r
        n += 1
        if n >= MAX_GRIDS:
            break
    return [tuple(x) for x in kept[:n]]


# --------------------------------------------------- 3. through the song ---

def _table(grids, worth: np.ndarray) -> np.ndarray:
    """What every grid brings in per cell, as half, normal or double time, whichever is best around there."""
    n = len(worth)
    cells = int(np.ceil(n / 1000 / CELL))
    out, ker = np.zeros((len(grids), cells), np.float32), np.ones(24) / 24
    for k, (t, p, _) in enumerate(grids):
        lines = np.arange(t - np.floor(t / p) * p, n / 1000 - 0.002, p / 2)
        v = worth[np.minimum(np.round(lines * 1000).astype(int), n - 1)] - LINE_COST
        cell, j = np.minimum((lines / CELL).astype(int), cells - 1), np.arange(len(lines)) % 4
        a, half, b = (np.bincount(cell[m], v[m], minlength=cells) for m in (j == 0, j % 2 == 1, j == 2))
        kinds = np.stack([a + b, (a + b + half) * 0.9, a, b])
        around = np.stack([np.convolve(x, ker, "same")[:cells] if cells >= 24 else np.full(cells, x.mean()) for x in kinds])
        out[k] = kinds[np.argmax(around, 0), np.arange(cells)]
    return out


def _path(table: np.ndarray, price: float) -> tuple[list[list[int]], float]:
    """Runs of [grid, first cell, end cell] with the highest total, and that total."""
    n, cells = table.shape
    best, came, own = table[:, 0].copy(), np.zeros((n, cells), np.int32), np.arange(n)
    for m in range(1, cells):
        k = int(np.argmax(best))
        other = best[k] - price
        stay = best >= other
        came[:, m] = np.where(stay, own, k)
        best = np.where(stay, best, other) + table[:, m]
    at = [int(np.argmax(best))]
    for m in range(cells - 1, 0, -1):
        at.append(int(came[at[-1], m]))
    runs: list[list[int]] = []
    for m, k in enumerate(at[::-1]):
        if runs and runs[-1][0] == k:
            runs[-1][2] = m + 1
        else:
            runs.append([k, m, m + 1])
    return runs, float(best.max())


# --------------------------------------------------- 4. onto the hits -------

def _tune(grid, a: float, b: float, sharp: np.ndarray):
    """Slide and stretch a grid between a and b until its lines sit on the hits."""
    t, p, _ = grid
    first = int(np.ceil((a - t) / p))
    count = int(np.floor((b - t) / p)) - first + 1
    if count < 4:
        return grid
    t0, i, mid = t + first * p, np.arange(count), (count - 1) / 2
    reach = min(0.03, p * 0.08)
    shift = bend = 0.0
    fine = np.arange(-0.003, 0.0031, 0.001)
    for shifts, bends in ((np.arange(-reach, reach + 0.001, 0.003), np.arange(-0.03, 0.031, 0.003)), (fine, fine)):
        best = (-1.0, 0.0, 0.0)
        for q in bends:
            lines = np.round((t0 + shift + i * p + (i - mid) / mid * (bend + q)) * 1000).astype(int)
            for s in shifts:
                v = sharp[np.clip(lines + int(round(s * 1000)), 0, len(sharp) - 1)].mean() - 1e-3 * (abs(s) + abs(q))
                if v > best[0]:
                    best = (float(v), shift + s, bend + q)
        _, shift, bend = best
    p2 = p + bend / mid
    return t0 + shift - bend + p2 * round(mid), p2, (b - a) / 2


def _rounded(grid, a: float, b: float):
    """The same grid with a whole or half BPM, when that barely moves its ends."""
    t, p, r = grid
    for s in (1, 0.5):
        near = round(60 / p / s) * s
        if abs(near - 60 / p) < 0.35 and abs(60 / near - p) * (b - a) / p < 0.06:
            yield t + round(((a + b) / 2 - t) / p) * p, 60 / near, r


def _glued(runs, grids):
    """One grid for stretches close to each other with nearly the same tempo."""
    for i, (k, x, e) in enumerate(runs):
        for l, s, y in runs[i + 1:i + 5]:
            p, q = grids[k][1], grids[l][1]
            if abs(p / q - 1) > 0.012:
                continue
            c1, c2 = (x + e) / 2 * CELL, (s + y) / 2 * CELL
            t1 = grids[k][0] + round((c1 - grids[k][0]) / p) * p
            t2 = grids[l][0] + round((c2 - grids[l][0]) / q) * q
            m = (p * (e - x) + q * (y - s)) / (e - x + y - s)
            for z in range(round((t2 - t1) / m) - 1, round((t2 - t1) / m) + 2):
                if z > 3 and abs((t2 - t1) / z / m - 1) < 0.012:
                    yield (t1, (t2 - t1) / z, (y - x) * CELL / 2), x * CELL, y * CELL


# --------------------------------------------------- 5. what is real --------

def apart(p: float, q: float) -> float:
    """How far two tempos are from each other when half and double count as the same."""
    r = np.log2(p / q)
    return abs(2 ** (r - round(r)) - 1)


def _weigh(grids, table, runs):
    """The main tempo, and per run how much better it fits than simply going on with the main tempo."""
    support: dict[float, float] = {}
    for k, x, y in runs:
        p = grids[k][1]
        same = next((q for q in support if apart(p, q) <= 0.006), p)
        support[same] = support.get(same, 0.0) + max(0.0, float(table[k, x:y].sum()))
    main = max(support, key=support.get)
    near = np.flatnonzero([apart(g[1], main) <= 0.006 for g in grids])
    gain = [float(table[k, x:y].sum() - table[near, x:y].sum(1).max()) for k, x, y in runs]
    return main, gain, [apart(grids[k][1], main) > 0.006 for k, _, _ in runs]


def _settle(grids, table, runs):
    table = table.copy()
    for _ in range(12):
        main, gain, other = _weigh(grids, table, runs)
        groups: list[list[int]] = []
        for i, o in enumerate(other):
            if o and groups and groups[-1][-1] == i - 1:
                groups[-1].append(i)
            elif o:
                groups.append([i])
        bad = []
        for g in groups:
            long = [(runs[i][2] - runs[i][1]) * CELL for i in g]
            ratio = [2 ** (np.log2(grids[runs[i][0]][1] / main) % 1) for i in g]
            triplet = sum(s for s, r in zip(long, ratio) if min(abs(r / (4 / 3) - 1), abs(r / 1.5 - 1)) < 0.008)
            total = sum(gain[i] for i in g)
            if total < (NEED_TRIPLET if triplet > 0.5 * sum(long) else NEED) or total / sum(long) < 0.2:
                bad.append(g)
        if not bad:
            break
        far = np.array([apart(x[1], main) > 0.006 for x in grids])
        for g in bad:
            table[far, runs[g[0]][1]:runs[g[-1]][2]] -= 3.0
        runs, _ = _path(table, CHANGE_LAST)
    return runs


def _counted(grid, a: float, b: float, beat: np.ndarray, down: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """What the tracker says on the 8 half beats of a bar: is it a beat, is it the first one?"""
    t, p = grid[0], grid[1] / 2
    k = np.arange(int(np.ceil((a - t) / p)), int(np.floor((b - t) / p)) + 1)
    at = np.round((t + k * p) * 50).astype(int)
    out = []
    for x in (beat, down):
        v = np.max([x[np.clip(at + d, 0, len(x) - 1)] for d in (-1, 0, 1, 2)], axis=0)
        out.append(np.array([v[k % 8 == j].mean() if (k % 8 == j).any() else 0.0 for j in range(8)]))
    return out[0], out[1]


def _moved(grid, a: float, at: float, b: float, beat: np.ndarray, down: np.ndarray, reach: float = 16.0) -> tuple[float, float, float]:
    """How clearly the beat moves by half a beat at a time, how clearly the first beat of the bar moves, and how clear the
    beat is on the less clear side (0..1)."""
    (b1, d1), (b2, d2) = (_counted(grid, x, y, beat, down) for x, y in ((max(a, at - reach), at - 0.5), (at + 0.5, min(b, at + reach))))
    s1, s2 = b1[::2].mean() - b1[1::2].mean(), b2[::2].mean() - b2[1::2].mean()
    i, j = int(np.argmax(d1)), int(np.argmax(d2))
    return (min(abs(s1), abs(s2)) if s1 * s2 < 0 else 0.0), float(min(d1[i] - d1[j], d2[j] - d2[i])), \
        float(min(max(x[::2].mean(), x[1::2].mean()) for x in (b1, b2)))


def _same_offset(grids, table, runs, beat, down):
    """Parts with the same tempo become one grid, unless the beats or the first beat of the bar clearly moved."""
    runs = [list(r) for r in runs]
    while len(runs) > 1:
        best = None
        for i, ((k, x, e), (l, s, y)) in enumerate(zip(runs[:-1], runs[1:])):
            if apart(grids[k][1], grids[l][1]) > 0.006:
                continue
            near = np.flatnonzero([apart(g[1], grids[k][1]) <= 0.006 for g in grids])
            total = table[near, x:y].sum(1)
            lost = float(table[k, x:e].sum() + table[l, s:y].sum() - total.max())
            at = s * CELL
            half, bar, clear = _moved(grids[int(near[int(np.argmax(total))])], x * CELL, at, y * CELL, beat, down)
            half_beat = min(grids[k][1], grids[l][1]) / 2
            off = abs((at - grids[k][0]) % half_beat - (at - grids[l][0]) % half_beat)
            off = min(off, half_beat - off) * 1000
            if clear >= CLEAR_MOVE and off >= MOVE_MS and min(e - x, y - s) >= MOVE_PART and (half >= MOVED_HALF or bar >= MOVED_BAR):
                continue
            if clear < CLEAR:
                lost *= 0.4                              # a quiet part says little about where the beat is
            if best is None or lost < best[0]:
                best = lost, i, [int(near[int(np.argmax(total))]), x, y]
        if best is None or best[0] >= NEED_SHIFT:
            break
        runs[best[1]:best[1] + 2] = [best[2]]
    return runs


def stretches(hits: np.ndarray, beat_frames: np.ndarray, down_frames: np.ndarray, beats) -> list[Stretch]:
    """The steady parts of a song in order, without gaps. `hits` per millisecond, the tracker's frames at 50 per second."""
    said = 1 / (1 + np.exp(-np.maximum(beat_frames, down_frames).astype(float)))
    hits = np.asarray(hits, dtype=float) / (np.percentile(hits, 99) + 1e-12)
    chains = [_snap(x, hits) for x in (_chain(*_observe(hits, said)), np.asarray(beats, dtype=float) - 0.004)]
    n = len(hits)
    act = np.interp(np.arange(n), np.arange(len(said)) * 20, said)
    near = np.clip(hits / _usual(hits, 2000, 500), 0, 1)
    soft = near.copy()
    for d in range(1, 13):                               # a little early or late is still good
        f = 1 - (d / 13) ** 2
        soft[d:] = np.maximum(soft[d:], near[:-d] * f)
        soft[:-d] = np.maximum(soft[:-d], near[d:] * f)
    worth, sharp = act * (0.7 + 0.5 * soft) + 0.3 * soft, soft + 0.2 * act

    grids = _candidates([x for x in chains if len(x) > 4])
    if not grids:
        return []
    table = _table(grids, worth)
    runs, value = _path(table, CHANGE)
    for turn in range(4):
        new = []
        for grid, x, y in [(grids[k], x * CELL, y * CELL) for k, x, y in runs] + list(_glued(runs, grids)):
            grid = _tune(grid, x, y, sharp)
            new += [grid, *_rounded(grid, x, y)]
        grids, table, before = grids + new, np.vstack([table, _table(new, worth)]), value
        runs, value = _path(table, CHANGE)
        if turn and value < before + 0.5:
            break
    end = n / 1000
    return [Stretch(x * CELL, min(y * CELL, end), float(grids[k][0]), float(grids[k][1])) for k, x, y in _same_offset(
        grids, table, _settle(grids, table, runs), *(1 / (1 + np.exp(-np.asarray(x, dtype=float))) for x in (beat_frames, down_frames)))]
