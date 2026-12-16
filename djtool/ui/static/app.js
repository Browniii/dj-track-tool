import { TEXT } from './text.js';
import { Wave } from './wave.js';

const $ = id => document.getElementById(id);
const token = document.querySelector('meta[name=token]').content;
const audio = $('audio');

const S = {
  tracks: [], byId: new Map(), list: [], jobs: new Map(), current: null, picked: null, marks: new Set(), section: -1, notation: 'camelot', canGet: false, rate: 150,
  sort: { by: 'added', up: false }, mixes: false, logs: new Map(), openLogs: new Set(), sheet: null,
};

// ---- small helpers -------------------------------------------------------
const el = (tag, props = {}, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === 'class') e.className = v;
    else if (k === 'style') for (const [p, x] of Object.entries(v)) e.style.setProperty(p, x);
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (v === true) e.setAttribute(k, '');
    else if (v !== false && v != null) e.setAttribute(k, v);
  }
  e.append(...kids.filter(k => k != null && k !== false && k !== ''));
  return e;
};
const mmss = t => `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, '0')}`;
const idle = fn => { let due; return () => { due ??= requestAnimationFrame(() => { due = null; fn(); }); }; };     // at most once a frame
const media = (id, part) => `/api/track/${id}/${part}?t=${encodeURIComponent(token)}`;
const keyText = k => k?.[S.notation] || '';
const bpmText = t => t.variable && Math.round(t.bpm_min) !== Math.round(t.bpm_max)
  ? `${Math.round(t.bpm_min)}–${Math.round(t.bpm_max)}` : `${Math.round(t.bpm * 10) / 10}${t.tempo_sure === false ? ' ?' : ''}`;
const sectionBpm = s => Math.round(s.bpm[0]) === Math.round(s.bpm[1]) ? String(Math.round(s.bpm[0] * 10) / 10) : `${Math.round(s.bpm[0])}–${Math.round(s.bpm[1])}`;
const hueOf = camelot => camelot ? (parseInt(camelot) * 30 + 25) % 360 : 0;     // one step round the wheel = 30 degrees

