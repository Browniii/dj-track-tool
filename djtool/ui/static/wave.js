// Draws the track: the whole waveform once, and the zoomed strip around the playhead.
const BANDS = ['#2f6fe0', '#e8923a', '#f4f6f8'];                         // bass, mids, highs

/** Beats from grid markers: straight tempo between markers, the same grid the DJ programs get. */
export function beatsOf(grid, duration) {
  const out = [];
  if (!grid.length) return out;
  const first = grid[0], step = 60 / first.bpm;
  for (let k = 1, t = first.time - step; t > 0; k++, t -= step) {       // run the grid back to the start of the file
    out.unshift({ t, down: (((first.bar_beat - 1 - k) % first.meter) + first.meter) % first.meter === 0 });
  }
  grid.forEach((m, i) => {
    const end = grid[i + 1]?.time ?? duration, len = 60 / m.bpm;
    for (let n = 0, t = m.time; t < end - len * 0.3; n++, t = m.time + n * len) {
      out.push({ t, down: (m.bar_beat - 1 + n) % m.meter === 0 });
    }
  });
  let bar = 0;
  for (const b of out) if (b.down) b.bar = ++bar;
  return out;
}

const fit = c => {                                                       // canvas pixels = screen pixels
  const dpr = devicePixelRatio || 1, w = Math.round(c.clientWidth * dpr), h = Math.round(c.clientHeight * dpr);
  if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
  return [c.getContext('2d'), w, h, dpr];
};

export class Wave {
  constructor(whole, zoom) {
    this.whole = whole;
    this.zoom = zoom;
    this.seconds = 12;
    this.clear();
  }

  clear() { this.data = null; this.cols = 0; this.track = null; this.beats = []; this.draw(); this.drawZoom(0); }
  setTrack(track, rate) { this.track = track; this.rate = rate; this.data = null; this.beats = beatsOf(track.grid, track.duration); this.draw(); }
  setData(bytes) { this.data = bytes; this.cols = bytes.length / 3; this.draw(); }

  bars(g, from, to, w, h) {                                              // loudest value per pixel, three bands on top of each other
    const step = (to - from) / w, d = this.data, mid = h / 2;
    for (let k = 0; k < 3; k++) {
      g.fillStyle = BANDS[k];
      g.beginPath();
      for (let x = 0; x < w; x++) {
        const a = Math.floor(from + x * step), b = Math.min(this.cols, Math.max(a + 1, Math.floor(from + (x + 1) * step)));
        if (a < 0) continue;                                             // before the track starts
        let v = 0;
        for (let i = a * 3 + k; i < b * 3; i += 3) if (d[i] > v) v = d[i];
        if (v) { const y = v / 255 * mid * [1, 0.8, 0.6][k]; g.rect(x, mid - y, 1, y * 2); }
      }
      g.fill();
    }
  }

  draw() {
    const [g, w, h] = fit(this.whole);
    g.clearRect(0, 0, w, h);
    if (this.data && w) this.bars(g, 0, this.track.duration * this.rate, w, h);
  }

  drawZoom(t) {
    const [g, w, h, dpr] = fit(this.zoom);
    g.clearRect(0, 0, w, h);
    if (!this.track || !w) return;
    const from = t - this.seconds / 2, px = s => Math.round((s - from) / this.seconds * w), top = 15 * dpr;
    for (const s of this.track.sections) {
      if (!s.drop || s.end < from || s.start > from + this.seconds) continue;
      g.fillStyle = 'rgb(255 138 61 / .16)';
      g.fillRect(px(s.start), 0, px(s.end) - px(s.start), h);
    }
    if (this.data) {
      g.save();
      g.translate(0, top);
      this.bars(g, from * this.rate, (from + this.seconds) * this.rate, w, h - top);
      g.restore();
    }
    g.font = `${11 * dpr}px "Segoe UI", sans-serif`;
    const everyBeat = this.seconds <= 20;
    let lo = 0, hi = this.beats.length;                                  // first beat on screen
    while (lo < hi) { const m = (lo + hi) >> 1; if (this.beats[m].t < from) lo = m + 1; else hi = m; }
    for (let i = lo; i < this.beats.length && this.beats[i].t < from + this.seconds; i++) {
      const b = this.beats[i], x = px(b.t);
      if (!b.down && !everyBeat) continue;
      g.fillStyle = b.down ? 'rgb(255 255 255 / .7)' : 'rgb(255 255 255 / .25)';
      g.fillRect(x, b.down ? 0 : top, dpr, h);
      if (b.down && (everyBeat || b.bar % 4 === 1)) g.fillText(b.bar, x + 4 * dpr, 11 * dpr);
    }
    for (const s of this.track.sections) {
      if (s.start < from || s.start > from + this.seconds) continue;
      g.fillStyle = s.drop ? '#ff8a3d' : '#58c98b';
      g.fillRect(px(s.start), 0, 2 * dpr, h);
      g.fillText(s.label, px(s.start) + 5 * dpr, h - 5 * dpr);
    }
    g.fillStyle = '#ff3b3b';
    g.fillRect(Math.round(w / 2) - dpr, 0, 2 * dpr, h);
  }
}
