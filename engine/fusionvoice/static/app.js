'use strict';
/* FusionVoice web page: shared parts. Text from the server is only ever put on the page as text, never as HTML. */
var S = { me: null, pages: {}, timer: null, theme: 'auto' };
var MENU = [['', ['dashboard']], ['Phones', ['extensions', 'groups', 'queues', 'conferences']], ['Calls', ['inbound', 'hours', 'ivrs', 'outbound', 'trunks', 'calls', 'voicemail', 'recordings']],
  ['Administration', ['users', 'settings', 'backups', 'alerts', 'log']], ['You', ['account', 'help']]];

/* crisp offline SVG icons (createElementNS only: safe under CSP script-src 'self') */
var ICONS = {
  dashboard: 'M3 10.5L12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z',
  extensions: 'M6.6 10.8a15.1 15.1 0 0 0 6.6 6.6l2.2-2.2a1 1 0 0 1 1-.24c1.1.36 2.3.56 3.6.56a1 1 0 0 1 1 1V20a1 1 0 0 1-1 1A17 17 0 0 1 3 4a1 1 0 0 1 1-1h3.5a1 1 0 0 1 1 1c0 1.25.2 2.45.57 3.57a1 1 0 0 1-.25 1.02z',
  groups: 'M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2 M9 7a4 4 0 1 0 0-8 4 4 0 0 0 0 8z M23 21v-2a4 4 0 0 0-3-3.87 M16 3.13a4 4 0 0 1 0 7.75',
  queues: 'M3 6h13 M3 12h13 M3 18h9 M19 8v8 M16 12h6',
  conferences: 'M12 12a3 3 0 1 0 0-6 3 3 0 0 0 0 6z M5 19v-1a4 4 0 0 1 4-4h6a4 4 0 0 1 4 4v1 M19 9a2.5 2.5 0 1 0 0-5 M5 9a2.5 2.5 0 1 1 0-5',
  inbound: 'M19 5L5 19 M19 15v4H5v-4 M12 4v11 M7 11l5 4 5-4',
  hours: 'M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20z M12 6v6l4 2',
  ivrs: 'M4 6h16 M4 12h10 M4 18h7 M17 14l4 2-4 2z',
  outbound: 'M5 12h14 M13 6l6 6-6 6',
  trunks: 'M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20z M2 12h20 M12 2a15 15 0 0 1 0 20 M12 2a15 15 0 0 0 0 20',
  calls: 'M3 5h18 M3 10h18 M3 15h12 M3 20h8',
  voicemail: 'M5.5 16a4.5 4.5 0 1 0 0-9 4.5 4.5 0 0 0 0 9z M18.5 16a4.5 4.5 0 1 0 0-9 4.5 4.5 0 0 0 0 9z M5.5 16h13',
  recordings: 'M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z M19 10v2a7 7 0 0 1-14 0v-2 M12 19v4 M8 23h8',
  users: 'M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2 M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8z M22 11h-6 M19 8v6',
  settings: 'M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.6.77 1 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z',
  backups: 'M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4 M7 10l5 5 5-5 M12 15V3',
  alerts: 'M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9 M13.73 21a2 2 0 0 1-3.46 0',
  log: 'M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z M14 2v6h6 M8 13h8 M8 17h6',
  account: 'M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z',
  help: 'M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20z M9.1 9a3 3 0 0 1 5.8 1c0 2-3 3-3 3 M12 17h.01'
};
function navIcon(route) {
  var ns = 'http://www.w3.org/2000/svg', s = document.createElementNS(ns, 'svg');
  s.setAttribute('viewBox', '0 0 24 24'); s.setAttribute('fill', 'none'); s.setAttribute('stroke', 'currentColor');
  s.setAttribute('stroke-width', '1.9'); s.setAttribute('stroke-linecap', 'round'); s.setAttribute('stroke-linejoin', 'round');
  var p = document.createElementNS(ns, 'path'); p.setAttribute('d', ICONS[route] || ICONS.calls);
  s.appendChild(p); return s;
}
function brandLogo() {
  var ns = 'http://www.w3.org/2000/svg', s = document.createElementNS(ns, 'svg');
  s.setAttribute('width', '26'); s.setAttribute('height', '26'); s.setAttribute('viewBox', '0 0 32 32');
  var bg = document.createElementNS(ns, 'rect'); bg.setAttribute('width', '32'); bg.setAttribute('height', '32'); bg.setAttribute('rx', '8'); bg.setAttribute('fill', '#0f172a');
  s.appendChild(bg);
  [[6, 13, 6, '#60a5fa'], [10.5, 9, 14, '#3b82f6'], [15, 6, 20, '#60a5fa'], [19.5, 10, 12, '#3b82f6'], [24, 14, 4, '#60a5fa']].forEach(function (b) {
    var r = document.createElementNS(ns, 'rect');
    r.setAttribute('x', b[0]); r.setAttribute('y', b[1]); r.setAttribute('width', '3'); r.setAttribute('height', b[2]); r.setAttribute('rx', '1.5'); r.setAttribute('fill', b[3]);
    s.appendChild(r);
  });
  return [s, el('span', null, 'Fusion', el('span', { class: 'brand-sub', text: 'Voice' }))];
}
function applyTheme(t) {
  S.theme = t;
  if (t === 'light' || t === 'dark') document.documentElement.setAttribute('data-theme', t);
  else document.documentElement.removeAttribute('data-theme');
  try { localStorage.setItem('fv_theme', t); } catch (e) {}
}
try { var savedTheme = localStorage.getItem('fv_theme'); if (savedTheme === 'light' || savedTheme === 'dark') applyTheme(savedTheme); } catch (e) {}