async function api(path, body) {
  let r;
  try {
    r = await fetch(`/api/${path}`, body === undefined ? { headers: { 'X-Token': token } }
      : { method: 'POST', headers: { 'X-Token': token, 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  } catch { throw new Error(TEXT.lost); }
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || r.statusText);
  return data;
}

let toastTimer;
function toast(message, action) {                                          // action: [label, what it does]
  $('toast').replaceChildren(message, ...(action ? [el('button', { onclick: () => { $('toast').classList.remove('show'); action[1](); } }, action[0])] : []));
  $('toast').classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $('toast').classList.remove('show'), (action ? 8000 : 2600) + message.length * 45);
}
const guard = fn => async (...a) => { try { return await fn(...a); } catch (e) { toast(e.message); } };

// ---- player --------------------------------------------------------------
const wave = new Wave($('wave'), $('zoom'));
const duration = () => S.current?.duration || 0;
const play = () => audio.play().catch(e => { if (e.name !== 'AbortError') toast(TEXT.playback_failed); });
const toggle = () => { if (S.current) audio.paused ? play() : audio.pause(); };
const seek = t => { if (S.current) { audio.currentTime = Math.min(duration() - 0.05, Math.max(0, t)); showTime(); } };

let shown = '';
const showTime = idle(() => {
  if (!S.current) return;
  const t = audio.currentTime, text = mmss(t);
  wave.drawZoom(t);
  $('playhead').style.transform = `translateX(${(t / duration() * $('overview').clientWidth).toFixed(1)}px)`;
  if (text !== shown) {
    shown = text;
    $('clock').replaceChildren(text, el('i', {}, ` / ${mmss(duration())}`));
    $('overview').setAttribute('aria-valuenow', Math.round(t));
    $('overview').setAttribute('aria-valuetext', text);
  }
  const i = S.current.sections.findIndex(s => t >= s.start - 0.02 && t < s.end - 0.02);
  if (i !== S.section) {
    $('sections').children[S.section]?.classList.remove('on');
    $('sections').children[i]?.classList.add('on');
    S.section = i;
  }
  if (!audio.paused) showTime();                                         // keeps drawing only while something plays
});

function jump(step) {
  const s = S.current?.sections, t = audio.currentTime;
  if (!s) return;
  if (step > 0) seek(s.find(x => x.start > t + 0.05)?.start ?? t);
  else seek(s.findLast(x => x.start < t - 1.2)?.start ?? 0);            // a second press goes further back
}
function nextDrop() {
  const drops = S.current?.sections.filter(s => s.drop) || [];
  if (drops.length) seek((drops.find(d => d.start > audio.currentTime + 0.05) || drops[0]).start);
}
function playIcon() {
  $('play').querySelector('use').setAttribute('href', audio.paused ? '#i-play' : '#i-pause');
  $('play').ariaLabel = $('play').title = audio.paused ? TEXT.play : TEXT.pause;
  showTime();
}
for (const e of ['play', 'pause']) audio.addEventListener(e, playIcon);
audio.addEventListener('seeked', () => showTime());
audio.addEventListener('error', () => { if (S.current && audio.getAttribute('src')) toast(TEXT.playback_failed); });
$('play').onclick = toggle;
$('prev').onclick = () => jump(-1);
$('next').onclick = () => jump(1);
$('drop').onclick = nextDrop;

function setVolume(v) {
  audio.volume = v ** 2;                                                // feels even to the ear
  $('volume').value = v;
  localStorage.volume = v;
}
$('volume').oninput = e => setVolume(+e.target.value);

function dragOn(node, at, onPress) {                                    // the position follows the pointer straight away
  node.addEventListener('pointerdown', e => {
    if (!S.current || e.button) return;
    node.setPointerCapture(e.pointerId);
    const from = audio.currentTime, x0 = e.clientX, box = node.getBoundingClientRect();
    const move = ev => seek(at(ev.clientX, box, from, x0));
    if (onPress) move(e);
    node.addEventListener('pointermove', move);
    node.addEventListener('lostpointercapture', () => node.removeEventListener('pointermove', move), { once: true });
  });
}
dragOn($('overview'), (x, box) => (x - box.left) / box.width * duration(), true);
dragOn($('zoom'), (x, box, from, x0) => from - (x - x0) / box.width * wave.seconds);
$('zoom').addEventListener('wheel', e => {
  e.preventDefault();
  wave.seconds = Math.min(60, Math.max(3, wave.seconds * (e.deltaY > 0 ? 1.25 : 0.8)));
  showTime();
}, { passive: false });

// ---- the selected track --------------------------------------------------
let wanted = 0;
const select = guard(async (id, { reload = false, autoplay = false } = {}) => {
  if (S.current?.id === id && !reload) {
    if (S.picked !== id) { S.picked = id; drawRows(); }
    if (autoplay) play();
    return;
  }
  const mine = ++wanted, goOn = autoplay || !audio.paused, keep = reload ? audio.currentTime : 0;
  if (!reload) S.picked = id;
  drawRows();
  const track = await api(`track/${id}`);
  if (mine !== wanted) return;                                          // another track was picked meanwhile
  S.current = track;
  S.section = -1;
  shown = '';
  localStorage.track = id;
  document.title = `${track.artist ? `${track.artist} - ` : ''}${track.title}`;
  $('title').textContent = $('title').title = track.title;
  $('cover').hidden = false;
  showCover($('cover'), S.byId.get(id) || track);
  $('byline').textContent = $('byline').title = track.artist || TEXT.unknown_artist;
  const keys = track.key_regions.map(r => keyText(r.key)).filter((k, i, a) => k && k !== a[i - 1]);
  const info = {
    bpm: bpmText(track), key: keyText(track.key) + (keys.length > 1 ? ` +${keys.length - 1}` : ''),
    energy: track.energy, lufs: track.lufs?.toFixed(1),
  };
  $('facts').replaceChildren(...Object.entries(info).filter(f => f[1]).map(([k, v]) => el('div', {}, el('dt', {}, TEXT.facts[k]), el('dd', {}, v))));
  wave.setTrack(track, S.rate);
  $('sections').replaceChildren(...track.sections.map(s => {
    const key = keyText(s.key);
    return el('button', {
      class: s.drop ? 'drop' : '', title: `${s.label}, ${mmss(s.start)}, ${TEXT.bpm_of(sectionBpm(s))}${key ? `, ${key}` : ''}`, onclick: () => seek(s.start),
      style: { left: `${s.start / track.duration * 100}%`, width: `${(s.end - s.start) / track.duration * 100}%` },
    }, s.label, el('small', {}, track.key_regions.length > 1 ? `${sectionBpm(s)}  ${key}` : sectionBpm(s)));
  }));
  const drops = track.sections.some(s => s.drop);
  $('drop').textContent = drops ? TEXT.next_drop : TEXT.no_drops;
  for (const b of ['play', 'prev', 'next', 'open-details']) $(b).disabled = false;
  $('drop').disabled = !drops;
  $('overview').setAttribute('aria-valuemax', Math.round(track.duration));
  audio.src = media(id, 'audio');
  if (keep) audio.currentTime = keep;
  if (goOn) play();
  showTime();
  if (S.mixes) refresh();
  const r = await fetch(media(id, 'waveform'));                         // playing never waits for the picture
  if (r.ok && mine === wanted) {
    const bytes = new Uint8Array(await r.arrayBuffer());
    if (mine === wanted) { wave.setData(bytes); showTime(); }
  }
});

function blank() {
  S.current = S.picked = null;
  wanted++;
  audio.pause();
  audio.removeAttribute('src');
  $('title').textContent = $('title').title = TEXT.blank_title;
  $('cover').hidden = true;
  $('byline').textContent = $('byline').title = TEXT.blank_line;
  $('drop').textContent = TEXT.next_drop;
  $('clock').textContent = '';
  $('facts').replaceChildren();
  $('sections').replaceChildren();
  for (const b of ['play', 'prev', 'next', 'drop', 'open-details']) $(b).disabled = true;
  wave.clear();
}
new ResizeObserver(idle(() => { wave.draw(); showTime(); })).observe($('overview'));

// ---- library -------------------------------------------------------------
// Only the rows on screen exist in the page, so 50 or 50,000 tracks feel the same.
const ROW = 32, rows = $('rows'), pool = [];
const names = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' }), date = new Intl.DateTimeFormat(undefined, { dateStyle: 'short' });
const COLS = [['title', 'title'], ['artist', 'artist'], ['bpm', 'bpm', 1], ['key', 'key'], ['energy', 'energy'], ['drops', 'drops', 1], ['genre', 'genre'], ['quality', 'quality'],
  ['lufs', 'lufs', 1], ['length', 'duration', 1], ['added', 'added', 1]];
const WIDE = ['title', 'artist', 'genre'];                                // share the free space, the others have a fixed width
const DIM = ['artist', 'genre', 'quality', 'lufs', 'added', 'drops'];
const keyOrder = t => t.key.camelot ? parseInt(t.key.camelot) * 2 + (t.key.camelot.endsWith('B') ? 1 : 0) : 99;
const qualityText = t => t.fake ? TEXT.fake(t.format) : t.lossless || !t.kbps ? t.format : `${t.format} ${t.kbps}`;
const number = { quality: t => t.fake ? -1 : t.lossless ? 1e6 : t.kbps, bpm: t => t.bpm, key: keyOrder, energy: t => t.energy_score, drops: t => t.drops, lufs: t => t.lufs ?? -99, duration: t => t.duration, added: t => t.added };
const words = { title: t => t.title, artist: t => t.artist, genre: t => t.genres.join(', ') || '￿' };

function remember(t) {                                                  // the searchable text is made once, not on every key press
  t.text = `${t.artist} ${t.title} ${t.genres.join(' ')} ${t.moods.join(' ')} ${t.key.camelot} ${t.key.musical} ${qualityText(t)}`.toLowerCase();
  S.byId.set(t.id, t);
  return t;
}
function mixesWith(a, b) {                                              // same key, one step round the wheel, or relative major/minor
  const ka = a.key.camelot, kb = b.key.camelot;
  if (!ka || !kb || a.id === b.id) return false;
  const d = Math.abs(parseInt(ka) - parseInt(kb)), step = Math.min(d, 12 - d);
  return (ka.at(-1) === kb.at(-1) ? step <= 1 : step === 0) && [0.5, 1, 2].some(k => Math.abs(b.bpm * k / a.bpm - 1) <= 0.06);
}

const filters = ['filter', 'bpm-from', 'bpm-to', 'key', 'energy'];
function refresh({ top = false } = {}) {
  const find = ($('filter').value.toLowerCase().match(/"[^"]+"|[^\s"]+/g) || []).map(w => w.replaceAll('"', '')), key = $('key').value, energy = $('energy').value;
  const from = +$('bpm-from').value || 0, to = +$('bpm-to').value || Infinity, mix = S.mixes && (S.mixWith || S.current);
  const { by, up } = S.sort, dir = up ? 1 : -1;
  S.list = S.tracks.filter(t => t.bpm >= from && t.bpm <= to && (!key || t.key.camelot === key) && (!energy || t.energy === energy)
    && find.every(w => t.text.includes(w)) && (!mix || t.id === mix.id || mixesWith(mix, t)));
  const get = words[by] || number[by];
  S.list.sort(words[by] ? (a, b) => names.compare(get(a), get(b)) * dir : (a, b) => (get(a) - get(b)) * dir);
  const narrowed = filters.some(f => $(f).value) || S.mixes;
  $('clear').hidden = !narrowed;
  drawOutdated();
  $('spacer').style.height = `${S.list.length * ROW}px`;
  rows.querySelector('.empty')?.remove();
  if (!S.list.length) {
    const [title, line] = S.tracks.length ? TEXT.empty_filter : TEXT.empty_library;
    rows.append(el('div', { class: 'empty' }, el('b', {}, title), line));
  }
  if (top) rows.scrollTop = 0;
  if (S.marks.size) { const here = new Set(S.list.map(t => t.id)); for (const id of S.marks) if (!here.has(id)) S.marks.delete(id); }    // never act on songs you can't see
  drawMarked();
  for (const n of pool) n.track = null;
  drawRows();
}

