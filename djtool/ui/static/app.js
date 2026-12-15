import { TEXT } from './text.js';
import { glass } from './glass.js';
import { startField } from './field.js';
import { Wave } from './wave.js';

const $ = id => document.getElementById(id);
const token = document.querySelector('meta[name=token]').content;
const audio = $('audio'), stage = $('stage'), lens = $('lens');
const still = matchMedia('(prefers-reduced-motion: reduce)');

const S = {
  tracks: [], jobs: new Map(), current: null, section: undefined, notation: 'camelot', canGet: false, rate: 150,
  sort: { by: 'added', up: false }, filter: '', mixes: false, logs: new Map(), openLogs: new Set(), sheet: null,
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
const media = (id, part) => `/api/track/${id}/${part}?t=${encodeURIComponent(token)}`;
const keyText = k => k?.[S.notation] || '';
const bpmText = t => t.variable && Math.round(t.bpm_min) !== Math.round(t.bpm_max)
  ? `${Math.round(t.bpm_min)}–${Math.round(t.bpm_max)}` : String(Math.round(t.bpm * 10) / 10);
const HUE_NONE = 265;
const hueOf = camelot => camelot ? (parseInt(camelot) * 30 + 25) % 360 : HUE_NONE;     // one step round the wheel = 30 degrees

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
function toast(message) {
  $('toast').textContent = message;
  $('toast').classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $('toast').classList.remove('show'), 2600 + message.length * 45);
}
const guard = fn => async (...a) => { try { return await fn(...a); } catch (e) { toast(e.message); } };

// ---- light, waveform, lens -----------------------------------------------
const wave = new Wave($('wave-dim'), $('wave-lit'), $('lens-view'));
const light = { hue: HUE_NONE, target: HUE_NONE, pulse: 0 };
startField($('field'), () => light);

const pos = { x: 0, v: 0, drag: null, last: 0 };            // the lens is on a spring
const duration = () => S.current?.duration || 0;
const now = () => pos.drag ?? audio.currentTime ?? 0;

function tick(time) {
  requestAnimationFrame(tick);
  const dt = Math.min(0.04, (time - pos.last) / 1000 || 0.016);
  pos.last = time;
  if (light.hue !== light.target) {                          // turn the short way round the colour wheel
    const d = ((light.target - light.hue + 540) % 360) - 180;
    light.hue = Math.abs(d) < 0.4 || still.matches ? light.target : (light.hue + d * Math.min(1, dt * 3.2) + 360) % 360;
    document.documentElement.style.setProperty('--hue', light.hue.toFixed(1));
  }
  const bass = S.current && !audio.paused ? wave.bassAt(audio.currentTime) : 0;
  light.pulse += (bass - light.pulse) * Math.min(1, dt * (bass > light.pulse ? 14 : 3));
  if (!S.current) return;

  const t = now(), width = stage.clientWidth, goal = t / duration() * width;
  if (still.matches) { pos.x = goal; pos.v = 0; } else {
    for (let i = 0; i < 2; i++) { pos.v += ((goal - pos.x) * 210 - pos.v * 25) * dt / 2; pos.x += pos.v * dt / 2; }
  }
  const half = lens.offsetWidth / 2, stretch = Math.min(0.14, Math.abs(pos.v) / 9000);
  const x = Math.min(width - half - 12, Math.max(half + 12, pos.x));
  lens.style.transform = `translateX(${x.toFixed(2)}px) scale(${(1 + stretch).toFixed(4)},${(1 - stretch * 0.55).toFixed(4)})`;
  stage.style.setProperty('--at', (Math.min(1, Math.max(0, pos.x / width)) * 100).toFixed(3));
  wave.drawLens(t);
  showTime(t);
}