function el(tag, attrs) {
  var e = document.createElement(tag);
  Object.keys(attrs || {}).forEach(function (k) {
    var v = attrs[k];
    if (k === 'on') Object.keys(v).forEach(function (n) { e.addEventListener(n, v[n]); });
    else if (k === 'text') e.textContent = v;
    else if (k === 'class') e.className = v;
    else if (k === 'value') e.value = v;
    else if (v !== false && v !== null && v !== undefined) e.setAttribute(k, v === true ? '' : v);
  });
  for (var i = 2; i < arguments.length; i++) add(e, arguments[i]);
  return e;
}
function add(e, c) {
  if (c === null || c === undefined || c === false) return;
  if (Array.isArray(c)) c.forEach(function (x) { add(e, x); });
  else e.appendChild(c.nodeType ? c : document.createTextNode(String(c)));
}
function clear(e) { while (e.firstChild) e.removeChild(e.firstChild); return e; }
function card(title) {
  var c = el('section', { class: 'card' }, title ? el('h2', { text: title }) : null);
  for (var i = 1; i < arguments.length; i++) add(c, arguments[i]);
  return c;
}
function badge(text, kind) { return el('span', { class: 'badge ' + (kind || 'muted'), text: text }); }
function note(text, kind) { return el('div', { class: 'note ' + (kind || ''), role: 'status', text: text }); }
function intro(text) { return el('p', { class: 'muted', text: text }); }
function button(label, fn, cls) { return el('button', { type: 'button', class: cls || '', on: { click: fn } }, label); }
function link(label, route, cls) { return el('a', { class: 'button ' + (cls || ''), href: '#' + route, text: label }); }
/* a long list is shown one screenful at a time, so that the page stays short */
function pageSize() { return window.innerWidth < 640 ? 4 : Math.max(5, Math.floor((window.innerHeight - 420) / 52)); }
function table(heads, rows, empty, size) {
  if (!rows.length) return el('p', { class: 'empty', text: empty || 'Nothing yet.' });
  var per = size || pageSize(), at = 0, body = el('tbody'), pager = el('div', { class: 'row pager' });
  function turn(by) { at += by; draw(); }
  function draw() {
    add(clear(body), rows.slice(at, at + per).map(function (r) { return el('tr', null, r.map(function (c, i) { return el('td', { 'data-label': heads[i] }, c); })); }));
    if (rows.length <= per) return;
    var prev = button('Previous', function () { turn(-per); }, 'small'), next = button('Next', function () { turn(per); }, 'small');
    prev.disabled = at === 0;
    next.disabled = at + per >= rows.length;
    add(clear(pager), [prev, el('span', { class: 'muted', text: (at + 1) + ' - ' + Math.min(at + per, rows.length) + ' of ' + rows.length }), next]);
  }
  draw();
  return el('div', { class: 'scroll' }, el('table', null, el('thead', null, el('tr', null, heads.map(function (h) { return el('th', { text: h }); }))), body),
    rows.length > per ? pager : null);
}
function copyButton(text) {
  var b = button('Copy', function () {
    navigator.clipboard.writeText(text).then(function () { b.textContent = 'Copied'; }, function () { b.textContent = 'Select it and copy'; });
    setTimeout(function () { b.textContent = 'Copy'; }, 2000);
  }, 'small');
  return b;
}