const NO_ART = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7', noArt = new Set(), newCover = new Map();
const cover = t => `${media(t.id, 'thumb')}&v=${t.added}${newCover.get(t.id) || ''}`;
function showCover(img, t) {
  const url = cover(t);
  if (noArt.has(url)) return img.src = NO_ART;
  img.onerror = () => { noArt.add(url); img.onerror = null; img.src = NO_ART; };
  img.src = url;
}
function coverChanged(id) {
  newCover.set(id, `-${Date.now()}`);
  for (const n of pool) if (n.track?.id === id) showCover(n.cells[0].firstChild, n.track);
  if (S.current?.id === id) showCover($('cover'), S.byId.get(id) || S.current);
}
let thumbTimer;
function drawThumbs() {
  for (const n of pool) if (!n.hidden && n.track && n.cells[0].firstChild.src === NO_ART) showCover(n.cells[0].firstChild, n.track);
}

function makeRow() {
  const n = el('div', { class: 'row', role: 'option' }, ...COLS.map(([name, , num]) =>
    el('div', { class: `c-${name}${num ? ' num' : ''}${DIM.includes(name) ? ' dim' : ''}` }, ...(name === 'key' ? [el('span', { class: 'keyed' })] : name === 'title' ? [el('img', { class: 'thumb', alt: '' }), el('span')] : WIDE.includes(name) ? [el('span')] : []))));
  n.cells = [...n.children];
  pool.push(n);
  rows.append(n);
}
const drawRows = idle(() => {
  const first = Math.max(0, Math.floor(rows.scrollTop / ROW) - 4), count = Math.ceil(rows.clientHeight / ROW) + 9;
  while (pool.length < count) makeRow();
  const size = pool.length;
  pool.forEach((n, p) => {
    const i = first + ((p - first) % size + size) % size, t = i < first + count ? S.list[i] : null;      // a row keeps its node while on screen
    n.hidden = !t;
    if (!t) return;
    if (n.index !== i) { n.index = i; n.style.transform = `translateY(${i * ROW}px)`; n.classList.toggle('odd', i % 2 === 1); }
    if (n.track !== t) {
      n.track = t;
      [t.title, t.artist, t.genres.join(', ')].forEach((v, k) => { const c = n.cells[[0, 1, 6][k]]; c.lastChild.textContent = v; c.title = v; });
      n.cells[0].firstChild.src = NO_ART;
      const texts = [null, null, bpmText(t), null, t.energy, t.drops || '', null, qualityText(t), t.lufs?.toFixed(1) ?? '', mmss(t.duration), date.format(t.added * 1000)];
      texts.forEach((v, k) => { if (v !== null) n.cells[k].textContent = v; });
      n.cells[7].classList.toggle('fake', !!t.fake);
      n.cells[7].title = t.fake ? TEXT.fake_hint : '';
      const key = n.cells[3].firstChild;
      key.textContent = keyText(t.key);
      key.style.setProperty('--k', hueOf(t.key.camelot));
    }
    n.ariaSelected = String(S.marks.size ? S.marks.has(t.id) : t.id === S.picked);
  });
  clearTimeout(thumbTimer);                                             // covers load when scrolling pauses, so they never slow it down
  thumbTimer = setTimeout(drawThumbs, 90);
});
rows.addEventListener('scroll', drawRows, { passive: true });
new ResizeObserver(() => { drawRows(); placeGrips(); }).observe(rows);
rows.addEventListener('click', e => {
  const t = e.target.closest('.row')?.track;
  if (!t) return;
  if (e.shiftKey) return markTo(t);
  if (e.ctrlKey) {
    if (!S.marks.size && S.byId.has(S.picked)) S.marks.add(S.picked);
    S.marks.delete(t.id) || S.marks.add(t.id);
    S.picked = t.id;
    return drawMarked();
  }
  unmark();
  select(t.id);
});
rows.addEventListener('dblclick', e => { const t = e.target.closest('.row')?.track; if (t && !e.ctrlKey && !e.shiftKey) select(t.id, { autoplay: true }); });

// Several songs at once: Ctrl+click, Shift+click, Ctrl+A
function drawMarked() {
  const n = S.marks.size;
  $('count').textContent = n > 1 ? TEXT.marked(n) : $('clear').hidden ? (S.tracks.length ? TEXT.tracks(S.tracks.length) : '') : TEXT.some_tracks(S.list.length, S.tracks.length);
  drawRows();
}
function unmark() { if (S.marks.size) { S.marks.clear(); drawMarked(); } }
function markTo(t) {
  const a = Math.max(0, S.list.findIndex(x => x.id === S.picked)), b = S.list.indexOf(t);
  S.marks = new Set(S.list.slice(Math.min(a, b), Math.max(a, b) + 1).map(x => x.id));
  drawMarked();
}
const chosen = t => S.marks.size > 1 && S.marks.has(t.id) ? S.list.filter(x => S.marks.has(x.id)) : [t];

