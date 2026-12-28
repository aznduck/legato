import {drawMap} from '/map.js';
import {Piano} from '/piano.js';

const $ = id => document.getElementById(id);
const piano = new Piano();
const clock = s => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
const minutes = s => s < 90 ? `${Math.max(5, Math.round(s / 5) * 5)} seconds` : `${Math.round(s / 60)} minutes`;

async function api(path, method = 'GET', body) {
  let reply;
  try {
    reply = await fetch('/api/songs' + path, {method, body});
  } catch {
    throw new Error('Legato is not running. Start it again, then reload this page.');
  }
  const data = await reply.json();
  if (!reply.ok) throw new Error(data.error);
  return data;
}

function tell(id, text) {
  $(id).textContent = text || '';
  $(id).hidden = !text;
}

function element(tag, properties = {}, ...children) {
  const node = Object.assign(document.createElement(tag), properties);
  node.append(...children);
  return node;
}

// The list of songs

let songs = [];
let confirming = null;  // the song whose Delete button was pressed once
let uploading = 0;
let refreshTimer;

async function refresh() {
  clearTimeout(refreshTimer);
  if (!$('library').hidden) {
    try {
      const data = await api('');
      songs = data.songs;
      tell('problem', data.problem && `${data.problem} Songs can't be transcribed until this is fixed.`);
      if ($('message').dataset.lost) { tell('message'); delete $('message').dataset.lost; }
      drawSongs();
    } catch (error) {
      tell('message', error.message);
      $('message').dataset.lost = '1';
    }
    refreshTimer = setTimeout(refresh, 2000);
  }
}

function describeSong(song) {
  if (song.status === 'waiting') return 'Waiting';
  if (song.status === 'failed') return song.error;
  if (song.status === 'writing') return 'Writing the score';
  if (song.status === 'listening') {
    const so_far = `Listening to the song, ${clock(song.elapsed)} so far`;
    if (!song.expected) return so_far;
    const left = song.expected - song.elapsed;
    return left > 0 ? `${so_far}, about ${minutes(left)} left` : `${so_far}, almost done`;
  }
  return [song.artist, clock(song.duration)].filter(Boolean).join(', ');
}

let drawn = '';
function drawSongs() {
  // Redraw only when something changed, so that focus and clicks are not lost.
  const state = JSON.stringify([confirming, songs.map(s => [s.id, s.title, describeSong(s), s.status, s.outline])]);
  if (state === drawn) return;
  drawn = state;
  const focused = document.activeElement?.dataset?.key;
  $('songs').replaceChildren(...songs.map(song => {
    const lane = element('canvas', {className: 'map'});
    lane.ariaHidden = 'true';
    const open = element('button', {className: 'open', disabled: song.status !== 'ready', onclick: () => { location.hash = song.id; }},
      element('span', {className: 'names'}, element('b', {textContent: song.title}), element('span', {textContent: describeSong(song)})), lane);
    open.dataset.key = song.id + 'open';
    const row = element('li', {}, open);
    if (song.status === 'failed') row.append(element('button', {textContent: 'Try again', onclick: () => act(song, '/retry', 'POST')}));
    const busy = song.status === 'listening' || song.status === 'waiting';
    const remove = element('button', {
      textContent: confirming === song.id ? (busy ? 'Yes, cancel it' : 'Yes, delete it') : busy ? 'Cancel' : 'Delete',
      onclick: () => {
        if (confirming === song.id) { confirming = null; act(song, '', 'DELETE'); } else { confirming = song.id; drawSongs(); }
      },
      onblur: () => { if (confirming === song.id) setTimeout(() => { if (document.activeElement !== document.querySelector(`[data-key="${song.id}remove"]`)) { confirming = null; drawSongs(); } }, 200); },
    });
    remove.dataset.key = song.id + 'remove';
    row.append(remove);
    if (song.status === 'ready') drawOutline(song, lane);
    if (song.status === 'listening') {
      lane.replaceWith(element('span', {className: 'map'}));
      const bar = element('progress', {max: 1});
      if (song.expected) bar.value = Math.min(0.97, song.elapsed / song.expected);
      bar.ariaLabel = 'Progress';
      open.lastElementChild.append(bar);
    }
    return row;
  }));
  if (focused) document.querySelector(`[data-key="${focused}"]`)?.focus();
}