let shown = '';
function showTime(t) {
  const text = mmss(t);
  if (text !== shown) {
    shown = text;
    $('clock').replaceChildren(text, el('i', {}, ` / ${mmss(duration())}`));
    stage.setAttribute('aria-valuenow', Math.round(t));
    stage.setAttribute('aria-valuetext', text);
  }
  const i = S.current.sections.findIndex(s => t >= s.start - 0.02 && t < s.end - 0.02);
  if (i !== S.section) {
    S.section = i;
    [...$('sections').children].forEach((b, k) => b.classList.toggle('on', k === i));
  }
}

// ---- player --------------------------------------------------------------
const play = () => audio.play().catch(e => { if (e.name !== 'AbortError') toast(TEXT.playback_failed); });
const seek = t => { if (S.current) audio.currentTime = Math.min(duration() - 0.05, Math.max(0, t)); };
const toggle = () => { if (S.current) audio.paused ? play() : audio.pause(); };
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
}
audio.addEventListener('play', playIcon);
audio.addEventListener('pause', playIcon);
$('play').onclick = toggle;
$('prev').onclick = () => jump(-1);
$('next').onclick = () => jump(1);
$('drop').onclick = nextDrop;

function setVolume(v) {
  audio.volume = v ** 2;                                                // feels even to the ear
  $('volume').value = v;
  $('volume').style.setProperty('--v', `${v * 100}%`);
  localStorage.volume = v;
}
$('volume').oninput = e => setVolume(+e.target.value);

// drag anywhere on the waveform; on the lens itself the grip point stays under the pointer
stage.addEventListener('pointerdown', e => {
  if (!S.current || e.button || e.target.closest('.sections')) return;
  stage.setPointerCapture(e.pointerId);
  const box = stage.getBoundingClientRect(), onLens = e.target.closest('.lens');
  const grip = onLens ? e.clientX - box.left - now() / duration() * box.width : 0;
  const move = ev => { pos.drag = Math.min(duration() - 0.05, Math.max(0, (ev.clientX - box.left - grip) / box.width * duration())); };
  const up = () => {
    stage.removeEventListener('pointermove', move);
    stage.removeEventListener('pointerup', up);
    stage.removeEventListener('pointercancel', up);
    if (pos.drag != null) seek(pos.drag);
    pos.drag = null;
  };
  if (!onLens) move(e);
  stage.addEventListener('pointermove', move);
  stage.addEventListener('pointerup', up);
  stage.addEventListener('pointercancel', up);
});

addEventListener('keydown', e => {
  if (e.key === 'Escape' && S.sheet) return closeSheet();
  if (e.target.closest('input, textarea') || S.sheet || e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.key === ' ' && !e.target.closest('button')) { e.preventDefault(); toggle(); }
  else if (e.key === 'ArrowLeft') jump(-1);
  else if (e.key === 'ArrowRight') jump(1);
  else if (e.key === 'd') nextDrop();
  else if (e.key === '/') { e.preventDefault(); $('filter').focus(); }
  else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    const list = visible(), i = list.findIndex(t => t.id === S.current?.id);
    const t = list[Math.min(list.length - 1, Math.max(0, i + (e.key === 'ArrowDown' ? 1 : -1)))];
    if (!t) return;
    e.preventDefault();
    select(t.id).then(() => $('rows').querySelector('[aria-selected=true]')?.scrollIntoView({ block: 'nearest' }));
  }
});

// ---- deck ----------------------------------------------------------------
function cover(node, id) {
  const img = new Image();
  node.dataset.id = id;
  node.style.backgroundImage = '';
  node.classList.add('none');
  img.onload = () => {
    if (node.dataset.id !== id) return;
    node.style.backgroundImage = `url("${img.src}")`;
    node.classList.remove('none');
  };
  img.src = media(id, 'art');
}