function reveal(i) {                                                    // scroll just enough to show row i
  const top = i * ROW, view = rows.clientHeight;
  if (top < rows.scrollTop) rows.scrollTop = top;
  else if (top + ROW > rows.scrollTop + view) rows.scrollTop = top + ROW - view;
}
let pickTimer;
function step(by) {
  if (!S.list.length) return;
  unmark();
  const i = S.list.findIndex(t => t.id === S.picked), to = Math.min(S.list.length - 1, Math.max(0, i < 0 ? 0 : i + by));
  S.picked = S.list[to].id;
  reveal(to);
  drawRows();
  clearTimeout(pickTimer);                                              // holding the arrow key skips past tracks without loading each one
  pickTimer = setTimeout(() => select(S.picked), 120);
}

// Dragging an edge moves space between two of the wide columns: [left, right, the edge it sits on]
const GRIPS = [['title', 'artist', 'title', 'right'], ['artist', 'genre', 'artist', 'right'], ['artist', 'genre', 'genre', 'left']];
const headOf = name => $('heads').querySelector(`.c-${name}`);
function setWidths(w) { for (const c of WIDE) w?.[c] > 0 ? $('table').style.setProperty(`--${c}`, `${w[c]}fr`) : $('table').style.removeProperty(`--${c}`); placeGrips(); }
function placeGrips() {
  const x0 = $('heads').getBoundingClientRect().left;
  $('heads').querySelectorAll('.grip').forEach((g, i) => {
    const r = headOf(GRIPS[i][2]).getBoundingClientRect();
    g.hidden = !r.width || !headOf(GRIPS[i][1]).offsetWidth;
    g.style.left = `${r[GRIPS[i][3]] - x0 - 5}px`;
  });
}
function makeGrip([a, b]) {
  const grip = el('div', { class: 'grip', title: TEXT.resize, ondblclick: () => { localStorage.removeItem('widths'); setWidths(null); } });
  grip.onpointerdown = e => {
    const from = e.clientX, w = Object.fromEntries(WIDE.map(c => [c, headOf(c).offsetWidth])), now = { ...w };
    let moved = false;
    grip.setPointerCapture(e.pointerId);
    grip.classList.add('on');
    grip.onpointermove = m => {
      const by = Math.max(120 - w[a], Math.min(w[b] - 120, m.clientX - from));
      moved ||= Math.abs(m.clientX - from) > 2;
      if (!moved) return;
      now[a] = w[a] + by; now[b] = w[b] - by;
      setWidths(now);
    };
    grip.onpointerup = grip.onpointercancel = () => {
      grip.onpointermove = grip.onpointerup = grip.onpointercancel = null;
      grip.classList.remove('on');
      if (moved) localStorage.widths = JSON.stringify(now);
    };
  };
  return grip;
}
function drawHeads() {
  $('heads').replaceChildren(...COLS.map(([name, by, num]) => el('button', {
    class: `c-${name}${num ? ' num' : ''}`, 'aria-sort': S.sort.by === by && (S.sort.up ? 'ascending' : 'descending'),
    onclick: () => {
      S.sort = S.sort.by === by ? { by, up: !S.sort.up } : { by, up: !['energy', 'added', 'drops', 'lufs'].includes(by) };
      localStorage.sort = JSON.stringify(S.sort);
      drawHeads();
      refresh({ top: true });
    },
  }, TEXT.cols[name])), ...GRIPS.map(makeGrip));
  placeGrips();
}

function setMixes(on, track = null) {                                   // track: compare with this one instead of the loaded one
  S.mixes = on;
  S.mixWith = track;
  $('mixes').ariaPressed = String(on);
  refresh({ top: true });
  if (!on) toPicked();
}
function toPicked() {                                                   // back to the selected track, in the middle of the list
  const i = S.list.findIndex(t => t.id === S.picked);
  if (i >= 0) rows.scrollTop = i * ROW - (rows.clientHeight - ROW) / 2;
}
for (const f of filters) $(f).addEventListener('input', idle(() => refresh({ top: true })));
$('mixes').onclick = () => setMixes(!S.mixes);
$('clear').onclick = () => { for (const f of filters) $(f).value = ''; setMixes(false); };

const firstTrack = () => S.byId.has(localStorage.track) ? localStorage.track : (S.list[0] || S.tracks[0]).id;
function setTracks(list) {
  S.byId.clear();
  S.tracks = list.map(remember);
  if (S.current && !S.byId.has(S.current.id)) blank();
  refresh();
}
const loadTracks = guard(async () => {
  setTracks(await api('tracks'));
  if (!S.current && S.tracks.length) await select(firstTrack());
});
$('outdated').onclick = guard(async () => { $('outdated').disabled = true; await api('jobs', { kind: 'analyze', outdated: true }); });
function drawOutdated() {
  const n = S.tracks.filter(t => t.old).length, b = $('outdated');
  if (!n) b.disabled = false;
  b.hidden = !n;
  b.textContent = TEXT.update(n);
  b.title = TEXT.update_hint;
}
let refreshDue;
function putTrack(t) {                                                  // one track was analyzed: no need to load the whole library again
  const old = S.byId.get(t.id);
  remember(t);
  if (old) S.tracks[S.tracks.indexOf(old)] = t; else S.tracks.push(t);
  refreshDue ??= setTimeout(() => { refreshDue = null; refresh(); }, 400);
  if (t.id === S.current?.id) select(t.id, { reload: true });
  else if (!S.current) select(t.id);
}

