// Draws the track: the full-width waveform, and the magnified view inside the lens.

const css = (L, C, h, a = 1) => `oklch(${L} ${C} ${h} / ${a})`;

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

export class Wave {
  constructor(dim, lit, view) {
    this.layers = [dim, lit];
    this.view = view;
    this.clearData();
  }

  clearData() { this.data = null; this.cols = 0; this.beats = []; this.duration = 0; this.lastView = ''; }

  load(bytes, rate, track, hueOf) {
    this.data = bytes;
    this.cols = bytes.length / 3;
    this.rate = rate;
    this.duration = track.duration;
    this.beats = beatsOf(track.grid, track.duration);
    this.regions = track.key_regions.length ? track.key_regions.map(r => ({ start: r.start, hue: hueOf(r.key.camelot) }))
      : [{ start: 0, hue: hueOf(track.key.camelot) }];
    this.lastView = '';
    this.draw();
  }

  clear() { this.clearData(); this.draw(); }

  hueAt(t) {
    let h = this.regions[0].hue;
    for (const r of this.regions) if (r.start <= t + 0.01) h = r.hue;
    return h;
  }

  bassAt(t) {
    if (!this.data) return 0;
    const i = Math.min(this.cols - 1, Math.max(0, Math.floor(t * this.rate)));
    let v = 0;
    for (let k = 0; k < 6; k++) v = Math.max(v, this.data[Math.max(0, i - k) * 3] || 0);
    return v / 255;
  }

  /** Loudest value per band (0..1) for n equal slices between two columns. */
  slices(from, to, n) {
    const out = [0, 1, 2].map(() => new Float32Array(n)), step = (to - from) / n, d = this.data;
    for (let x = 0; x < n; x++) {
      const a = Math.floor(from + x * step), b = Math.max(a + 1, Math.floor(from + (x + 1) * step));
      for (let i = Math.max(0, a); i < b && i < this.cols; i++) {
        for (let k = 0; k < 3; k++) out[k][x] = Math.max(out[k][x], d[i * 3 + k] / 255);
      }
    }
    return out;
  }

  shape(g, v, mid, height) {                       // one mirrored band as a single outline
    const n = v.length;
    g.beginPath();
    g.moveTo(0, mid);
    for (let x = 0; x < n; x++) g.lineTo(x + 0.5, mid - v[x] * height);
    g.lineTo(n, mid);
    for (let x = n - 1; x >= 0; x--) g.lineTo(x + 0.5, mid + v[x] * height);
    g.closePath();
    g.fill();
  }

  draw() {
    const dpr = Math.min(2, devicePixelRatio || 1);
    const w = Math.round(this.layers[0].clientWidth * dpr), h = Math.round(this.layers[0].clientHeight * dpr);
    if (!w || !h) return;
    for (const c of this.layers) { c.width = w; c.height = h; }
    const mid = h / 2;
    if (!this.data) {                              // a quiet line while there is nothing to show
      const g = this.layers[0].getContext('2d');
      g.fillStyle = 'rgb(255 255 255 / .3)';
      g.fillRect(0, mid - dpr, w, 2 * dpr);
      return;
    }
    const soft = this.slices(0, this.duration * this.rate, w).map(v => {   // light smoothing: liquid, but every hit stays visible
      const o = new Float32Array(w), at = x => v[Math.min(w - 1, Math.max(0, x))];
      for (let x = 0; x < w; x++) o[x] = (at(x - 2) + 2 * at(x - 1) + 3 * v[x] + 2 * at(x + 1) + at(x + 2)) / 9;
      return o;
    });
    this.layers.forEach((c, lit) => {
      const g = c.getContext('2d');
      const fill = (L, C, a) => {                  // colour follows the key along the track
        const grad = g.createLinearGradient(0, 0, w, 0);
        this.regions.forEach((r, i) => {
          const x = Math.min(1, Math.max(0, r.start / this.duration));
          if (i) grad.addColorStop(Math.max(0, x - 0.001), css(L, C, this.regions[i - 1].hue, a));
          grad.addColorStop(x, css(L, C, r.hue, a));
        });
        return grad;
      };
      g.fillStyle = lit ? fill(0.72, 0.16, 0.95) : fill(0.7, 0.11, 0.42);
      this.shape(g, soft[0], mid, mid * 0.96);
      g.fillStyle = lit ? fill(0.87, 0.1, 0.95) : fill(0.84, 0.06, 0.42);
      this.shape(g, soft[1], mid, mid * 0.8);
      g.fillStyle = lit ? 'rgb(255 255 255 / .96)' : 'rgb(255 255 255 / .46)';
      this.shape(g, soft[2], mid, mid * 0.72);
    });
  }

  /** The lens: about 5 seconds around t, with beats and bar numbers. */
  drawLens(t, seconds = 5) {
    const c = this.view, dpr = Math.min(2, devicePixelRatio || 1);
    const w = Math.round(c.clientWidth * dpr), h = Math.round(c.clientHeight * dpr);
    if (!this.data || !w || !h) return;
    const stamp = `${t.toFixed(3)} ${w} ${h}`;
    if (stamp === this.lastView) return;           // nothing moved
    this.lastView = stamp;
    if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
    const g = c.getContext('2d'), from = t - seconds / 2, hue = this.hueAt(t);
    g.clearRect(0, 0, w, h);
    const mid = h * 0.53, n = Math.round(w / dpr / 1.5), half = h * 0.33;
    const v = this.slices(from * this.rate, (from + seconds) * this.rate, n);
    g.save();
    g.scale(w / n, 1);
    g.fillStyle = css(0.68, 0.17, hue);
    this.shape(g, v[0], mid, half);
    g.fillStyle = css(0.85, 0.11, hue);
    this.shape(g, v[1], mid, half * 0.82);
    g.fillStyle = '#fff';
    this.shape(g, v[2], mid, half * 0.72);
    g.restore();
    g.font = `600 ${11.5 * dpr}px Mona, sans-serif`;
    g.textAlign = 'center';
    for (const b of this.beats) {
      if (b.t < from - 0.1) continue;
      if (b.t > from + seconds + 0.1) break;
      const x = (b.t - from) / seconds * w, tall = h * (b.down ? 0.1 : 0.045);
      g.fillStyle = `rgb(255 255 255 / ${b.down ? 0.95 : 0.5})`;
      g.fillRect(x - dpr * 0.75, h * 0.17, dpr * 1.5, tall);
      g.fillRect(x - dpr * 0.75, h * 0.9 - tall, dpr * 1.5, tall);
      if (b.down) g.fillText(b.bar, x, h * 0.145);
    }
    g.fillStyle = '#fff';
    g.shadowColor = 'rgb(0 0 0 / .7)';
    g.shadowBlur = 6 * dpr;
    g.beginPath();
    g.roundRect(w / 2 - 1.25 * dpr, h * 0.17, 2.5 * dpr, h * 0.73, 2 * dpr);
    g.fill();
    g.shadowBlur = 0;
  }
}
