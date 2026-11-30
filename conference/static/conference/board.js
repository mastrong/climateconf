(function () {
  const cfgEl = document.getElementById('sb-config');
  if (!cfgEl) return;
  const cfg = JSON.parse(cfgEl.textContent);
  const PX = 1.4, SNAP = 5, DEFAULT_LEN = 20, POLL_MS = 12000;
  const $ = (id) => document.getElementById(id);
  const grid = $('sb-grid'), msg = $('sb-msg'), drawer = $('sb-drawer');
  let dayPk = cfg.days.length ? cfg.days[0].pk : null;
  let sessions = [];
  let undo = null;      // {pk, room, start, end, version}: the session as it was before its last move
  let editing = null;   // session being edited in the drawer, or {pk: null, ...} when creating
  let busy = 0;         // >0 while the user is dragging/resizing; polling waits until it is 0
  let built = null;     // {lo, hi} minutes covered by the current grid skeleton
  const blocks = new Map();     // session pk -> block element, reused between refreshes
  const colBodies = new Map();  // room pk (as string, '' = no room) -> column body element

  const toMin = (t) => { const [h, m] = t.split(':').map(Number); return h * 60 + m; };
  const toTime = (n) => String(Math.floor(n / 60)).padStart(2, '0') + ':' + String(n % 60).padStart(2, '0');
  const snap = (n) => Math.round(n / SNAP) * SNAP;
  const csrf = () => (document.cookie.match(/csrftoken=([^;]+)/) || [])[1] || '';
  const byPk = (pk) => sessions.find((s) => s.pk === pk);
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  };
  const say = (text) => { msg.textContent = text || ''; };

  async function post(url, body) {
    const r = await fetch(url, {
      method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf()},
      body: JSON.stringify(body),
    });
    const data = await r.json().catch(() => ({error: 'Server error'}));
    if (!r.ok) { const err = new Error(data.error || 'Save failed'); err.status = r.status; throw err; }
    return data;
  }

  // A save was refused because someone else got there first (409) or deleted the session (404):
  // reload the day so the board shows the current state. Other errors just revert the visual change.
  async function fail(err) {
    if (err.status === 409 || err.status === 404) {
      say(err.message + ' The board has been refreshed' + (err.status === 409 ? ' - try again.' : '.'));
      undo = null; closeDrawer(); await load();
    } else {
      say(err.message); sync();
    }
  }

  async function fetchSessions() {
    const r = await fetch(cfg.dataUrl + '?day=' + dayPk);
    if (!r.ok) throw new Error('Could not load the schedule.');
    return (await r.json()).sessions;
  }

  async function load() {
    if (dayPk === null) { grid.textContent = 'This edition has no days yet.'; return; }
    try { sessions = await fetchSessions(); } catch (err) { say(err.message); return; }
    layout(true); renderTabs(); sync();
  }

  // ---- grid skeleton (axis + room columns); only rebuilt on day change or when the time range grows ----
  function range() {
    let lo = 7 * 60, hi = 20 * 60;
    sessions.forEach((s) => {
      lo = Math.min(lo, Math.floor(toMin(s.start) / 60) * 60);
      hi = Math.max(hi, Math.ceil(toMin(s.end) / 60) * 60);
    });
    return {lo, hi};
  }

  function layout(force) {
    const {lo, hi} = range();
    if (!force && built && built.lo === lo && built.hi === hi) return;
    built = {lo, hi};
    blocks.clear(); colBodies.clear(); grid.replaceChildren();
    const height = (hi - lo) * PX;
    const axis = el('div', 'sb-axis');
    axis.style.paddingTop = '2rem';
    const axisBody = el('div'); axisBody.style.cssText = 'position:relative;height:' + height + 'px';
    for (let m = lo; m <= hi; m += 60) {
      const t = el('span', '', toTime(m)); t.style.top = (m - lo) * PX + 'px'; axisBody.append(t);
    }
    axis.append(axisBody); grid.append(axis);

    cfg.rooms.concat([{pk: '', name: 'No room'}]).forEach((room) => {
      const col = el('div', 'sb-col'); col.dataset.room = room.pk;
      col.append(el('div', 'sb-col-head', room.name));
      const body = el('div', 'sb-col-body'); body.style.height = height + 'px';
      for (let m = lo; m <= hi; m += 30) {
        const line = el('div', 'sb-line' + (m % 60 === 0 ? ' h' : '')); line.style.top = (m - lo) * PX + 'px'; body.append(line);
      }
      body.addEventListener('click', (e) => {
        if (e.target !== body && !e.target.classList.contains('sb-line')) return;
        const y = e.clientY - body.getBoundingClientRect().top;
        const start = Math.floor((built.lo + y / PX) / SNAP) * SNAP;
        openDrawer({pk: null, room: room.pk, start: toTime(start), end: toTime(start + DEFAULT_LEN), type: 'Talk', title: ''});
      });
      colBodies.set(String(room.pk), body);
      col.append(body); grid.append(col);
    });
  }

  function renderTabs() {
    const tabs = $('sb-tabs'); tabs.replaceChildren();
    cfg.days.forEach((d) => {
      const b = el('button', '', d.label); b.type = 'button';
      b.setAttribute('aria-selected', d.pk === dayPk);
      b.onclick = () => { dayPk = d.pk; undo = null; closeDrawer(); load(); };
      tabs.append(b);
    });
  }

  // ---- blocks: created once per session, then updated in place so nothing flashes or loses its place ----
  function makeBlock(s) {
    const b = el('div', 'sb-block');
    b.dataset.pk = s.pk;
    b._title = el('b'); b._sub = el('small');
    const h = el('div', 'sb-handle');
    b.append(b._title, b._sub, h);
    b.addEventListener('pointerdown', (e) => startDrag(e, b, h));
    return b;
  }

  function fill(b, s) {
    b.className = 'sb-block sb-t-' + s.type.split(' ')[0];
    b.style.top = (toMin(s.start) - built.lo) * PX + 'px';
    b.style.height = Math.max((toMin(s.end) - toMin(s.start)) * PX, 14) + 'px';
    b.style.transform = '';
    b._title.textContent = s.title;
    b._sub.textContent = s.start + '–' + s.end + (s.speaker ? ' · ' + s.speaker : '');
    b.title = s.title;
  }

  function flash(b) {
    b.classList.remove('sb-flash'); void b.offsetWidth;  // restart the animation if it is already running
    b.classList.add('sb-flash');
    b.addEventListener('animationend', () => b.classList.remove('sb-flash'), {once: true});
  }

  // Reconcile the DOM with `sessions`. `changed` = pks to highlight (edits made by someone else).
  function sync(changed) {
    layout(false);
    const seen = new Set();
    sessions.forEach((s) => {
      seen.add(s.pk);
      let b = blocks.get(s.pk);
      if (!b) { b = makeBlock(s); blocks.set(s.pk, b); }
      fill(b, s);
      const body = colBodies.get(String(s.room)) || colBodies.get('');
      if (b.parentNode !== body) body.append(b);
      if (changed && changed.has(s.pk)) flash(b);
    });
    blocks.forEach((b, pk) => { if (!seen.has(pk)) { b.remove(); blocks.delete(pk); } });
    flagOverlaps();
    $('sb-undo').disabled = !undo;
  }

  function flagOverlaps() {
    blocks.forEach((b) => b.classList.remove('overlap'));
    sessions.forEach((a) => sessions.forEach((c) => {
      if (a.pk >= c.pk || a.room === '' || String(a.room) !== String(c.room)) return;
      if (toMin(a.start) < toMin(c.end) && toMin(c.start) < toMin(a.end)) {
        blocks.get(a.pk).classList.add('overlap'); blocks.get(c.pk).classList.add('overlap');
      }
    }));
  }

  // ---- drag / resize ----
  function startDrag(e, b, handle) {
    const s = byPk(Number(b.dataset.pk));
    if (!s) return;
    e.preventDefault();
    const resize = e.target === handle;
    const y0 = e.clientY, x0 = e.clientX, lo = built.lo;
    const start0 = toMin(s.start), end0 = toMin(s.end), len = end0 - start0;
    const before = {pk: s.pk, room: s.room, start: s.start, end: s.end};
    const next = {room: s.room, start: start0, end: end0};
    let moved = false;
    const cols = Array.from(grid.querySelectorAll('.sb-col'));
    const origCol = b.closest('.sb-col');
    busy++;
    b.setPointerCapture(e.pointerId);

    const cleanup = () => {
      b.removeEventListener('pointermove', onMove); b.removeEventListener('pointerup', onUp);
      b.removeEventListener('pointercancel', onCancel);
      b.classList.remove('dragging');
    };
    const onMove = (ev) => {
      if (Math.abs(ev.clientY - y0) + Math.abs(ev.clientX - x0) > 4) moved = true;
      if (!moved) return;
      b.classList.add('dragging');
      const dm = snap((ev.clientY - y0) / PX);
      if (resize) {
        next.end = Math.max(start0 + SNAP, end0 + dm);
        b.style.height = (next.end - start0) * PX + 'px';
      } else {
        next.start = Math.max(0, start0 + dm); next.end = next.start + len;
        b.style.top = (next.start - lo) * PX + 'px';
        const col = cols.find((c) => { const r = c.getBoundingClientRect(); return ev.clientX >= r.left && ev.clientX < r.right; });
        if (col) {
          next.room = col.dataset.room;
          // Shift sideways instead of reparenting, which would drop the pointer capture.
          b.style.transform = 'translateX(' + (col.getBoundingClientRect().left - origCol.getBoundingClientRect().left) + 'px)';
        }
      }
    };
    const onCancel = () => { cleanup(); busy--; sync(); };
    const onUp = async () => {
      cleanup();
      if (!moved) { busy--; openDrawer(s); return; }
      const patch = {pk: s.pk, room: next.room, start: toTime(next.start), end: toTime(next.end), version: s.version};
      try {
        say('Saving…');
        const data = await post(cfg.saveUrl, patch);
        Object.assign(s, data.session);
        undo = Object.assign(before, {version: s.version});  // so Undo is refused if someone else edits it first
        say('');
        busy--; sync();
      } catch (err) { await fail(err); busy--; }
    };
    b.addEventListener('pointermove', onMove); b.addEventListener('pointerup', onUp);
    b.addEventListener('pointercancel', onCancel);
  }

  // ---- drawer ----
  const typeSel = $('sb-f-type'), roomSel = $('sb-f-room'), daySel = $('sb-f-day');
  cfg.types.forEach((t) => typeSel.append(new Option(t, t)));
  cfg.days.forEach((d) => daySel.append(new Option(d.label, d.pk)));
  roomSel.append(new Option('No room', ''));
  cfg.rooms.forEach((r) => roomSel.append(new Option(r.name, r.pk)));

  function openDrawer(s) {
    editing = s;
    $('sb-drawer-title').textContent = s.pk ? 'Edit session' : 'New session';
    $('sb-f-title').value = s.title; typeSel.value = s.type; roomSel.value = s.room; daySel.value = dayPk;
    $('sb-f-start').value = s.start; $('sb-f-end').value = s.end;
    const full = $('sb-full'); full.hidden = !s.pk; if (s.pk) full.href = s.edit_url;
    drawer.hidden = false; $('sb-f-title').focus();
  }
  function closeDrawer() { drawer.hidden = true; editing = null; }

  // Picking "Break" on a new session pre-fills the title, so lunch and coffee are one click.
  typeSel.addEventListener('change', () => {
    const t = $('sb-f-title');
    if (typeSel.value === 'Break' && !t.value) t.value = 'Break';
  });

  $('sb-save').onclick = async () => {
    if (!editing) return;
    const body = {
      pk: editing.pk, version: editing.version, day: Number(daySel.value), title: $('sb-f-title').value,
      type: typeSel.value, room: roomSel.value, start: $('sb-f-start').value, end: $('sb-f-end').value,
    };
    try {
      say('Saving…'); await post(cfg.saveUrl, body); say(''); closeDrawer(); undo = null;
      dayPk = body.day;  // follow the session if it moved to another day
      await load();
    } catch (err) { await fail(err); }
  };
  $('sb-cancel').onclick = closeDrawer;

  $('sb-undo').onclick = async () => {
    if (!undo) return;
    try { await post(cfg.saveUrl, undo); undo = null; say(''); await load(); } catch (err) { await fail(err); }
  };

  $('sb-dup').onclick = async () => {
    const others = cfg.days.filter((d) => d.pk !== dayPk);
    const answer = prompt('Copy this day\'s sessions to which day? (the day must be empty)\n' +
      others.map((d, i) => (i + 1) + ' = ' + d.label).join('\n'));
    const target = others[Number(answer) - 1];
    if (!target) return;
    try {
      await post(cfg.duplicateUrl, {source: dayPk, target: target.pk});
      dayPk = target.pk; undo = null; say(''); await load();
    } catch (err) { say(err.message); }
  };

  // ---- pick up other people's edits without disturbing the user ----
  const one = (s) => JSON.stringify([s.pk, s.room, s.start, s.end, s.type, s.title, s.speaker, s.version]);

  async function poll() {
    if (document.hidden || busy || !drawer.hidden || dayPk === null) return;
    const asked = dayPk;
    let incoming;
    try { incoming = await fetchSessions(); } catch (err) { return; }
    // The user may have started dragging, opened the drawer or switched day while we were waiting.
    if (busy || !drawer.hidden || asked !== dayPk) return;
    const known = new Map(sessions.map((s) => [s.pk, one(s)]));
    const changed = new Set(incoming.filter((s) => known.get(s.pk) !== one(s)).map((s) => s.pk));
    if (!changed.size && incoming.length === sessions.length) return;  // nothing new: leave the screen alone
    sessions = incoming;
    sync(changed);
  }

  setInterval(poll, POLL_MS);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });

  load();
})();