const outlines = new Map();
async function drawOutline(song, canvas) {
  if (!song.outline) return;
  const key = song.id + song.outline;
  try {
    if (!outlines.get(key)) outlines.set(key, await api(`/${song.id}/outline`));
    drawMap(canvas, outlines.get(key));
  } catch {
    // The song can be opened without its picture.
  }
}
addEventListener('resize', () => { drawn = ''; if (!$('library').hidden) drawSongs(); });

async function act(song, path, method) {
  try { await api('/' + song.id + path, method); } catch (error) { tell('message', error.message); }
  refresh();
}

async function addFiles(files) {
  if (!files.length) return;
  location.hash = '';
  tell('message');
  const events = files.filter(f => /\.json$/i.test(f.name));
  const audio = files.filter(f => !/\.json$/i.test(f.name));
  if (events.length && (events.length > 1 || audio.length !== 1)) {
    return tell('message', 'To use a finished transcription, drop one song together with its events.json.');
  }
  uploading++;
  try {
    for (const file of audio) {
      const {id} = await api(`?name=${encodeURIComponent(file.name)}${events.length ? '&wait=1' : ''}`, 'PUT', file);
      if (events.length) await api(`/${id}/events`, 'PUT', events[0]);
    }
  } catch (error) {
    tell('message', error.message);
  } finally {
    uploading--;
  }
  refresh();
}

$('file').onchange = event => { addFiles([...event.target.files]); event.target.value = ''; };
let depth = 0;
const dragging = on => document.body.classList.toggle('dragging', on);
addEventListener('dragenter', event => { event.preventDefault(); depth++; dragging(true); });
addEventListener('dragleave', () => { if (--depth <= 0) { depth = 0; dragging(false); } });
addEventListener('dragover', event => event.preventDefault());
addEventListener('drop', event => { event.preventDefault(); depth = 0; dragging(false); addFiles([...event.dataTransfer.files]); });
addEventListener('beforeunload', event => { if (uploading) event.preventDefault(); });

// The score

let song = null;
let score = null;
let cells = [];
let now = -1;
let request = 0;

const reducedMotion = matchMedia('(prefers-reduced-motion:reduce)');

function show(position) {
  if (!score) return;
  const bar = Math.min(score.bars - 1, Math.floor((position + 0.02) / score.barSeconds));
  $('time').textContent = clock(position);
  $('head').style.left = `${100 * position / (score.bars * score.barSeconds)}%`;
  if (bar === now) return;
  $('seek').value = bar * score.barSeconds;
  $('seek').ariaValueText = `Bar ${bar + 1}`;
  cells[now]?.classList.remove('on');
  cells[bar]?.classList.add('on');
  now = bar;
  $('bar').textContent = `Bar ${bar + 1}`;
  if (piano.playing && $('follow').ariaPressed === 'true') reveal(cells[bar]);
}

function reveal(cell, always = false) {
  if (!cell) return;
  const box = cell.getBoundingClientRect(), bottom = $('dock').getBoundingClientRect().top;
  if (always || box.top < 8 || box.bottom > bottom - box.height * 0.3) {
    scrollTo({top: scrollY + box.top - 48, behavior: reducedMotion.matches ? 'auto' : 'smooth'});
  }
}

function go(position) { piano.seek(position); show(position); }

async function start() {
  $('play').disabled = true;
  try {
    const id = song?.id;
    await piano.load();
    if (song?.id !== id || !score) return;
    await piano.play();
    tick();
  } catch (error) {
    tell('note', error.message);
  } finally {
    $('play').disabled = !score;
    label();
  }
}

function label() { $('play').textContent = piano.playing ? 'Pause' : 'Play'; }
function stop() { piano.pause(); label(); }
function tick() { if (!piano.playing) return; show(piano.position); requestAnimationFrame(tick); }
piano.onend = () => { label(); show(0); };