let wanted = 0;
const select = guard(async (id, { reload = false } = {}) => {
  if (S.current?.id === id && !reload) return;
  const mine = ++wanted;
  const [track, bytes] = await Promise.all([api(`track/${id}`),
    fetch(media(id, 'waveform')).then(async r => r.ok ? new Uint8Array(await r.arrayBuffer()) : null)]);
  if (mine !== wanted) return;                                          // another track was picked meanwhile
  const keep = reload ? audio.currentTime : 0, wasPlaying = reload && !audio.paused;
  audio.pause();
  S.current = track;
  shown = '';
  localStorage.track = id;
  $('deck').classList.remove('blank');
  document.title = `${track.artist ? `${track.artist} - ` : ''}${track.title}`;
  $('title').textContent = track.title;
  $('byline').textContent = track.artist || TEXT.unknown_artist;
  cover($('cover'), id);
  const keys = track.key_regions.map(r => keyText(r.key)).filter((k, i, a) => k && k !== a[i - 1]);
  const facts = {
    bpm: bpmText(track), key: keys.length > 2 ? `${keys[0]} +${keys.length - 1}` : keys.join(TEXT.key_change) || keyText(track.key),
    energy: track.energy, lufs: track.lufs?.toFixed(1),
  };
  $('facts').replaceChildren(...Object.entries(facts).filter(f => f[1])
    .map(([k, v]) => el('div', { class: k }, el('dt', {}, TEXT.facts[k]), el('dd', {}, v))));
  light.target = hueOf(track.key.camelot);
  if (bytes) wave.load(bytes, S.rate, track, hueOf); else wave.clear();
  drawSections();
  const drops = track.sections.some(s => s.drop);
  $('drop').textContent = drops ? TEXT.next_drop : TEXT.no_drops;
  $('drop').disabled = !drops;
  stage.setAttribute('aria-valuemax', Math.round(track.duration));
  stage.classList.remove('enter');
  void stage.offsetWidth;                                               // restart the entrance
  stage.classList.add('enter');
  audio.src = media(id, 'audio');
  if (keep) audio.currentTime = keep;
  if (wasPlaying) play();
  drawRows();
});

function drawSections() {
  const t = S.current, w = stage.clientWidth, changes = t.key_regions.length > 1;
  $('sections').replaceChildren(...t.sections.map(s => {
    const px = (s.end - s.start) / t.duration * w, key = keyText(s.key);
    return el('button', {
      class: `${s.drop ? 'drop' : ''} ${px < 44 ? 'tiny' : px < 104 ? 'small' : ''}`,
      title: `${s.label}, ${mmss(s.start)}${key ? `, ${key}` : ''}`, onclick: () => seek(s.start),
      style: { left: `${s.start / t.duration * 100}%`, width: `${(s.end - s.start) / t.duration * 100}%` },
    }, el('span', {}, el('b', {}, s.label), changes && el('em', {}, key)));
  }));
  S.section = undefined;
}

function blank() {
  S.current = null;
  wanted++;
  audio.pause();
  audio.removeAttribute('src');
  $('deck').classList.add('blank');
  $('title').textContent = TEXT.blank_title;
  $('byline').textContent = TEXT.blank_line;
  $('sections').replaceChildren();
  light.target = HUE_NONE;
  wave.clear();
}
new ResizeObserver(() => { wave.draw(); if (S.current) drawSections(); }).observe(stage);

// ---- library -------------------------------------------------------------
const COLS = [['art', ''], ['track', 'title'], ['shape', ''], ['bpm', 'bpm'], ['key', 'key'], ['energy', 'energy_score'], ['genre', 'genre'], ['length', 'duration']];
const value = {
  key: t => t.key.camelot ? parseInt(t.key.camelot) * 2 + (t.key.camelot.endsWith('B') ? 1 : 0) : 99,
  genre: t => (t.genres[0] || '~').toLowerCase(), title: t => t.title.toLowerCase(), added: t => t.added,
  bpm: t => t.bpm, energy_score: t => t.energy_score, duration: t => t.duration,
};

function mixesWith(a, b) {                                              // same key, one step round the wheel, or relative major/minor
  const ka = a.key.camelot, kb = b.key.camelot;
  if (!ka || !kb || a.id === b.id) return false;
  const d = Math.abs(parseInt(ka) - parseInt(kb)), step = Math.min(d, 12 - d);
  const tempo = [0.5, 1, 2].some(k => Math.abs(b.bpm * k / a.bpm - 1) <= 0.06);
  return tempo && (ka.at(-1) === kb.at(-1) ? step <= 1 : step === 0);
}

