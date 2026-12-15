// Liquid glass: bends whatever is behind an element the way a thick, rounded pane would.
// For every element we draw a displacement map from its real size and corner radius, then use it
// as an SVG filter in backdrop-filter. Only Chromium (Edge, Chrome) can do that; other browsers
// and people who prefer less transparency get frosted glass from the stylesheet.

const NS = 'http://www.w3.org/2000/svg';
const defs = document.getElementById('glass-defs');
export const canBend = !!navigator.userAgentData?.brands.some(b => b.brand === 'Chromium')
  && !matchMedia('(prefers-reduced-transparency: reduce)').matches;
let serial = 0;

// How far light is pushed at a distance t (0 = rim, 1 = flat part) of a convex bevel.
// Surface height is a squircle; the angle comes from Snell's law with glass at 1.5.
const PROFILE = (() => {
  const n = 128, out = new Float32Array(n + 1);
  const height = t => Math.pow(1 - Math.pow(1 - t, 4), 0.25);
  let max = 0;
  for (let i = 0; i <= n; i++) {
    const t = Math.max(i / n, 0.004), d = 0.001;
    const slope = (height(Math.min(1, t + d)) - height(Math.max(0, t - d))) / (2 * d);
    const angle = Math.atan(slope), bent = Math.asin(Math.sin(angle) / 1.5);
    out[i] = Math.tan(angle - bent) * (height(t) + 0.35);
    max = Math.max(max, out[i]);
  }
  return out.map(v => v / max);
})();

function drawMap(w, h, radius, bevel) {
  const c = document.createElement('canvas');
  c.width = w; c.height = h;
  const g = c.getContext('2d'), img = g.createImageData(w, h), px = img.data;
  const r = Math.min(radius, w / 2, h / 2), hw = w / 2, hh = h / 2;
  for (let y = 0, p = 0; y < h; y++) {
    for (let x = 0; x < w; x++, p += 4) {
      const cx = x + 0.5 - hw, cy = y + 0.5 - hh;
      const qx = Math.abs(cx) - (hw - r), qy = Math.abs(cy) - (hh - r);
      let nx = 0, ny = 0, inside;
      if (qx > 0 && qy > 0) {                       // corner: normal points away from its centre
        const len = Math.hypot(qx, qy) || 1;
        inside = r - len; nx = qx / len; ny = qy / len;
      } else if (qx > qy) { inside = r - qx; nx = 1; } else { inside = r - qy; ny = 1; }
      let dx = 0, dy = 0;
      if (inside < bevel) {
        const t = Math.max(0, inside) / bevel * 128, i = Math.min(127, t | 0);
        const push = PROFILE[i] + (PROFILE[i + 1] - PROFILE[i]) * (t - i);
        dx = -Math.sign(cx) * nx * push;            // sample from further inside
        dy = -Math.sign(cy) * ny * push;
      }
      px[p] = 127.5 + dx * 127; px[p + 1] = 127.5 + dy * 127; px[p + 2] = 128; px[p + 3] = 255;
    }
  }
  g.putImageData(img, 0, 0);
  return c.toDataURL();
}

const make = (name, attrs, parent) => {
  const e = document.createElementNS(NS, name);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  parent.append(e);
  return e;
};

/** bevel: width of the rounded rim in px; bend: how strongly it refracts in px; blur: frosting. */
export function glass(el, { bevel = 18, bend = 46, blur = 2, after = '' } = {}) {
  if (!canBend) return;
  const id = `glass-${++serial}`;
  const f = make('filter', { id, x: 0, y: 0, width: '100%', height: '100%', primitiveUnits: 'userSpaceOnUse',
    'color-interpolation-filters': 'sRGB' }, defs);
  const map = make('feImage', { x: 0, y: 0, preserveAspectRatio: 'none', result: 'map' }, f);
  make('feGaussianBlur', { in: 'SourceGraphic', stdDeviation: blur, edgeMode: 'duplicate', result: 'soft' }, f);
  make('feDisplacementMap', { in: 'soft', in2: 'map', scale: bend * 2, xChannelSelector: 'R', yChannelSelector: 'G' }, f);
  let last = '';
  const update = () => {
    const w = el.offsetWidth, h = el.offsetHeight;
    if (!w || !h || last === `${w}x${h}`) return;
    last = `${w}x${h}`;
    const radius = parseFloat(getComputedStyle(el).borderTopLeftRadius) || 0;
    map.setAttribute('href', drawMap(w, h, radius, Math.min(bevel, w / 2, h / 2)));
    map.setAttribute('width', w); map.setAttribute('height', h);
    el.style.backdropFilter = `url(#${id}) ${after}`;
  };
  let timer;
  new ResizeObserver(() => {
    map.setAttribute('width', el.offsetWidth); map.setAttribute('height', el.offsetHeight);   // stretch now, redraw when it settles
    clearTimeout(timer); timer = setTimeout(update, 90);
  }).observe(el);
  update();
}