function drawPages() {
  cells = [];
  now = -1;
  const drawings = score.pages.map((svg, i) => {
    const page = element('div', {className: 'page'});
    page.innerHTML = svg;
    page.firstElementChild.setAttribute('role', 'img');
    page.firstElementChild.setAttribute('aria-label', `${song.title}, page ${i + 1}`);
    return page;
  });
  $('pages').replaceChildren(...drawings);
  for (const page of drawings) {
    const outer = page.getBoundingClientRect();
    for (const measure of page.querySelectorAll('g.measure')) {
      // The staff lines give the bar's width; notes may stick out of the staves.
      const staves = [...measure.querySelectorAll(':scope > g.staff')].map(staff => {
        const lines = [...staff.children].filter(c => c.tagName === 'path').map(c => c.getBoundingClientRect());
        return {left: Math.min(...lines.map(b => b.left)), right: Math.max(...lines.map(b => b.right)),
          top: Math.min(...lines.map(b => b.top)), bottom: Math.max(...lines.map(b => b.bottom))};
      });
      const left = Math.min(...staves.map(b => b.left)), right = Math.max(...staves.map(b => b.right));
      const top = Math.min(...staves.map(b => b.top)), bottom = Math.max(...staves.map(b => b.bottom));
      const index = cells.length, room = (bottom - top) * 0.16;
      const cell = element('i', {title: `Play from bar ${index + 1}`, onclick: () => { go(index * score.barSeconds); if (!piano.playing) start(); }});
      const percent = (value, of) => `${100 * value / of}%`;
      cell.style.left = percent(left - outer.left, outer.width);
      cell.style.width = percent(right - left, outer.width);
      cell.style.top = percent(top - room - outer.top, outer.height);
      cell.style.height = percent(bottom - top + 2 * room, outer.height);
      cells.push(cell);
      page.append(cell);
    }
  }
}

function drawSongMap() {
  drawMap($('map'), score, score.checks.map(c => c.bar).filter(bar => bar && bar <= score.bars));
  let free = 0;
  $('sections').replaceChildren(...score.sections.map(([bar, label]) => {
    const node = element('span', {textContent: label});
    node.style.left = `${100 * bar / score.bars}%`;
    return node;
  }));
  for (const node of $('sections').children) {  // leave out names that would overlap
    if (node.offsetLeft < free || node.offsetLeft + node.offsetWidth > $('sections').offsetWidth) node.style.visibility = 'hidden';
    else free = node.offsetLeft + node.offsetWidth + 8;
  }
}
addEventListener('resize', () => { if (score) drawSongMap(); });
matchMedia('(prefers-color-scheme:dark)').addEventListener('change', () => { drawn = ''; if (score) drawSongMap(); else refresh(); });

function drawSettings() {
  const chosen = {
    left_hand: score.used.left_hand,
    octave: song.settings.octave === null ? '' : String(song.settings.octave),
    half_time: String(song.settings.half_time),
  };
  for (const [name, value] of Object.entries(chosen)) {
    for (const button of $(name).querySelectorAll('button')) button.ariaPressed = String(button.value === value);
  }
  $('half_time').hidden = !score.canHalve;
  const moves = {'-2': 'two octaves down', '-1': 'octave down', 0: 'as heard', 1: 'octave up', 2: 'two octaves up'};
  $('octave').querySelector('[value=""]').textContent = song.settings.octave === null ? `Automatic (${moves[score.used.octave]})` : 'Automatic';
  tell('note', song.settings.octave === null && score.octaveUnsure && "Legato wasn't sure which octave the melody belongs in. If it looks too high or too low, change it under Melody.");
  const list = score.checks;
  $('checks').hidden = !list.length;
  $('checks').querySelector('summary').textContent = `Check by ear (${list.length})`;
  $('checks').querySelector('ul').replaceChildren(...list.map(({text, bar}) => {
    const row = element('li');
    if (bar && bar <= score.bars) row.append(element('button', {textContent: `Bar ${bar}`, onclick: () => { go((bar - 1) * score.barSeconds); reveal(cells[bar - 1], true); }}));
    row.append(element('span', {textContent: text}));
    return row;
  }));
}