/* Ready-made settings. The sign-in providers come from their own Asterisk guides, Jio from the bridge in bridge/.
   Every field stays editable and "Manual" fills nothing. None has been tried with a real account from this box. */
var PROVIDERS = [
  { id: '', mark: '+', short: 'Manual', label: 'Manual (type everything yourself)', hint: 'Any other phone company: type in what it gave you.' },
  { id: 'telnyx', mark: 'T', short: 'Telnyx', kind: 'sip', label: 'Telnyx', name: 'Telnyx', host: 'sip.telnyx.com', port: 5060,
    hint: 'In your Telnyx account make a "Credentials" connection, then type its user name and password here.' },
  { id: 'voipms', mark: 'V', short: 'VoIP.ms', kind: 'sip', label: 'VoIP.ms', name: 'VoIP.ms', host: '', port: 5060,
    hint: 'Server: the one you chose in your VoIP.ms account, for example atlanta.voip.ms. User name: your account number.' },
  { id: 'jio', mark: 'J', short: 'Jio', kind: 'bridge', label: 'Jio (through a helper program on this box)', name: 'Jio', host: '127.0.0.1', port: 5070,
    header: 'X-Jio-Caller', listen: 5560,
    hint: 'Works only with the Jio helper program installed on this box. It is not included, and a ready-made box cannot have it added. ' +
      'Using a Jio line this way may be outside Jio\'s terms and may stop working.' }];
/* A provider's badge: our own letter, not the company's logo (those need the company's permission). */
function providerMark(id) {
  var p = PROVIDERS.filter(function (x) { return x.id === id; })[0];
  return el('b', { class: 'mark' + (p.id ? ' mark-' + p.id : ''), 'aria-hidden': 'true', text: p.mark });
}
function lineName(t) {
  var id = t.host === 'sip.telnyx.com' ? 'telnyx' : /\.voip\.ms$/.test(t.host) ? 'voipms' : t.caller_header === 'X-Jio-Caller' ? 'jio' : '';
  return id ? el('div', { class: 'named' }, providerMark(id), el('span', { text: t.name })) : t.name;
}
/* the provider choice; keys: which form fields get the name, the type, the server and the port (and, for a bridge, two more) */
function providerField(keys, extra) {
  var f = { key: 'provider', label: 'Phone company', type: 'select', tiles: true, value: '', options: PROVIDERS.map(function (p) { return [p.id, p.label]; }),
    hint: PROVIDERS[0].hint, fill: function (id, now) {
      var p = PROVIDERS.filter(function (x) { return x.id === id; })[0], set = { _hint: p.hint };
      if (!p.id) return set;
      var ownName = now[keys.name] && !PROVIDERS.some(function (x) { return x.name === now[keys.name]; }) && now[keys.name] !== 'Office line';
      if (!ownName) set[keys.name] = p.name;
      set[keys.host] = p.host;
      set[keys.port] = p.port;
      set[keys.kind] = p.kind;
      if (p.kind === 'bridge' && keys.header) { set[keys.header] = p.header; set[keys.listen] = p.listen; }
      return set;
    } };
  Object.keys(extra || {}).forEach(function (k) { f[k] = extra[k]; });
  return f;
}

/* a choice shown as tiles with badges; the hidden drop-down still holds the value */
function tiles(f, input, hint) {
  var all = PROVIDERS.map(function (p) {
    var b = el('button', { type: 'button', class: 'pick', title: p.label }, providerMark(p.id), el('span', { text: p.short }));
    b.addEventListener('click', function () { input.value = p.id; input.dispatchEvent(new Event('change', { bubbles: true })); });
    return b;
  });
  function show() { all.forEach(function (b, i) { b.setAttribute('aria-pressed', PROVIDERS[i].id === input.value ? 'true' : 'false'); }); }
  input.hidden = true;
  input.addEventListener('change', show);
  show();
  return el('div', { class: 'field' }, el('span', { text: f.label }), el('div', { class: 'picks' }, all), input, hint);
}