function visible() {
  const words = S.filter.toLowerCase().split(/\s+/).filter(Boolean);
  const { by, up } = S.sort, get = value[by];
  return S.tracks.filter(t => {
    const text = `${t.artist} ${t.title} ${t.genres.join(' ')} ${t.moods.join(' ')} ${keyText(t.key)} ${Math.round(t.bpm)} ${t.energy}`.toLowerCase();
    return words.every(w => text.includes(w)) && (!S.mixes || !S.current || t.id === S.current.id || mixesWith(S.current, t));
  }).sort((a, b) => {
    const x = get(a), y = get(b);
    return (x < y ? -1 : x > y ? 1 : 0) * (up ? 1 : -1);
  });
}
const note = ([title, line]) => el('div', { class: 'empty' }, el('b', {}, title), line);

function drawHeads() {
  $('heads').replaceChildren(...COLS.map(([name, by]) => {
    const cls = `c-${name}${name === 'bpm' || name === 'length' ? ' num' : ''}`;
    if (!by) return el('span', { class: cls }, TEXT.cols[name] || '');
    const sorted = S.sort.by === by && (S.sort.up ? 'ascending' : 'descending');
    return el('button', { class: cls, 'aria-sort': sorted, onclick: () => {
      S.sort = S.sort.by === by ? { by, up: !S.sort.up } : { by, up: by !== 'energy_score' };
      localStorage.sort = JSON.stringify(S.sort);
      drawHeads();
      drawRows();
    } }, TEXT.cols[name]);
  }));
}

const inView = new IntersectionObserver(hits => {                       // artwork loads when a row comes into view
  for (const h of hits) if (h.isIntersecting) { inView.unobserve(h.target); cover(h.target, h.target.dataset.want); }
}, { root: $('rows'), rootMargin: '200px' });

function rowOf(t) {
  const thumb = el('div', { class: 'thumb none', 'data-want': t.id });
  inView.observe(thumb);
  return el('div', {
    class: 'row', role: 'option', tabindex: 0, 'data-id': t.id,
    onclick: () => select(t.id), ondblclick: play,
    onkeydown: e => { if (e.key === 'Enter') select(t.id); },
  },
  thumb,
  el('div', { class: 'who' }, el('b', {}, t.title), el('span', {}, t.artist || TEXT.unknown_artist)),
  el('div', { class: 'shape c-shape' }, ...t.sections.map(s => el('i', { class: s.drop ? 'drop' : '',
    style: { 'flex-grow': (s.end - s.start).toFixed(1), height: `${Math.round(14 + s.energy * 86)}%` } }))),
  el('div', { class: 'num' }, bpmText(t)),
  el('div', {}, el('span', { class: `keyed${t.key.camelot ? '' : ' none'}`, style: { '--k': hueOf(t.key.camelot) } }, keyText(t.key))),
  el('div', { class: 'c-energy' }, t.energy),
  el('div', { class: 'genre c-genre' }, t.genres[0] || ''),
  el('div', { class: 'num c-length' }, mmss(t.duration)));
}

const rowCache = new Map();                                             // id -> {added, notation, node}: artwork doesn't flicker on redraw
function drawRows() {
  const list = visible(), rows = $('rows'), top = rows.scrollTop;
  $('count').textContent = !S.tracks.length ? '' : S.filter || S.mixes ? TEXT.some_tracks(list.length, S.tracks.length) : TEXT.tracks(S.tracks.length);
  const nothing = !S.tracks.length ? TEXT.empty_library
    : S.mixes && S.current && !S.filter && list.length <= 1 ? (S.current.key.camelot ? TEXT.empty_mixes : TEXT.empty_mixes_key)
      : !list.length ? TEXT.empty_filter : null;
  const nodes = list.map(t => {
    let c = rowCache.get(t.id);
    if (!c || c.added !== t.added || c.notation !== S.notation) rowCache.set(t.id, c = { added: t.added, notation: S.notation, node: rowOf(t) });
    c.node.ariaSelected = String(t.id === S.current?.id);
    return c.node;
  });
  const same = !nothing && rows.children.length === nodes.length && nodes.every((n, i) => rows.children[i] === n);
  if (!same) { rows.replaceChildren(...nodes, ...(nothing ? [note(nothing)] : [])); rows.scrollTop = top; }
}