// ---- right click ---------------------------------------------------------
const showOnly = text => { $('clear').click(); $('filter').value = `"${text.replaceAll('"', ' ')}"`; refresh({ top: true }); };
function openMenu(t, x, y, field = 'title') {                           // field: the column that was clicked
  const M = TEXT.menu, all = chosen(t), n = all.length, job = body => guard(() => api('jobs', { tracks: all.map(a => a.id), ...body }));
  const genre = field === 'genres' && t.genres[0];
  const change = [
    [M.edit(n), () => openEdit(all, field), 'F2'],
    null,
    [TEXT.d.quality, job({ kind: 'check' })],
    [TEXT.d.redo, job({ kind: 'analyze', force: true })],
    [TEXT.d.cover, job({ kind: 'cover' })],
    [TEXT.d.restore, job({ kind: 'restore' })],
    null,
    [M.remove(n), () => removeSongs(all), 'Del'],
    [M.delete(n), () => askDelete(all), 'Shift+Del'],
  ];
  const items = n > 1 ? change : [
    [M.play, () => select(t.id, { autoplay: true })],
    [M.mixes, () => setMixes(true, t)],
    t.artist && [M.artist(t.artist), () => showOnly(t.artist)],
    genre && [M.genre(genre), () => showOnly(genre)],
    null,
    [M.copy, guard(async () => { await navigator.clipboard.writeText([t.artist, t.title].filter(Boolean).join(' - ')); toast(M.copied); })],
    [TEXT.d.explorer, guard(() => api(`track/${t.id}/reveal`, {}))],
    [TEXT.details, () => openDetails(t.id)],
    null,
    ...change,
  ];
  const menu = $('menu');
  menu.replaceChildren(...items.filter(i => i === null || i).map(i => i
    ? el('button', { role: 'menuitem', tabindex: '-1', onclick: () => { closeMenu(); i[1](); } }, i[0], i[2] && el('kbd', {}, i[2])) : el('hr')));
  menu.hidden = false;
  menu.style.left = `${Math.max(0, Math.min(x, innerWidth - menu.offsetWidth - 4))}px`;
  menu.style.top = `${Math.max(0, Math.min(y, innerHeight - menu.offsetHeight - 4))}px`;
  menu.focus({ focusVisible: false });
}
function closeMenu() {
  if ($('menu').hidden) return;
  $('menu').hidden = true;
  rows.focus({ focusVisible: false });
}
// Changes to songs go straight to the files, also while a long analysis runs. Many at once go in parts, so the count moves.
async function changeSongs(action, songs, body = {}, part = 20) {
  let done = 0;
  for (let i = 0; i < songs.length; i += part) {
    if (songs.length > part) toast(TEXT.file_of(i, songs.length));
    done += (await api(`tracks/${action}`, { tracks: songs.slice(i, i + part).map(t => t.id), ...body })).done;
  }
  return done;
}
const removeSongs = guard(async songs => {
  const n = await changeSongs('remove', songs, {}, 200);
  toast(TEXT.menu.removed(n), [TEXT.menu.undo, guard(async () => { await changeSongs('undo', songs, {}, 200); })]);
});
function askDelete(songs) {
  const M = TEXT.menu, n = songs.length;
  openSheet('delete', M.delete_title(n), [
    group([M.delete_line(n), M.delete_sub], el('ul', { class: 'names-list' }, ...songs.slice(0, 12).map(t => el('li', {}, [t.artist, t.title].filter(Boolean).join(' - '))),
      n > 12 && el('li', {}, M.more(n - 12)))),
  ], [
    el('button', { class: 'btn danger', onclick: guard(async e => {
      e.target.disabled = true;
      if (songs.some(t => t.id === S.current?.id)) { blank(); audio.load(); }      // lets go of the file
      try { toast(M.deleted(await changeSongs('delete', songs, {}, 40))); } finally { closeSheet(); if (!S.current && S.tracks.length) select(firstTrack()); }
    }) }, M.delete_yes),
    el('button', { class: 'btn', onclick: closeSheet }, M.cancel),
  ]);
}
function removed(ids) {
  const gone = new Set(ids), at = S.list.findIndex(t => gone.has(t.id)), lost = S.current && gone.has(S.current.id);
  S.tracks = S.tracks.filter(t => !gone.has(t.id));
  for (const id of ids) { S.byId.delete(id); S.marks.delete(id); }
  if (lost) blank();
  refresh();
  if (!gone.has(S.picked) && !lost) return;
  const next = S.list[Math.min(Math.max(at, 0), S.list.length - 1)];
  S.picked = next?.id ?? null;
  if (lost && next && S.sheet !== 'delete') select(next.id); else drawRows();
}
const openEdit = guard(async (songs, focus = 'title') => {
  const E = TEXT.edit, n = songs.length, one = n === 1 && (S.current?.id === songs[0].id ? S.current : await api(`track/${songs[0].id}`)), was = {}, inputs = {};
  const names = Object.keys(E.fields).filter(f => one || f !== 'title');
  const value = { ...(one ? one.meta : {}), title: one.title, artist: one.artist, genres: one && one.genres.join(', ') };
  const save = guard(async () => {
    const values = Object.fromEntries(names.filter(f => inputs[f].value.trim() !== was[f]).map(f => [f, inputs[f].value]));
    if (!Object.keys(values).length) return closeSheet();
    button.disabled = true;
    try { const done = await changeSongs('edit', songs, { values }); closeSheet(); toast(E.saved(done)); } finally { button.disabled = false; }
  });
  const button = el('button', { class: 'btn primary', onclick: save }, E.save);
  openSheet('edit', E.title(n), [group([one ? one.title : E.many(n), one ? '' : E.many_sub], ...names.map(f => {
    was[f] = String(value[f] ?? '');
    inputs[f] = el('input', { id: `edit-${f}`, spellcheck: 'false', autocomplete: 'off', maxlength: 500, placeholder: one ? '' : E.keep,
      onkeydown: e => { if (e.key === 'Enter') { e.preventDefault(); save(); } } });
    inputs[f].value = was[f];
    return el('div', { class: 'field' }, el('label', { for: `edit-${f}` }, E.fields[f], f === 'genres' && el('small', {}, E.genres_sub)), inputs[f]);
  }))], [button, el('button', { class: 'btn', onclick: closeSheet }, TEXT.menu.cancel)]);
  const first = inputs[focus] || inputs[names[0]];
  first.focus();
  first.select();
});
const FIELD_OF = { 'c-artist': 'artist', 'c-genre': 'genres' };
addEventListener('contextmenu', e => {
  if (e.target.matches('input:not([type=range])')) return;              // text fields keep the normal menu with Paste
  e.preventDefault();
  if (S.sheet || $('menu').contains(e.target)) return;
  closeMenu();
  let t, field = e.target.id === 'byline' ? 'artist' : 'title', { clientX: x, clientY: y } = e;
  if (e.target.closest('#deck')) t = S.current;
  else if (rows.contains(e.target)) {
    t = e.target.closest('.row')?.track;
    field = FIELD_OF[e.target.closest('.row > *')?.classList[0]] || 'title';
    if (!t && e.button !== 2 && (t = S.byId.get(S.picked))) {           // the menu key on the keyboard
      const i = S.list.indexOf(t), box = rows.getBoundingClientRect();
      if (i < 0) return;
      reveal(i);
      x = box.left + 40;
      y = box.top + (i + 1) * ROW - rows.scrollTop;
    }
    if (t) { clearTimeout(pickTimer); if (!S.marks.has(t.id)) unmark(); S.picked = t.id; drawRows(); }    // marks it without stopping what's playing
  }
  if (t) openMenu(t, x, y, field);
});
addEventListener('pointerdown', e => { if (!$('menu').contains(e.target)) closeMenu(); }, true);
for (const type of ['blur', 'resize']) addEventListener(type, closeMenu);
rows.addEventListener('scroll', () => { $('menu').hidden = true; }, { passive: true });
function menuKey(e) {
  const list = [...$('menu').querySelectorAll('button')], i = list.indexOf(document.activeElement), n = list.length;
  const to = { ArrowDown: (i + 1) % n, ArrowUp: i < 0 ? n - 1 : (i - 1 + n) % n, Home: 0, End: n - 1 }[e.key];
  if (to !== undefined) list[to].focus();
  else if (e.key === 'Escape' || e.key === 'Tab') closeMenu();
  else if (e.key === 'Enter' || e.key === ' ') return;                  // presses the focused item
  e.preventDefault();
}