/* a form from a list of fields: {key, label, type: text|number|password|select|check|checks, value, options: [[value, label]], hint,
   more: true (kept under "More options"), show: function (values) -> false hides the field} */
function form(fields) {
  var get = {}, set = {}, rules = [], needed = [], main = [], more = [];
  function values() { var o = {}; Object.keys(get).forEach(function (k) { o[k] = get[k](); }); return o; }
  function refresh() { var v = values(); rules.forEach(function (r) { r[0].hidden = !r[1](v); }); }
  fields.forEach(function (f) {
    var input, node, hint = f.hint ? el('small', { text: f.hint }) : null;
    if (f.type === 'check') {
      input = el('input', { type: 'checkbox' }); input.checked = !!f.value;
      get[f.key] = function () { return input.checked; };
      node = el('label', { class: 'field switch' }, input, el('span', { text: f.label }), hint);
    } else if (f.type === 'checks') {
      var boxes = f.options.map(function (o) {
        var b = el('input', { type: 'checkbox', value: o[0] }); b.checked = (f.value || []).indexOf(o[0]) >= 0;
        return b;
      });
      get[f.key] = function () { return boxes.filter(function (b) { return b.checked; }).map(function (b) { return b.value; }); };
      node = el('div', { class: 'field checks' }, el('span', { text: f.label }),
        boxes.length ? boxes.map(function (b, i) { return el('label', null, b, f.options[i][1]); }) : el('em', { class: 'muted', text: 'Add a phone first.' }), el('div', null, hint));
    } else {
      if (f.type === 'select') {
        input = el('select', null, f.options.map(function (o) { return el('option', { value: o[0], text: o[1] }); }));
        input.value = String(f.value === undefined || f.value === null ? f.options[0][0] : f.value);
      } else {
        input = el('input', { type: f.type || 'text', value: f.value === undefined ? '' : f.value, placeholder: f.placeholder || null,
          autocomplete: f.type === 'password' ? 'new-password' : 'off' });
      }
      get[f.key] = function () { return f.type === 'number' ? Number(input.value) : input.value; };
      set[f.key] = input;
      if (f.fill) input.addEventListener('change', function () {      /* one choice fills other fields */
        var to = f.fill(input.value, values());
        Object.keys(to).forEach(function (k) { if (k === '_hint') hint.textContent = to[k]; else if (set[k]) set[k].value = to[k]; });
      });
      node = f.tiles ? tiles(f, input, hint) : el('label', { class: 'field' }, el('span', { text: f.label }), input, hint);
    }
    if (f.show) rules.push([node, f.show]);
    if (f.required) { node.classList.add('req'); needed.push([f.label, node]); }
    (f.more ? more : main).push(node);
  });
  var whole = el('div', { on: { change: refresh } }, main, more.length ? el('details', null, el('summary', { text: 'More options' }), more) : null);
  refresh();
  /* the labels of needed fields that are still empty (hidden ones are not needed); they are marked on the page */
  function missing() {
    return needed.filter(function (n) {
      var input = n[1].querySelector('input,select'), empty = !n[1].hidden && !String(input.value).trim();
      n[1].classList.toggle('bad', empty);
      return empty;
    }).map(function (n) { return n[0]; });
  }
  return { node: whole, values: values, missing: missing };
}

function api(path, body) {
  var opt = { credentials: 'same-origin', headers: {} };
  if (body) {
    opt.method = 'POST';
    opt.headers = { 'Content-Type': 'application/json', 'X-FV-CSRF': (S.me && S.me.csrf) || '' };
    opt.body = JSON.stringify(body);
  }
  return fetch(path, opt).then(function (r) { return r.json(); }, function () { throw new Error('No answer from the box. Is it switched on and are you on the same network?'); })
    .then(function (j) {
      if (!j.ok) { var e = new Error(j.error || 'refused'); e.needCode = j.need_code; throw e; }
      return j;
    });
}
function dialog(id) {
  var d = document.getElementById(id);
  d.returnValue = 'cancel';
  d.showModal();
  return new Promise(function (resolve) { d.addEventListener('close', function () { resolve(d.returnValue === 'ok'); }, { once: true }); });
}
function askCode() {
  var i = document.getElementById('codeinput');
  i.value = '';
  return dialog('codebox').then(function (ok) { return ok ? i.value : null; });
}
/* "are you sure?" in our own words; resolves to true or false */
function sure(question, yes) {
  document.getElementById('confirmtext').textContent = question;
  document.getElementById('confirmyes').textContent = yes || 'Yes';
  return dialog('confirmbox');
}
/* post a change; when the server wants a two-factor code, ask for it and send the change again */
function send(path, body) {
  return api(path, body).catch(function (e) {
    if (!e.needCode) throw e;
    return askCode().then(function (code) {
      if (code === null) throw new Error('Cancelled. Nothing was changed.');
      return api(path, Object.assign({}, body, { code: code }));
    });
  });
}