$('filter').oninput = e => { S.filter = e.target.value.trim(); drawRows(); };
$('mixes').onclick = () => { S.mixes = !S.mixes; $('mixes').ariaChecked = String(S.mixes); drawRows(); };

const firstTrack = () => S.tracks.some(t => t.id === localStorage.track) ? localStorage.track : S.tracks[0].id;
const loadTracks = guard(async () => {
  S.tracks = await api('tracks');
  if (S.current && !S.tracks.some(t => t.id === S.current.id)) blank();
  drawRows();
  if (!S.current && S.tracks.length) await select(firstTrack());
});

// ---- adding music --------------------------------------------------------
const query = $('query');
const fit = () => { query.style.height = '40px'; query.style.height = `${Math.min(140, Math.max(40, query.scrollHeight))}px`; };
query.addEventListener('input', fit);
query.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); $('find').requestSubmit(); } });
$('find').onsubmit = e => {
  e.preventDefault();
  guard(async () => {
    if (!query.value.trim()) return query.focus();
    if (!S.canGet) { await openSettings(); return toast(TEXT.need_login); }
    const { jobs } = await api('jobs', { kind: 'get', query: query.value });
    query.value = '';
    fit();
    toast(TEXT.queued(jobs.length));
  })();
};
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
  if (link) { query.value = link.trim(); fit(); query.focus(); }
});

// ---- activity ------------------------------------------------------------
function jobCard(j) {
  const running = j.state === 'running', here = j.stages.indexOf(j.stage), open = S.openLogs.has(j.id);
  const state = running && j.total > 1 ? TEXT.file_of(j.index, j.total) : TEXT.states[j.state];
  return el('div', { class: `job ${j.state}` },
    el('div', { class: 'line' }, el('b', { title: j.title }, j.title), el('small', {}, state)),
    running && el('div', { class: 'steps' }, ...j.stages.map((_, i) => el('i', { class: i < here ? 'past' : i === here ? 'here' : '' }))),
    running && el('p', {}, TEXT.stages[j.stage] || TEXT.preparing),
    j.error && el('p', {}, j.error),
    ...(running ? [] : j.checks.map(c => el('p', {}, `${TEXT.d.check[c.name] || c.name}: ${c.detail}`))),
    el('div', { class: 'acts' },
      !j.finished && el('button', { onclick: guard(async e => { e.target.textContent = TEXT.stopping; await api(`jobs/${j.id}/cancel`, {}); }) }, TEXT.stop),
      j.finished && j.tracks.length === 1 && el('button', { onclick: () => select(j.tracks[0]) }, TEXT.open),
      j.started > 0 && el('button', { onclick: guard(() => toggleLog(j.id)) }, open ? TEXT.hide_log : TEXT.show_log)),
    open && el('pre', { class: 'log', 'data-log': j.id }, S.logs.get(j.id).join('\n')));
}
async function toggleLog(id) {
  if (!S.openLogs.delete(id)) { S.logs.set(id, (await api(`jobs/${id}/log`)).lines); S.openLogs.add(id); }
  drawJobs();
}
function drawJobs() {
  const order = { running: 0, queued: 1 };
  const list = [...S.jobs.values()].sort((a, b) => (order[a.state] ?? 2) - (order[b.state] ?? 2) || (a.state === 'queued' ? a.id - b.id : b.id - a.id));
  $('jobs').replaceChildren(...(list.length ? list.map(jobCard) : [note(TEXT.empty_jobs)]));
  for (const pre of $('jobs').querySelectorAll('.log')) pre.scrollTop = pre.scrollHeight;
}
async function finished(j) {
  if (j.state === 'failed') toast(j.error);
  if (!j.tracks.length) return;
  await loadTracks();
  if (j.tracks.includes(S.current?.id)) select(S.current.id, { reload: true });
  else if (j.kind === 'get' && audio.paused) select(j.tracks[0]);        // never interrupt what's playing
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
    if (m.type === 'library') loadTracks();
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
  $('sheet-wrap').classList.remove('closing');
  $('sheet-wrap').hidden = false;
  $('app').inert = true;
  $('sheet-body').scrollTop = 0;
  $('sheet-close').focus({ focusVisible: false });
}
function closeSheet() {
  if (!S.sheet) return;
  S.sheet = null;
  $('app').inert = false;
  $('sheet-wrap').classList.add('closing');
  setTimeout(() => { if (!S.sheet) $('sheet-wrap').hidden = true; }, still.matches ? 0 : 300);
  opener?.focus({ focusVisible: false });
}
$('scrim').onclick = $('sheet-close').onclick = closeSheet;