// ---- keyboard ------------------------------------------------------------
addEventListener('keydown', e => {
  if (!$('menu').hidden) return menuKey(e);
  const field = e.target.matches('input:not([type=range]), select');
  if (e.key === 'Escape') {
    if (S.sheet) return closeSheet();
    if (e.target.id === 'filter' && e.target.value) { e.target.value = ''; refresh(); return toPicked(); }
    unmark();
    return rows.focus();
  }
  if (S.sheet) return;
  if ((e.ctrlKey && e.key === 'f') || (e.key === '/' && !field)) { e.preventDefault(); $('filter').focus(); $('filter').select(); return; }
  if (e.target.id === 'filter' && ['ArrowDown', 'Enter'].includes(e.key)) { e.preventDefault(); rows.focus(); S.picked = null; return step(0); }
  if (field) return;
  if (e.ctrlKey && e.key === 'a') { e.preventDefault(); S.marks = new Set(S.list.map(t => t.id)); return drawMarked(); }
  const on = S.byId.get(S.picked);
  if (on && ['F2', 'Delete'].includes(e.key) && !e.repeat) {
    e.preventDefault();
    return e.key === 'F2' ? openEdit(chosen(on)) : e.shiftKey ? askDelete(chosen(on)) : removeSongs(chosen(on));
  }
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const page = Math.max(1, Math.floor(rows.clientHeight / ROW) - 1);
  const action = {
    ' ': toggle, ArrowLeft: () => jump(-1), ArrowRight: () => jump(1), d: nextDrop, m: () => setMixes(!S.mixes),
    ArrowDown: () => step(1), ArrowUp: () => step(-1), PageDown: () => step(page), PageUp: () => step(-page), Home: () => step(-1e9), End: () => step(1e9),
    ',': () => seek(audio.currentTime - 5), '.': () => seek(audio.currentTime + 5),
    Enter: () => S.picked && select(S.picked, { autoplay: true }),
  }[e.key.length === 1 ? e.key.toLowerCase() : e.key];
  if (!action || (e.target.closest('button') && [' ', 'Enter'].includes(e.key))) return;
  e.preventDefault();
  action();
});
// after clicking a button, the space bar should play again instead of pressing that button
$('app').addEventListener('click', e => { if (e.detail) e.target.closest('button')?.blur(); });

// ---- adding music --------------------------------------------------------
const query = $('query');
const find = guard(async text => {
  if (!text.trim()) return query.focus();
  if (!S.canGet) { await openSettings(); return toast(TEXT.need_login); }
  const { jobs } = await api('jobs', { kind: 'get', query: text });
  query.value = '';
  toast(TEXT.queued(jobs.length));
});
$('find').onsubmit = e => { e.preventDefault(); find(query.value); };
query.addEventListener('paste', e => {                                  // several links at once, one per line
  const text = e.clipboardData.getData('text');
  if (!text.trim().includes('\n')) return;
  e.preventDefault();
  find(text);
});
const add = kind => guard(async () => {
  const { paths } = await api('pick', { kind });
  if (paths.length) await api('jobs', { kind: 'analyze', paths });
});
$('add-files').onclick = add('files');
$('add-folder').onclick = add('folder');
addEventListener('dragover', e => e.preventDefault());
addEventListener('drop', e => {                                         // links dragged from a browser
  e.preventDefault();
  const link = e.dataTransfer.getData('text/uri-list') || e.dataTransfer.getData('text/plain');
  if (link) { query.value = link.trim(); query.focus(); }
});