/* ------------------------------------------------------------ pages and routing */
function page(route, title, adminOnly, render) { S.pages[route] = { route: route, title: title, admin: adminOnly, render: render }; }
function view() { return document.getElementById('view'); }
/* the menu button of the phone layout */
function menu(open) {
  document.getElementById('top').classList.toggle('open', open);
  document.getElementById('menubtn').setAttribute('aria-expanded', open ? 'true' : 'false');
}
function show(route) {
  clearTimeout(S.timer);
  menu(false);
  var admin = S.me.role === 'admin';
  var allowed = function (p) { return p && (admin || !p.admin); };
  var found = allowed(S.pages[route]) ? S.pages[route] : S.pages.dashboard;
  var nav = clear(document.getElementById('nav'));
  MENU.forEach(function (group) {
    var items = group[1].map(function (r) { return S.pages[r]; }).filter(allowed);
    if (!items.length) return;
    if (group[0]) nav.appendChild(el('span', { class: 'group', text: group[0] }));
    items.forEach(function (p) { nav.appendChild(el('a', { href: '#' + p.route, class: p === found ? 'on' : '' }, navIcon(p.route), p.title)); });
  });
  var v = clear(view()), msg = el('div'), body = el('div', { class: 'page' });
  add(v, [el('h1', { text: found.title }), msg, body]);
  document.title = found.title + ' - FusionVoice';
  var ctx = {
    admin: admin, body: body,
    say: function (text, kind) {
      var over = document.querySelector('dialog.editor[open] > .msg');       // a message must not hide behind the editing window
      clear(over || msg).appendChild(note(text, kind));
      if (over) over.parentNode.scrollTop = 0; else window.scrollTo(0, 0);
    },
    reload: function (text) { return found.render(ctx).then(function () { if (text) ctx.say(text, 'ok'); }).catch(function (e) { ctx.say(e.message, 'bad'); }); }
  };
  ctx.reload();
  window.scrollTo(0, 0);
}