const group = ([title, line], ...kids) => el('section', { class: 'group' }, el('h3', {}, title), line && el('p', {}, line), ...kids);
const facts = pairs => el('dl', { class: 'list' }, ...pairs.filter(p => p[1]).map(([k, v]) => el('div', {}, el('dt', {}, k), el('dd', {}, v))));
const status = (name, kind, line, wide) => el('div', { class: `status ${kind}${wide ? ' wide' : ''}` }, el('span', {}, name), el('small', {}, line));

$('open-details').onclick = () => {
  const t = S.current, D = TEXT.d;
  const act = body => guard(async () => { await api('jobs', { track: t.id, ...body }); closeSheet(); });
  openSheet('details', D.title, [
    group([t.title, t.artist], facts([
      [D.tempo, t.variable ? `${t.bpm_min.toFixed(1)} to ${t.bpm_max.toFixed(1)} BPM` : `${t.bpm.toFixed(2)} BPM`],
      [D.key, t.key_regions.length > 1 ? t.key_regions.map(r => `${keyText(r.key)} from ${mmss(r.start)}`).join(', ') : keyText(t.key)],
      [D.genres, t.genres.join(', ')], [D.moods, t.moods.join(', ')],
      [D.loudness, t.lufs != null && `${t.lufs.toFixed(1)} LUFS`],
      [D.peak, t.loudness.true_peak_db != null && `${t.loudness.true_peak_db.toFixed(1)} dB`],
      ...Object.entries(D.meta).map(([k, name]) => [name, t.meta[k] && String(t.meta[k])])])),
    t.checks.length > 0 && group([D.checks, ''],
      ...t.checks.map(c => status(D.check[c.name] || c.name, { pass: 'ok', fail: 'bad', warn: 'warn' }[c.status] || '', c.detail, true))),
    group([D.file, ''], facts([[D.format, t.format], [D.path, t.path], [D.source, t.source]])),
  ], [
    el('button', { class: 'btn soft', onclick: guard(() => api(`track/${t.id}/reveal`, {})) }, D.explorer),
    el('button', { class: 'btn soft', onclick: act({ kind: 'check' }) }, D.quality),
    el('button', { class: 'btn soft', onclick: act({ kind: 'analyze', force: true }) }, D.redo),
  ]);
};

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
    const pick = pickKind && el('button', { class: 'btn soft', onclick: guard(async () => {
      const { paths } = await api('pick', { kind: pickKind });
      if (paths[0]) { input.value = paths[0]; set(key, paths[0]); }
    }) }, T.choose);
    return el('div', { class: 'field' }, el('label', { for: id }, label), pick ? el('div', { class: 'with-btn' }, input, pick) : input);
  };
  const toggleRow = (label, sub, on, change) => {
    const b = el('button', { class: 'switch-btn', role: 'switch', 'aria-checked': String(on), 'aria-label': label,
      onclick: () => { on = !on; b.ariaChecked = String(on); change(on); } }, el('span', { class: 'switch' }, el('i')));
    return el('div', { class: 'field toggle' }, el('div', { class: 'lab' }, label, sub && el('small', {}, sub)), b);
  };
  const flag = (key, label, sub) => toggleRow(label, sub, v[key], on => set(key, on));
  const choice = (key, label, names) => {
    const opts = Object.keys(names), seg = el('div', { class: 'segment', role: 'radiogroup', 'aria-label': label, style: { '--n': opts.length } });
    const mark = o => {
      seg.style.setProperty('--i', opts.indexOf(o));
      [...seg.children].forEach((b, i) => { b.ariaChecked = String(opts[i] === o); });
    };
    seg.append(...opts.map(o => el('button', { role: 'radio', onclick: () => { mark(o); set(key, o); } }, names[o])));
    mark(v[key]);
    return el('div', { class: 'field' }, el('span', { class: 'lab' }, label), seg);
  };
  const button = (label, onclick, disabled = false) => el('div', { class: 'field' }, el('div', {}, el('button', { class: 'btn soft', disabled, onclick }, label)));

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
    group(T.keys, text('databases.acoustid_key', T.acoustid), text('databases.lastfm_key', T.lastfm), text('databases.discogs_token', T.discogs)),
    group(T.setup, ...tools.map(r => status(T.rows[r.name] || r.name, r.ok ? 'ok' : 'bad', r.ok ? T.ready : T.missing)),
      has('essentia') && !has('genre/mood models') && button(T.get_models, job({ kind: 'models' }))),
  ], [save]);
});
$('open-settings').onclick = openSettings;