async function loadScore() {
  const mine = ++request;
  $('pages').classList.add('busy');
  try {
    const data = await api(`/${song.id}/score`);
    if (mine !== request) return;
    // Keep the place in the song when only the settings change.
    const share = score ? piano.position / (score.bars * score.barSeconds) : 0;
    const sameBars = score?.bars === data.bars && score?.barSeconds === data.barSeconds;
    const length = data.bars * data.barSeconds;
    score = data;
    if (!sameBars) piano.seek(share * length);
    piano.setScore(data.notes, length);
    $('seek').max = (data.bars - 1) * data.barSeconds;
    $('seek').step = data.barSeconds;
    drawPages();
    drawSettings();
    drawSongMap();
    show(piano.position);
    $('play').disabled = false;
  } catch (error) {
    if (mine === request) tell('note', error.message);
  } finally {
    if (mine === request) $('pages').classList.remove('busy');
  }
}

let saving = Promise.resolve();
function save(changes) {
  const id = song.id;
  saving = saving.then(() => api('/' + id, 'PATCH', JSON.stringify(changes)))
    .then(() => { if (song?.id === id) return loadScore(); })
    .catch(error => tell('note', error.message));
}

for (const name of ['left_hand', 'octave', 'half_time']) {
  $(name).onclick = event => {
    const button = event.target.closest('button');
    if (!button || !score) return;
    const value = name === 'octave' ? (button.value === '' ? null : Number(button.value))
      : name === 'half_time' ? button.value === 'true' : button.value;
    song.settings = {...song.settings, [name]: value};
    for (const other of $(name).querySelectorAll('button')) other.ariaPressed = String(other === button);
    save({settings: song.settings});
  };
}
for (const name of ['title', 'artist']) {
  $(name).onchange = () => {
    const value = $(name).value.trim();
    if (name === 'title' && !value) { $(name).value = song.title; return; }
    song[name] = value;
    document.title = `${song.title} - Legato`;
    save({[name]: value});
  };
  $(name).onkeydown = event => { if (event.key === 'Enter') event.target.blur(); };
}

async function route() {
  const id = location.hash.slice(1);
  if (!id) {
    stop();
    song = score = null;
    request++;
    document.title = 'Legato';
    $('score').hidden = true;
    $('library').hidden = false;
    return refresh();
  }
  try {
    const found = (await api('')).songs.find(s => s.id === id && s.status === 'ready');
    if (location.hash.slice(1) !== id) return;
    if (!found) { location.hash = ''; return; }
    stop();
    piano.offset = 0;
    song = found;
    score = null;
  } catch (error) {
    return tell('message', error.message);
  }
  $('library').hidden = true;
  $('score').hidden = false;
  $('play').disabled = true;
  $('checks').hidden = true;
  $('pages').replaceChildren();
  $('sections').replaceChildren();
  $('map').width = 0;
  tell('note', 'Opening the score. The first time takes a few seconds.');
  document.title = `${song.title} - Legato`;
  $('title').value = song.title;
  $('artist').value = song.artist;
  for (const kind of ['pdf', 'musicxml']) $(kind).href = `/api/songs/${id}/${kind}`;
  scrollTo(0, 0);
  loadScore();
}

$('back').onclick = () => { location.hash = ''; };
$('play').onclick = () => { if (piano.playing) stop(); else start(); };
$('seek').oninput = event => go(Number(event.target.value));
$('speed').onchange = event => piano.setSpeed(Number(event.target.value));
$('follow').onclick = () => { $('follow').ariaPressed = String($('follow').ariaPressed !== 'true'); };
addEventListener('keydown', event => {
  if (!score || /SELECT|INPUT|BUTTON|SUMMARY|^A$/.test(event.target.tagName)) return;
  if (event.key === ' ') { event.preventDefault(); $('play').click(); }
  if (event.key === 'ArrowRight') go(Math.min(score.bars - 1, now + 1) * score.barSeconds);
  if (event.key === 'ArrowLeft') go(Math.max(0, now - 1) * score.barSeconds);
});
addEventListener('hashchange', route);
route();