/* ------------------------------------------------------------ before the pages: set-up, login, first steps */
function single(title, f, label, submit, extra) {
  document.getElementById('top').hidden = true;
  var msg = el('div'), go = el('button', { type: 'submit', class: 'primary wide', text: label });
  var node = el('form', { class: 'card narrow', on: { submit: function (ev) {
    ev.preventDefault();
    go.disabled = true;
    Promise.resolve(submit(f.values(), function (t) { clear(msg).appendChild(note(t, 'warn')); }))
      .catch(function (e) { clear(msg).appendChild(note(e.message, 'bad')); })
      .then(function () { go.disabled = false; });
  } } }, el('div', { class: 'brand' }, brandLogo()), el('h2', { text: title }), extra || null, msg, f.node, go);
  add(clear(view()), node);
}
function loginPage() {
  var f = form([{ key: 'user', label: 'User name' }, { key: 'password', label: 'Password', type: 'password' },
    { key: 'code', label: 'Six-digit code', hint: 'From the authenticator app on your phone. Leave empty the very first time.' }]);
  single('Log in', f, 'Log in', function (v, ask) {
    return api('/api/login', v).then(function (r) {
      if (r.need_code) { ask('Now type the six-digit code from your authenticator app.'); return null; }
      return start();
    });
  }, intro('Forgot your password? Another administrator can reset it. A ready-made box can also be erased from its own screen and keyboard.'));
}
function setupPage(token) {
  var f = form([{ key: 'user', label: 'Choose a user name', value: 'admin' },
    { key: 'password', label: 'Choose a password', type: 'password', hint: 'At least 12 characters. Three or four unrelated words work well.' },
    { key: 'again', label: 'The same password again', type: 'password' }]);
  single('Create the administrator', f, 'Create', function (v) {
    if (v.password !== v.again) throw new Error('The two passwords are not the same.');
    return api('/api/setup', { token: token, user: v.user, password: v.password }).then(function () {
      history.replaceState(null, '', location.pathname);
      S.firstRun = true;            // after two-factor, the set-up wizard opens by itself
      return start();
    });
  }, intro('Welcome. This first account manages the whole phone system. Step 1 of 2.'));
}
function passwordPage() {
  var f = form([{ key: 'old', label: 'Current password', type: 'password' }, { key: 'new', label: 'New password', type: 'password', hint: 'at least 12 characters' }]);
  single('Choose your own password', f, 'Save', function (v) { return api('/api/account/password', v).then(start); });
}
/* shows the QR code and asks for the first code; used at the first login and on the account page */
function totpSteps(secret, done) {
  var uri = 'otpauth://totp/FusionVoice:' + encodeURIComponent(S.me.user) + '?secret=' + secret + '&issuer=FusionVoice';
  var f = form([{ key: 'code', label: 'Code shown by the app' }]);
  var head = el('div', null,
    el('ol', null, el('li', { text: 'Install an authenticator app on your phone (any app that shows six-digit codes).' }),
      el('li', { text: 'In that app choose "add", then scan this picture.' }), el('li', { text: 'Type the six digits it shows below.' })),
    el('div', { class: 'qr' }, window.CQQR.svg(uri, 200)),
    el('details', null, el('summary', { text: 'I cannot scan the picture' }), intro('Type this key into the app instead:'), el('p', { class: 'mono secret', text: secret })));
  return { form: f, head: head, confirm: function () { return api('/api/account/totp-confirm', f.values()).then(done); } };
}
function totpPage() {
  return api('/api/account/totp-begin', {}).then(function (r) {
    var t = totpSteps(r.secret, start);
    single('Protect your account', t.form, 'Confirm', t.confirm, t.head);
  });
}

function start() {
  return api('/api/me').then(function (me) {
    S.me = me;
    var setup = /^#setup=([A-Za-z0-9_-]+)$/.exec(location.hash);
    if (!me.user) {
      document.getElementById('top').hidden = true;
      if (setup && me.first_run) return setupPage(setup[1]);
      if (me.first_run) return add(clear(view()), card('Not set up yet',
        el('p', { text: 'Ready-made box: its screen shows a one-time set-up link. No screen? Put an empty file named fusionvoice-setup.txt on a USB stick, ' +
          'plug it into the box for a minute, and read the link from that file on your computer.' }),
        el('p', { text: 'Installed it yourself: run this on the box to get a link:' }), el('p', { class: 'mono', text: 'sudo fusionvoice setup-link' })));
      return loginPage();
    }
    if (me.todo === 'password') return passwordPage();
    if (me.todo === 'two_factor') return totpPage();
    document.getElementById('top').hidden = false;
    add(clear(document.getElementById('brandmark')), brandLogo());
    var tbtn = button('Theme: ' + S.theme, function () {
      var order = ['auto', 'light', 'dark'];
      applyTheme(order[(order.indexOf(S.theme) + 1) % 3]);
      tbtn.textContent = 'Theme: ' + S.theme;
    }, 'small');
    add(clear(document.getElementById('who')), [
      el('span', { class: 'userpill' }, el('span', { class: 'userdot' }), me.user),
      el('div', { class: 'row' }, tbtn, button('Log out', function () {
        api('/api/logout', {}).then(function () { location.hash = ''; return start(); });
      }, 'small'))]);
    if (S.firstRun) { S.firstRun = false; history.replaceState(null, '', '#wizard'); }
    show(location.hash.slice(1));
    return null;
  });
}
window.addEventListener('hashchange', function () { if (S.me && S.me.user && !S.me.todo) show(location.hash.slice(1)); });
window.addEventListener('DOMContentLoaded', function () {
  document.getElementById('menubtn').addEventListener('click', function () { menu(!document.getElementById('top').classList.contains('open')); });
  document.getElementById('nav').addEventListener('click', function (ev) { if (ev.target.closest('a')) menu(false); }); start().catch(function (e) { add(clear(view()), note(e.message, 'bad')); }); });