// ---- start ---------------------------------------------------------------
async function start() {
  const s = await api('state');
  S.notation = s.notation;
  S.canGet = s.can_get;
  S.rate = s.waveform_rate;
  S.jobs = new Map(s.jobs.map(j => [j.id, j]));
  S.tracks = s.tracks;
  drawJobs();
  drawHeads();
  if (!S.tracks.length) blank();
  drawRows();
  if (S.tracks.length && !S.current) await select(firstTrack());
}

for (const n of document.querySelectorAll('[data-t]')) n.textContent = TEXT[n.dataset.t];
query.placeholder = TEXT.find_placeholder;
$('filter').placeholder = $('filter').ariaLabel = TEXT.filter;
$('mixes').title = TEXT.mixes_hint;
stage.ariaLabel = TEXT.seek;
for (const [id, t] of [['open-settings', TEXT.settings], ['prev', TEXT.prev], ['next', TEXT.next], ['sheet-close', TEXT.close]]) $(id).title = $(id).ariaLabel = t;
$('volume').ariaLabel = TEXT.volume;
try {
  S.sort = JSON.parse(localStorage.sort);
  if (!value[S.sort.by]) throw 0;
} catch { S.sort = { by: 'added', up: false }; }
setVolume(Math.min(1, Math.max(0, parseFloat(localStorage.volume ?? 0.8) || 0)));
playIcon();
$('deck').classList.add('blank');

await Promise.race([document.fonts.load('600 16px Mona'), new Promise(r => setTimeout(r, 2000))]);
for (const bar of [document.querySelector('.find'), document.querySelector('.tools'), $('transport')]) {
  glass(bar, { bevel: 20, bend: 34, blur: 5, after: 'saturate(1.4)' });
}
for (const p of document.querySelectorAll('.panel')) glass(p, { bevel: 24, bend: 44, blur: 14, after: 'saturate(1.5)' });
glass(lens, { bevel: 34, bend: 62, blur: 0.4, after: 'saturate(1.25) brightness(1.12)' });
glass($('sheet'), { bevel: 28, bend: 54, blur: 16, after: 'saturate(1.5)' });
requestAnimationFrame(tick);
await guard(start)();
listen();