// ---- activity ------------------------------------------------------------
function jobLine(j) {
  if (j.state !== 'running') return j.error || j.note || TEXT.states[j.state];
  const part = j.total > 1 ? `${TEXT.file_of(j.index, j.total)}${j.eta ? `, ${TEXT.left(j.eta)}` : ''}: ` : '';
  return `${part}${TEXT.stages[j.stage] || TEXT.preparing}${j.file ? `, ${j.file}` : ''}`;
}
const stopJob = id => guard(() => api(`jobs/${id}/cancel`, {}));
const drawJobs = idle(() => {
  const order = { running: 0, queued: 1 }, all = [...S.jobs.values()];
  const now = all.find(j => j.state === 'running'), waiting = all.filter(j => j.state === 'queued').length;
  $('job-text').textContent = now ? `${now.title}: ${jobLine(now)}${waiting ? ` (${TEXT.waiting(waiting)})` : ''}` : TEXT.idle;
  $('meter').hidden = !(now?.total > 1);
  if (now?.total > 1) $('meter').firstElementChild.style.width = `${(now.index - 1) / now.total * 100}%`;
  $('job-stop').hidden = !now;
  $('job-stop').onclick = now ? stopJob(now.id) : null;
  if ($('jobs').hidden) return;
  const list = all.sort((a, b) => (order[a.state] ?? 2) - (order[b.state] ?? 2) || (a.state === 'queued' ? a.id - b.id : b.id - a.id)).slice(0, 60);
  $('jobs').replaceChildren(...list.map(j => el('div', { class: `job ${j.state}` },
    el('div', { class: 'line' }, el('b', { title: j.title }, j.title), el('span', {}, jobLine(j)),
      !j.finished && el('button', { class: 'btn small', onclick: stopJob(j.id) }, TEXT.stop),
      j.finished > 0 && j.tracks.length === 1 && el('button', { class: 'btn small', onclick: () => select(j.tracks[0]) }, TEXT.open),
      j.started > 0 && el('button', { class: 'btn small', onclick: guard(() => toggleLog(j.id)) }, S.openLogs.has(j.id) ? TEXT.hide_log : TEXT.show_log)),
    ...j.checks.map(c => el('p', {}, `${TEXT.d.check[c.name] || c.name}: ${c.detail}`)),
    S.openLogs.has(j.id) && el('pre', { class: 'log', 'data-log': j.id }, S.logs.get(j.id).join('\n')))));
  if (!list.length) $('jobs').append(el('div', { class: 'job' }, TEXT.empty_jobs));
  for (const pre of $('jobs').querySelectorAll('.log')) pre.scrollTop = pre.scrollHeight;
});
const showJobs = on => { $('jobs').hidden = !on; $('open-jobs').ariaExpanded = String(on); drawJobs(); };
$('open-jobs').onclick = () => showJobs($('jobs').hidden);
async function toggleLog(id) {
  if (!S.openLogs.delete(id)) { S.logs.set(id, (await api(`jobs/${id}/log`)).lines); S.openLogs.add(id); }
  drawJobs();
}
function finished(j) {
  if (j.error || j.note) toast(j.error || j.note);
  $('outdated').disabled = false;
  if (j.kind === 'check') showJobs(true);
  if (j.kind === 'get' && j.tracks.length && audio.paused) select(j.tracks[0]);        // never interrupt what's playing
}
function listen() {
  const events = new EventSource(`/api/events?t=${encodeURIComponent(token)}`);
  let down = false;
  events.onopen = () => { if (down) guard(start)(); down = false; };      // catch up after a break
  events.onerror = () => {
    if (events.readyState === EventSource.CLOSED) return setTimeout(() => location.reload(), 800);   // the app was restarted
    if (!down) setTimeout(() => { if (down) toast(TEXT.lost); }, 4000);
    down = true;
  };
  events.onmessage = e => {
    const m = JSON.parse(e.data);
    if (m.type === 'track') putTrack(m.track);
    if (m.type === 'library') loadTracks();
    if (m.type === 'removed') removed(m.ids);
    if (m.type === 'cover') coverChanged(m.id);
    if (m.type === 'log' && S.openLogs.has(m.id)) {
      S.logs.get(m.id).push(m.line);
      const pre = $('jobs').querySelector(`[data-log="${m.id}"]`);
      if (pre) { pre.append(`\n${m.line}`); pre.scrollTop = pre.scrollHeight; }
    }
    if (m.type === 'job') {
      const before = S.jobs.get(m.job.id);
      S.jobs.set(m.job.id, m.job);
      drawJobs();
      if (m.job.finished && !before?.finished) finished(m.job);
    }
  };
}

// ---- sheets --------------------------------------------------------------
let opener;
function openSheet(name, title, body, foot) {
  if (!S.sheet) opener = document.activeElement;
  S.sheet = name;
  $('sheet-title').textContent = title;
  $('sheet-body').replaceChildren(...body.filter(Boolean));
  $('sheet-foot').replaceChildren(...foot);
  $('sheet-wrap').hidden = false;
  $('app').inert = true;
  $('sheet-body').scrollTop = 0;
  $('sheet-close').focus({ focusVisible: false });
}
function closeSheet() {
  if (!S.sheet) return;
  S.sheet = null;
  $('app').inert = false;
  $('sheet-wrap').hidden = true;
  opener?.focus({ focusVisible: false });
}
$('scrim').onclick = $('sheet-close').onclick = closeSheet;

const group = ([title, line], ...kids) => el('section', { class: 'group' }, el('h3', {}, title), line && el('p', {}, line), ...kids);
const facts = pairs => el('dl', { class: 'list' }, ...pairs.filter(p => p[1]).map(([k, v]) => el('div', {}, el('dt', {}, k), el('dd', {}, v))));
const status = (name, kind, line, wide) => el('div', { class: `status ${kind}${wide ? ' wide' : ''}` }, el('span', {}, name), el('small', {}, line));

$('open-details').onclick = () => openDetails(S.current.id);
const openDetails = guard(async id => {
  const t = S.current?.id === id ? S.current : await api(`track/${id}`), D = TEXT.d;
  const act = body => guard(async () => { await api('jobs', { tracks: [t.id], ...body }); closeSheet(); });
  openSheet('details', D.title, [
    el('img', { class: 'big-cover', alt: '', src: media(id, 'art'), onerror: e => e.target.remove() }),
    group([t.title, t.artist], facts([
      [D.tempo, t.variable ? `${t.bpm_min.toFixed(1)} to ${t.bpm_max.toFixed(1)} BPM` : `${t.bpm.toFixed(2)} BPM`],
      [D.tempo_fit, t.tempo?.chosen && (t.grid.length > 1 ? D.more_tempos(Math.round(t.tempo.one * 100), Math.round(t.tempo.chosen * 100), t.tempo.sure) : D.one_tempo(Math.round(t.tempo.chosen * 100), t.tempo.sure))],
      [D.key, t.key_regions.length > 1 ? t.key_regions.map(r => `${keyText(r.key)} from ${mmss(r.start)}`).join(', ') : keyText(t.key)],
      [D.genres, t.genres.join(', ')], [D.moods, t.moods.join(', ')],
      [D.loudness, t.lufs != null && `${t.lufs.toFixed(1)} LUFS`],
      [D.peak, t.loudness.true_peak_db != null && `${t.loudness.true_peak_db.toFixed(1)} dB`],
      ...Object.entries(D.meta).map(([k, name]) => [name, t.meta[k] && String(t.meta[k])])])),
    t.sections.length > 0 && group([D.sections, ''], facts(t.sections.map(s => [`${mmss(s.start)}  ${s.label}`, `${TEXT.bpm_of(sectionBpm(s))}, ${keyText(s.key)}`]))),
    t.checks.length > 0 && group([D.checks, ''],
      ...t.checks.map(c => status(D.check[c.name] || c.name, { pass: 'ok', fail: 'bad', warn: 'warn' }[c.status] || '', c.detail, true))),
    group([D.file, ''], facts([[D.format, qualityText(t)], [D.real, t.lossless && (t.fake == null ? D.real_unknown : t.fake ? D.real_fake : D.real_ok)], [D.path, t.path], [D.source, t.source]])),
  ], [
    el('button', { class: 'btn', onclick: () => openEdit([t]) }, TEXT.menu.edit(1)),
    el('button', { class: 'btn', onclick: guard(() => api(`track/${t.id}/reveal`, {})) }, D.explorer),
    el('button', { class: 'btn', onclick: act({ kind: 'check' }) }, D.quality),
    el('button', { class: 'btn', onclick: act({ kind: 'analyze', force: true }) }, D.redo),
  ]);
});

const openSettings = guard(async () => {
  const [conf, doctor] = await Promise.all([api('settings'), api('doctor')]);
  const T = TEXT.s, v = conf.values, changed = {};
  const set = (key, val) => { changed[key] = val; save.disabled = false; };
  const job = body => guard(async () => { await api('jobs', body); closeSheet(); });
  let serial = 0;

  const text = (key, label, pickKind) => {
    const id = `s${++serial}`;
    const input = el('input', { id, type: key === 'soulseek.password' ? 'password' : 'text', autocomplete: 'off', spellcheck: 'false',
      placeholder: conf.filled[key] ? T.filled : '', oninput: e => set(key, e.target.value) });
    input.value = v[key] ?? '';
    const pick = pickKind && el('button', { class: 'btn', onclick: guard(async () => {
      const { paths } = await api('pick', { kind: pickKind });
      if (paths[0]) { input.value = paths[0]; set(key, paths[0]); }
    }) }, T.choose);
    return el('div', { class: 'field' }, el('label', { for: id }, label), pick ? el('div', { class: 'with-btn' }, input, pick) : input);
  };
  const toggleRow = (label, sub, on, change) => {
    const id = `s${++serial}`;
    return el('div', { class: 'field' }, el('label', { for: id }, label, sub && el('small', {}, sub)),
      el('input', { id, type: 'checkbox', checked: !!on, onchange: e => change(e.target.checked) }));
  };
  const flag = (key, label, sub) => toggleRow(label, sub, v[key], on => set(key, on));
  const choice = (key, label, names) => {
    const id = `s${++serial}`;
    return el('div', { class: 'field' }, el('label', { for: id }, label), el('select', { id, onchange: e => set(key, e.target.value) },
      ...Object.entries(names).map(([o, name]) => el('option', { value: o, selected: v[key] === o }, name))));
  };
  const button = (label, onclick, disabled = false) => el('div', { class: 'field' }, el('button', { class: 'btn', disabled, onclick }, label));

  let targets = v['export.targets'];
  const save = el('button', { class: 'btn primary', disabled: true, onclick: guard(async () => {
    const before = S.notation;
    await api('settings', changed);
    await start();
    if (before !== S.notation && S.current) await select(S.current.id, { reload: true });
    closeSheet();
    toast(TEXT.saved);
  }) }, TEXT.save);

  const tools = doctor.filter(g => g.title !== 'Settings').flatMap(g => g.rows), has = name => tools.find(r => r.name === name)?.ok;
  openSheet('settings', TEXT.settings, [
    group(T.music, text('music_dir', T.music_dir, 'folder')),
    group(T.soulseek, text('soulseek.username', T.username), text('soulseek.password', T.password),
      flag('soulseek.prefer_extended', T.extended, T.extended_sub)),
    group(T.dj, ...conf.targets.map(t => toggleRow(...T.targets[t], targets.includes(t), on => {
      targets = conf.targets.filter(x => x === t ? on : targets.includes(x));
      set('export.targets', targets);
    })), text('export.rekordbox_xml', T.rekordbox_xml), text('export.traktor_nml', T.traktor_nml),
    text('export.engine_library', T.engine_library, 'folder'), button(T.rewrite, job({ kind: 'export' }), !S.tracks.length)),
    group(T.tags, choice('tags.key_notation', T.notation, T.notations), flag('tags.cover_art', T.cover),
      flag('tags.write_replaygain', T.gain, T.gain_sub), flag('metadata.rename_files', T.rename, T.rename_sub)),
    group(T.analysis, choice('analysis.sections', T.sections, T.section_kinds), choice('analysis.device', T.device, T.devices)),
    group(T.keys, text('databases.acoustid_key', T.acoustid), text('databases.lastfm_key', T.lastfm), text('databases.discogs_token', T.discogs), flag('databases.ai_lookup', T.ai, T.ai_sub)),
    group(T.setup, ...tools.map(r => status(T.rows[r.name] || r.name, r.ok ? 'ok' : 'bad', r.ok ? T.ready : T.missing)),
      has('essentia') && !has('genre/mood models') && button(T.get_models, job({ kind: 'models' }))),
  ], [save]);
});
$('open-settings').onclick = openSettings;

// ---- start ---------------------------------------------------------------
async function start() {
  const s = await api('state'), was = $('key').value;
  S.notation = s.notation;
  S.canGet = s.can_get;
  S.rate = s.waveform_rate;
  S.jobs = new Map(s.jobs.map(j => [j.id, j]));
  $('key').replaceChildren(el('option', { value: '' }, TEXT.any), ...s.keys.map(k => el('option', { value: k.camelot }, keyText(k))));
  $('key').value = was;
  drawJobs();
  drawHeads();
  if (!s.tracks.length) blank();
  setTracks(s.tracks);
  if (S.tracks.length && !S.current) await select(firstTrack());
}

for (const n of document.querySelectorAll('[data-t]')) n.textContent = TEXT[n.dataset.t];
$('energy').replaceChildren(el('option', { value: '' }, TEXT.any), ...['Low', 'Medium', 'High'].map(x => el('option', { value: x }, x)));
query.placeholder = query.ariaLabel = TEXT.find_placeholder;
$('filter').placeholder = $('filter').ariaLabel = TEXT.filter;
for (const [id, t] of [['mixes', TEXT.mixes_hint], ['prev', TEXT.prev], ['next', TEXT.next], ['volume', TEXT.volume], ['zoom', TEXT.zoom],
  ['bpm-from', TEXT.bpm_from], ['bpm-to', TEXT.bpm_to]]) $(id).title = $(id).ariaLabel = t;
$('overview').ariaLabel = TEXT.seek;
rows.ariaLabel = TEXT.library;
try {
  S.sort = JSON.parse(localStorage.sort);
  if (!COLS.some(c => c[1] === S.sort.by)) throw 0;
} catch { S.sort = { by: 'added', up: false }; }
try { setWidths(JSON.parse(localStorage.widths)); } catch { /* the normal widths */ }
setVolume(Math.min(1, Math.max(0, parseFloat(localStorage.volume ?? 0.8) || 0)));
playIcon();
await guard(start)();
listen();
rows.focus();
