'use strict';
/* FusionVoice web page: incoming and outgoing rules, office hours, outside lines, history, and the administration pages. */
function when(utc) { return utc ? new Date(utc.replace(' ', 'T') + 'Z').toLocaleString() : ''; }
function secs(n) { return Math.floor(n / 60) + ':' + ('0' + (n % 60)).slice(-2); }

/* one page for both rule lists: they are tried from the top, the first match wins */
function rulePage(kind, ctx, c, spec) {
  var b = clear(ctx.body), box = el('div'), list = c[kind], ids = list.map(function (r) { return r.id; });
  function edit(rule) {
    editor(ctx, box, rule ? 'Change the rule' : 'New rule', form(spec.fields(rule || {})), function (v) {
      v.id = rule ? rule.id : slug(v.name, ids);
      var out = spec.clean(v);
      if (typeof out === 'string') return ctx.say(out, 'warn');
      return op(ctx, { op: kind + '.save', rule: out });
    });
  }
  function move(i, d) {
    var order = ids.slice(), x = order[i];
    order[i] = order[i + d]; order[i + d] = x;
    op(ctx, { op: kind + '.order', ids: order });
  }
  var rows = list.map(function (r, i) {
    var actions = ctx.admin ? el('div', { class: 'row' },
      i > 0 ? button('Move up', function () { move(i, -1); }) : null, i < list.length - 1 ? button('Move down', function () { move(i, 1); }) : null,
      button('Edit', function () { edit(r); }),
      button('Delete', function () { ask(ctx, 'Delete the rule "' + r.name + '"?', 'Delete', { op: kind + '.delete', id: r.id }); }, 'danger')) : '';
    return [String(i + 1), el('div', null, r.name, r.enabled ? null : [' ', badge('switched off')])].concat(spec.cells(r)).concat([actions]);
  });
  add(b, [card(spec.title, intro(spec.help), table(['Order', 'Rule'].concat(spec.heads).concat(['']), rows, spec.empty),
    ctx.admin ? el('div', { class: 'row' }, button('Add a rule', function () { edit(null); }, 'primary')) : null), box]);
}

page('inbound', 'Incoming calls', false, function (ctx) {
  return api('/api/config').then(function (c) {
    var trunkName = {}; c.trunks.forEach(function (t) { trunkName[t.id] = t.name; });
    var phones = function (v) { return v.to === ''; };
    rulePage('inbound', ctx, c, {
      title: 'Who rings when a call comes in', empty: 'No rule yet, so calls from outside ring nobody. Add one rule for "everyone".',
      help: 'The rules are checked from the top; the first one that fits the call is used.',
      heads: ['Line', 'Callers', 'Goes to', 'If no answer'],
      cells: function (r) {
        return [trunkName[r.trunk] || 'any', r.callers.join(', ') || 'everyone',
          el('div', null, r.to ? destName(c, r.to) : (r.ring.map(function (x) { return phoneName(c, x); }).join(', ') || 'nobody'),
            r.record ? [' ', badge('recorded', 'warn')] : null),
          r.to ? '-' : 'after ' + (r.seconds || c.settings.ring_seconds) + ' s: ' + destName(c, r.no_answer)];
      },
      fields: function (r) {
        return [{ key: 'name', label: 'Name', value: r.name, placeholder: 'for example: Everyone' },
          { key: 'to', label: 'Send the call to', type: 'select', value: r.to || '', options: [['', 'the phones I tick below']].concat(destinations(c)) },
          { key: 'ring', label: 'Ring these phones (all together)', type: 'checks', value: r.ring || [], options: c.extensions.map(function (e) { return [e.ext, e.ext + ' ' + e.name]; }), show: phones },
          { key: 'seconds', label: 'How long to ring', type: 'select', value: r.seconds || '', options: [['', 'the usual time']].concat([10, 15, 20, 30, 45, 60].map(function (n) { return [n, n + ' seconds']; })), show: phones },
          { key: 'no_answer', label: 'If nobody answers', type: 'select', value: r.no_answer || 'hangup', options: destinations(c), show: phones },
          { key: 'callers', label: 'Only for these callers', value: (r.callers || []).join(', '), hint: 'Phone numbers separated by commas. Leave empty for every caller.', more: true },
          { key: 'trunk', label: 'Only calls on this line', type: 'select', value: r.trunk || '', options: [['', 'any line']].concat(c.trunks.map(function (t) { return [t.id, t.name]; })), more: true },
          { key: 'record', label: 'Record these calls (asks for your six-digit code)', type: 'check', value: !!r.record, more: true },
          { key: 'enabled', label: 'This rule is switched on', type: 'check', value: r.enabled !== false, more: true }];
      },
      clean: function (v) {
        if (v.to === '' && !v.ring.length) return 'Tick at least one phone, or choose where to send the call.';
        v.seconds = v.seconds ? Number(v.seconds) : null;
        return v;
      }
    });
  });
});

/* ready-made choices, so that nobody has to write a dial pattern */
var NUMBERS = [['', 'choose...', ''], ['in-mobile', 'Indian mobile numbers (10 digits, starting 6 to 9)', '_[6-9]XXXXXXXXX'],
  ['nanp', 'US and Canada numbers (10 digits)', '_NXXNXXXXXX'], ['plus', 'International numbers that start with +', '_+X.'],
  ['long', 'Any number of 8 digits or more', '_XXXXXXX.'], ['nine', 'Numbers dialled after a 9 (the 9 is removed)', '_9X.'],
  ['one', 'One particular number', ''], ['custom', 'My own dial pattern (advanced)', '']];
function presetOf(pattern) {
  if (!pattern) return '';
  var hit = NUMBERS.filter(function (p) { return p[2] === pattern; })[0];
  return hit ? hit[0] : (/^[0-9+]+$/.test(pattern) ? 'one' : 'custom');
}
function numbersText(pattern) {
  var p = presetOf(pattern);
  if (p === 'one') return 'the number ' + pattern;
  if (p === 'custom') return 'pattern ' + pattern;
  return NUMBERS.filter(function (x) { return x[0] === p; })[0][1];
}

page('outbound', 'Outgoing calls', false, function (ctx) {
  return api('/api/config').then(function (c) {
    var trunkName = {}; c.trunks.forEach(function (t) { trunkName[t.id] = t.name; });
    rulePage('outbound', ctx, c, {
      title: 'Calling outside numbers', empty: 'No rule yet, so nobody can call outside.',
      help: 'Each rule allows a kind of number and says which outside line to use. Outside calls can cost money, so allow only what you need.',
      heads: ['Numbers', 'Sent as', 'Line'],
      cells: function (r) {
        return [el('div', null, numbersText(r.pattern), r.record ? [' ', badge('recorded', 'warn')] : null),
          (r.prepend ? r.prepend + ' + ' : '') + (r.strip ? 'number without the first ' + r.strip : 'as dialled'), trunkName[r.trunk] || r.trunk];
      },
      fields: function (r) {
        var preset = presetOf(r.pattern);
        return [{ key: 'name', label: 'Name', value: r.name, placeholder: 'for example: Mobiles' },
          { key: 'preset', label: 'Which numbers?', type: 'select', value: preset, options: NUMBERS.map(function (p) { return [p[0], p[1]]; }) },
          { key: 'single', label: 'The number', value: preset === 'one' ? r.pattern : '', show: function (v) { return v.preset === 'one'; } },
          { key: 'pattern', label: 'Number pattern', value: r.pattern || '_', hint: 'Starts with _. X means any digit, N 2 to 9, Z 1 to 9, and a dot means "and more digits".', show: function (v) { return v.preset === 'custom'; } },
          { key: 'trunk', label: 'Use this line', type: 'select', value: r.trunk, options: c.trunks.length ? c.trunks.map(function (t) { return [t.id, t.name]; }) : [['', 'add an outside line first']] },
          { key: 'strip', label: 'Remove this many digits from the front', type: 'number', value: r.strip || 0, more: true },
          { key: 'prepend', label: 'Then add these digits at the front', value: r.prepend || '', hint: 'For example 0, only if your phone company asks for it.', more: true },
          { key: 'record', label: 'Record these calls', type: 'check', value: !!r.record, more: true },
          { key: 'enabled', label: 'This rule is switched on', type: 'check', value: r.enabled !== false, more: true }];
      },
      clean: function (v) {
        if (!v.preset) return 'Choose which numbers this rule is for.';
        var fixed = NUMBERS.filter(function (p) { return p[0] === v.preset; })[0][2];
        v.pattern = v.preset === 'one' ? v.single.replace(/[\s()-]/g, '') : (v.preset === 'custom' ? v.pattern : fixed);
        if (v.preset === 'nine' && !v.strip) v.strip = 1;
        delete v.preset; delete v.single;
        return v;
      }
    });
  });
});

var WEEK = [['mon', 'Mon'], ['tue', 'Tue'], ['wed', 'Wed'], ['thu', 'Thu'], ['fri', 'Fri'], ['sat', 'Sat'], ['sun', 'Sun']];
page('hours', 'Office hours', false, function (ctx) {
  return api('/api/config').then(function (c) {
    var b = clear(ctx.body), box = el('div'), ids = c.schedules.map(function (t) { return t.id; });
    function periodFields(n, p, extra) {
      p = p || {};
      return [{ key: 'days' + n, label: n === 1 ? 'Open on' : 'Also open on', type: 'checks', value: p.days || [], options: WEEK, more: extra },
        { key: 'start' + n, label: 'from', type: 'time', value: p.start || (n === 1 ? '09:00' : ''), more: extra },
        { key: 'end' + n, label: 'until', type: 'time', value: p.end || (n === 1 ? '17:00' : ''), more: extra }];
    }
    function edit(t) {
      var p = t ? t.periods : [{ days: ['mon', 'tue', 'wed', 'thu', 'fri'], start: '09:00', end: '17:00' }];
      var skip = t ? 'time:' + t.id : '';
      var fields = [{ key: 'name', label: 'Name', value: t ? t.name : 'Office hours' }].concat(periodFields(1, p[0]), [
        { key: 'open', label: 'When open, the call goes to', type: 'select', value: t ? t.open : 'hangup', options: destinations(c, skip) },
        { key: 'closed', label: 'When closed, the call goes to', type: 'select', value: t ? t.closed : 'hangup', options: destinations(c, skip) },
        { key: 'holidays', label: 'Closed on these dates', value: t ? t.holidays.join(', ') : '', hint: 'Holidays as YYYY-MM-DD, separated by commas.' }],
        periodFields(2, p[1], true), periodFields(3, p[2], true));
      editor(ctx, box, t ? 'Change office hours' : 'New office hours', form(fields), function (v) {
        var periods = [1, 2, 3].filter(function (n) { return v['days' + n].length; }).map(function (n) { return { days: v['days' + n], start: v['start' + n], end: v['end' + n] }; });
        return op(ctx, { op: 'schedule.save', schedule: { id: t ? t.id : slug(v.name, ids), name: v.name, periods: periods, holidays: v.holidays, open: v.open, closed: v.closed } });
      });
    }
    var rows = c.schedules.map(function (t) {
      var times = t.periods.map(function (p) {
        return el('div', { text: WEEK.filter(function (d) { return p.days.indexOf(d[0]) >= 0; }).map(function (d) { return d[1]; }).join(' ') + ' ' + p.start + '-' + p.end });
      });
      return [t.name, el('div', null, times), destName(c, t.open), destName(c, t.closed), ctx.admin ? el('div', { class: 'row' }, button('Edit', function () { edit(t); }),
        button('Delete', function () { ask(ctx, 'Delete "' + t.name + '"?', 'Delete', { op: 'schedule.delete', id: t.id }); }, 'danger')) : ''];
    });
    add(b, [card('Office hours', intro('Send calls one way while you are open and another way when you are closed. Then choose these hours in an incoming rule.'),
      table(['Name', 'Open', 'When open', 'When closed', ''], rows, 'No office hours yet. Skip this if calls should always ring the same way.'),
      ctx.admin ? el('div', { class: 'row' }, button('Add office hours', function () { edit(null); }, 'primary')) : null), box]);
  });
});

var IVR_KEYS = ['1', '2', '3', '4', '5', '6', '7', '8', '9', '0', '*', '#'];
page('ivrs', 'Voice menus', false, function (ctx) {
  return api('/api/config').then(function (c) {
    var b = clear(ctx.body), box = el('div'), ivrs = c.ivrs || [], ids = ivrs.map(function (m) { return m.id; });
    function edit(m) {
      var skip = m ? 'ivr:' + m.id : '', dests = destinations(c, skip), rowsBox = el('div'), rows = [];
      function addRow(ch) {
        ch = ch || {};
        var used = {}; rows.forEach(function (r) { used[r.key.value] = true; });
        var free = IVR_KEYS.filter(function (k) { return !used[k]; })[0] || '1';
        var kSel = el('select', { 'aria-label': 'Key' }, IVR_KEYS.map(function (k) { return el('option', { value: k, text: 'Press ' + k }); }));
        kSel.value = ch.key || free;
        var lab = el('input', { type: 'text', value: ch.label || '', placeholder: 'for example: Sales' });
        var to = el('select', { 'aria-label': 'Destination' }, dests.map(function (d) { return el('option', { value: d[0], text: d[1] }); }));
        to.value = ch.to || 'hangup';
        var rowEl = el('div', { class: 'row ivr-row' }), entry = { key: kSel, label: lab, to: to, el: rowEl };
        add(rowEl, [kSel, lab, to, button('Remove', function () { rows = rows.filter(function (x) { return x !== entry; }); rowEl.remove(); })]);
        rows.push(entry);
        rowsBox.appendChild(rowEl);
      }
      (m && m.choices.length ? m.choices : [{ key: '1', label: 'Reception', to: dests[0][0] }]).forEach(addRow);
      var choicesBlock = el('div', { class: 'field' }, el('span', { text: 'Menu choices' }), rowsBox,
        el('div', { class: 'row' }, button('Add choice', function () { if (rows.length < IVR_KEYS.length) addRow(); })));
      var gOpts = [['', 'Built-in chime']];
      if (m && m.greeting === 'custom') gOpts.push(['custom', 'Uploaded greeting']);
      var f = form([{ key: 'name', label: 'Name', value: m ? m.name : '', placeholder: 'for example: Main menu' },
        { key: 'greeting', label: 'Greeting', type: 'select', value: m && m.greeting === 'custom' ? 'custom' : '', options: gOpts,
          hint: 'To use your own spoken greeting, save the menu first, then click Greeting.' },
        { key: 'timeout', label: 'How long to wait for a key press', type: 'select', value: m ? m.timeout : 8, options: [3, 5, 8, 10, 15, 20, 30].map(function (n) { return [n, n + ' seconds']; }), more: true },
        { key: 'retries', label: 'Times to repeat the greeting', type: 'select', value: m ? m.retries : 2, options: [0, 1, 2, 3].map(function (n) { return [n, n === 0 ? 'do not repeat' : n + (n === 1 ? ' time' : ' times')]; }), more: true },
        { key: 'direct_dial', label: 'Callers may also dial a phone number (4 digits) directly', type: 'check', value: m ? !!m.direct_dial : false, more: true },
        { key: 'invalid', label: 'If wrong key pressed', type: 'select', value: m ? m.invalid : 'hangup', options: dests, more: true },
        { key: 'timeout_to', label: 'If nothing pressed', type: 'select', value: m ? m.timeout_to : 'hangup', options: dests, more: true }]);
      var go = button('Save', function () {
        var v = f.values();
        var ch = rows.map(function (r) { return { key: r.key.value, label: r.label.value, to: r.to.value }; });
        go.disabled = true;
        Promise.resolve(op(ctx, { op: 'ivr.save', ivr: { id: m ? m.id : slug(v.name, ids), name: v.name, greeting: v.greeting,
          timeout: Number(v.timeout), retries: Number(v.retries), direct_dial: v.direct_dial, choices: ch, invalid: v.invalid, timeout_to: v.timeout_to } }))
          .then(function () { go.disabled = false; });
      }, 'primary');
      f.node.insertBefore(choicesBlock, f.node.lastChild);
      modal(box, card(m ? 'Change menu' : 'New menu', f.node,
        el('div', { class: 'row' }, go, button('Cancel', function () { clear(box); }))));
    }
    function uploadGreeting(m) {
      var file = el('input', { type: 'file', accept: '.wav,audio/wav' }), sound = el('div');
      if (m.greeting === 'custom') add(sound, [intro('Current uploaded greeting:'), el('audio', { controls: true, src: '/api/ivr/sound?id=' + encodeURIComponent(m.id) })]);
      var up = button('Upload greeting', function () {
        var f = file.files[0];
        if (!f) return ctx.say('Choose a .wav file first.', 'warn');
        up.disabled = true;
        fetch('/api/ivr/sound?id=' + encodeURIComponent(m.id), { method: 'POST', credentials: 'same-origin', body: f,
          headers: { 'Content-Type': 'application/octet-stream', 'X-FV-CSRF': S.me.csrf } })
          .then(function (r) { return r.json(); }).then(function (j) {
            if (!j.ok) throw new Error(j.error || 'refused');
            return ctx.reload('Greeting uploaded for "' + m.name + '".');
          }).catch(function (e) { up.disabled = false; ctx.say(e.message, 'bad'); });
      }, 'primary');
      modal(box, card('Greeting for ' + m.name, intro('Upload a .wav recording (up to 5 MB, 2 minutes max).'), sound,
        el('label', { class: 'field' }, el('span', { text: 'WAV file' }), file),
        el('div', { class: 'row' }, up, button('Cancel', function () { clear(box); }))));
    }
    var rows = ivrs.map(function (m) {
      var ch = m.choices.map(function (x) { return el('div', { text: 'Press ' + x.key + ': ' + x.label + ' → ' + destName(c, x.to) }); });
      var gr = m.greeting === 'custom' ? badge('custom recording', 'ok') : badge('built-in chime');
      return [m.name, gr, ch.length ? el('div', null, ch) : el('span', { class: 'muted', text: 'none' }),
        ctx.admin ? el('div', { class: 'row' }, button('Edit', function () { edit(m); }), button('Greeting', function () { uploadGreeting(m); }),
          button('Delete', function () { ask(ctx, 'Delete the menu "' + m.name + '"?', 'Delete', { op: 'ivr.delete', id: m.id }); }, 'danger')) : ''];
    });
    add(b, [card('Voice menus', intro('Callers hear a greeting and press a key, such as 1 for sales. To use a menu, choose it under Incoming calls or Office hours.'),
      table(['Name', 'Greeting', 'Choices', ''], rows, 'No menu yet. Add one if callers should press a key to reach the right person or group.'),
      ctx.admin ? el('div', { class: 'row' }, button('Add a menu', function () { edit(null); }, 'primary')) : null), box]);
  });
});

page('trunks', 'Outside lines', true, function (ctx) {
  return api('/api/config').then(function (c) {
    var b = clear(ctx.body), box = el('div'), ids = c.trunks.map(function (t) { return t.id; });
    function edit(t) {
      var sip = function (v) { return v.kind === 'sip'; };
      var f = form((t ? [] : [providerField({ name: 'name', kind: 'kind', host: 'host', port: 'port', header: 'caller_header', listen: 'listen_port' })]).concat([
        { key: 'name', label: 'Name', required: true, value: t ? t.name : '', placeholder: 'for example: Office line' },
        { key: 'kind', label: 'How it connects', type: 'select', value: t ? t.kind : 'sip', options: [['sip', 'Phone company (user name and password)'], ['bridge', 'Helper program on this box (advanced)']] },
        { key: 'host', label: 'Server', required: true, value: t ? t.host : '', hint: 'Your phone company tells you this, for example sip.example.com. Helper program: 127.0.0.1' },
        { key: 'username', label: 'User name', required: true, value: t ? t.username : '', show: sip },
        { key: 'secret', label: 'Password', required: !(t && t.has_secret), type: 'password', hint: t && t.has_secret ? 'Leave empty to keep the saved one (only for the same server).' : '', show: sip },
        { key: 'port', label: 'Port', type: 'number', value: t ? t.port : 5060, more: true },
        { key: 'register', label: 'Log in to the phone company (most need this)', type: 'check', value: t ? t.register : true, more: true, show: sip },
        { key: 'tls', label: 'Encrypted connection (TLS), if your phone company offers it', type: 'check', value: t ? t.tls : false, more: true, show: sip,
          hint: 'The port is then usually 5061. The company certificate is checked.' },
        { key: 'caller_header', label: 'Where the helper program puts the caller number', value: t ? t.caller_header : '', more: true, show: function (v) { return v.kind === 'bridge'; } },
        { key: 'listen_port', label: 'Second port the helper program calls on (0 = none)', type: 'number', value: t ? t.listen_port || 0 : 0, more: true,
          show: function (v) { return v.kind === 'bridge'; } },
        { key: 'enabled', label: 'This line is switched on', type: 'check', value: t ? t.enabled : true, more: true }]));
      editor(ctx, box, t ? 'Change the line' : 'New line', f, function (v) {
        delete v.provider;
        v.id = t ? t.id : slug(v.name, ids);
        return op(ctx, { op: 'trunk.save', trunk: v });
      });
    }
    var rows = c.trunks.map(function (t) {
      return [lineName(t), t.kind === 'sip' ? 'phone company' : 'helper program', t.host + ':' + t.port, t.enabled ? 'on' : 'off', el('div', { class: 'row' }, button('Edit', function () { edit(t); }),
        button('Delete', function () { ask(ctx, 'Delete the line "' + t.name + '"?', 'Delete', { op: 'trunk.delete', id: t.id }); }, 'danger'))];
    });
    add(b, [card('Lines to the outside world', intro('An outside line lets you call ordinary phone numbers and be called. Your phone company gives you the server, user name and password.'),
      table(['Name', 'Type', 'Server', 'State', ''], rows, 'No outside line yet.'),
      el('div', { class: 'row' }, button('Add a line', function () { edit(null); }, 'primary'))), box]);
  });
});

page('voicemail', 'Voicemail', true, function (ctx) {
  return Promise.all([api('/api/voicemail'), api('/api/config')]).then(function (x) {
    var b = clear(ctx.body), c = x[1];
    var rows = x[0].messages.map(function (m) {
      var which = 'box=' + encodeURIComponent(m.box) + '&folder=' + encodeURIComponent(m.folder) + '&msg=' + encodeURIComponent(m.msg) + '&time=' + m.time;
      var sound = el('span'), player = el('div', { class: 'row' });
      add(player, [sound, button('Play', function () {
        add(clear(sound), el('audio', { controls: true, autoplay: true, src: '/api/voicemail/audio?' + which }));
      }), button('Delete', function () {
        ask(ctx, 'Delete this message for ' + phoneName(c, m.box) + '? It cannot be brought back.', 'Delete',
          { op: 'voicemail.delete', box: m.box, folder: m.folder, msg: m.msg, time: m.time });
      }, 'danger')]);
      return [new Date(m.time * 1000).toLocaleString(), phoneName(c, m.box), m.from || 'hidden number', secs(m.seconds),
        m.new ? badge('new', 'warn') : badge('heard'), player];
    });
    add(b, card('Messages', intro('Messages left for your phones. Each person can also dial *97 on their phone. Playing and deleting here is written to the activity log.'),
      table(['When', 'For', 'From', 'Length', 'State', ''], rows,
        c.extensions.some(function (e) { return e.voicemail; }) ? 'No message.' : 'Voicemail is not switched on for any phone. Switch it on under Phones, Edit.')));
  });
});

var REC_KINDS = { in: 'From outside', out: 'To outside', int: 'Between phones', conf: 'Conference' };
page('recordings', 'Recordings', true, function (ctx) {
  return Promise.all([api('/api/recordings'), api('/api/config')]).then(function (x) {
    var b = clear(ctx.body), c = x[1], all = x[0].recordings || [];
    var q = el('input', { type: 'search', placeholder: 'Search number or name...', 'aria-label': 'Filter recordings' }), box = el('div');
    function draw() {
      var needle = q.value.trim().toLowerCase();
      var shown = all.filter(function (r) {
        return !needle || (r.from + ' ' + r.to + ' ' + phoneName(c, r.from) + ' ' + phoneName(c, r.to)).toLowerCase().indexOf(needle) >= 0;
      });
      var rows = shown.map(function (r) {
        var url = '/api/recordings/audio?file=' + encodeURIComponent(r.file);
        var sound = el('span'), player = el('div', { class: 'row' });
        add(player, [sound, button('Play', function () {
          add(clear(sound), el('audio', { controls: true, autoplay: true, src: url }));
        }), el('a', { class: 'button', href: url + '&download=1', download: r.file, text: 'Download' }),
        button('Delete', function () {
          ask(ctx, 'Delete this call recording? It cannot be brought back.', 'Delete', { op: 'recordings.delete', file: r.file });
        }, 'danger')]);
        return [new Date(r.time * 1000).toLocaleString(), REC_KINDS[r.kind] || r.kind, r.from ? phoneName(c, r.from) : 'hidden',
          phoneName(c, r.to), secs(r.seconds), Math.max(1, Math.round(r.bytes / 1024)) + ' KB', player];
      });
      add(clear(box), table(['When', 'Kind', 'From', 'To', 'Length', 'Size', ''], rows,
        all.length ? 'No matching recording.' : 'No recording yet. Switch "Record calls" on under Phones, Incoming calls, or Outgoing calls.'));
    }
    q.addEventListener('input', draw);
    draw();
    add(b, card('Call recordings', intro('Recorded answered calls. Playing, downloading and deleting are written to the activity log.'),
      el('div', { class: 'filterbar' }, q), box));
  });
});

var KINDS = { incoming: 'From outside', outgoing: 'To outside', internal: 'Between phones' };
var RESULTS = { answered: 'Answered', 'no answer': 'Missed', busy: 'Busy', failed: 'Did not connect', congestion: 'Did not connect', voicemail: 'Left a message' };
page('calls', 'Call history', false, function (ctx) {
  return Promise.all([api('/api/active'), api('/api/calls?limit=100'), api('/api/config')]).then(function (x) {
    var b = clear(ctx.body), c = x[2], all = x[1].calls || [];
    add(b, card('Now', table(['State', 'Between', 'Time'], x[0].calls.map(function (call) {
      var who = call.channels.map(function (ch) { return phoneName(c, ch.channel.replace(/-[0-9a-f]+$/, '').replace('PJSIP/', '')); }).join(' and ');
      return [badge(call.state === 'Up' ? 'talking' : 'ringing', call.state === 'Up' ? 'ok' : 'warn'), who, secs(call.seconds)];
    }), 'Nobody is on the phone.')));
    var q = el('input', { type: 'search', placeholder: 'Search number or name...', 'aria-label': 'Filter calls' });
    var k = el('select', { 'aria-label': 'Call kind' }, [['', 'All calls'], ['incoming', 'From outside'], ['outgoing', 'To outside'], ['internal', 'Between phones']].map(function (o) {
      return el('option', { value: o[0], text: o[1] });
    }));
    var box = el('div');
    function draw() {
      var needle = q.value.trim().toLowerCase(), kind = k.value;
      var shown = all.filter(function (r) {
        if (kind && r.kind !== kind) return false;
        if (!needle) return true;
        return (r.from + ' ' + r.to + ' ' + phoneName(c, r.from) + ' ' + phoneName(c, r.to)).toLowerCase().indexOf(needle) >= 0;
      });
      add(clear(box), table(['When', 'Kind', 'From', 'To', 'Talked', 'Result'], shown.map(function (r) {
        var result = r.result.toLowerCase();
        return [when(r.start_utc), KINDS[r.kind] || r.kind, r.from ? phoneName(c, r.from) : 'hidden number', r.to === 's' ? '-' : phoneName(c, r.to), secs(r.talk),
          badge(RESULTS[result] || result, result === 'answered' ? 'ok' : 'warn')];
      }), all.length ? 'No matching calls.' : 'No call yet.'));
    }
    q.addEventListener('input', draw); k.addEventListener('change', draw);
    draw();
    add(b, card('History', el('div', { class: 'filterbar' }, q, k), box));
  });
});

page('log', 'Activity and logs', true, function (ctx) {
  return Promise.all([api('/api/log?lines=120'), api('/api/audit')]).then(function (x) {
    ctx.body.classList.add('split');
    var b = clear(ctx.body), rows = x[1].rows || [], q = el('input', { type: 'search', placeholder: 'Filter activity...', 'aria-label': 'Filter activity' }), box = el('div');
    function draw() {
      var needle = q.value.trim().toLowerCase();
      var shown = rows.filter(function (r) { return !needle || (r.user + ' ' + r.ip + ' ' + r.what).toLowerCase().indexOf(needle) >= 0; });
      add(clear(box), table(['When', 'Who', 'What'], shown.map(function (r) {
        return [new Date(r.ts * 1000).toLocaleString(), r.user + ' (' + r.ip + ')', r.what];
      }), 'No matching activity.', window.innerWidth < 640 ? 4 : Math.max(4, Math.min(8, Math.floor((window.innerHeight - 620) / 33)))));
    }
    q.addEventListener('input', draw);
    draw();
    add(b, card('Changes and logins', el('div', { class: 'filterbar' }, q), box));
    add(b, card('Technical log (passwords hidden)', intro('Only needed when someone helps you find a fault.'), el('pre', { text: x[0].lines.join('\n') || 'Empty.' })));
  });
});

function updateCard(ctx, u) {
  var busy = u.state === 'installing', parts = [intro('Installed version: ' + (u.current || 'unknown') +
    (u.asterisk ? ' · Phone software: Asterisk ' + u.asterisk : '') +
    (u.os ? ' · System: ' + u.os + (u.kernel ? ' (' + u.kernel + ')' : '') : '') + '.')];
  if (u.reboot_required) {
    parts.push(note('An update is installed. Restart the box to finish it.', 'warn'));
  }
  var ask1 = function (body) {
    return send('/api/op', body).then(function () {
      ctx.say('Asked. The result appears here in a moment. During an installation the page and the phones are away for a few minutes.', 'ok');
      S.timer = setTimeout(function () { ctx.reload(); }, 6000);
    }).catch(function (e) { ctx.say(e.message, 'bad'); });
  };
  if (!u.configured) {
    parts.push(intro('This box does not check for updates online yet. You can still install an update file (.fvfw) below.'));
  } else {
    if (u.message) parts.push(note(u.message, u.state === 'failed' ? 'bad' : (u.state === 'available' || busy ? 'warn' : '')));
    if (u.notes && u.available) parts.push(intro('What is new: ' + u.notes));
    parts.push(el('div', { class: 'row' }, button('Check for updates', function () { ask1({ op: 'update.check' }); }),
      u.available && !busy ? button('Install version ' + u.available, function () {
        sure('Install version ' + u.available + ' now? The phones do not work for a few minutes.', 'Install').then(function (ok) { if (ok) ask1({ op: 'update.install' }); });
      }, 'primary') : null));
    parts.push(intro(u.auto ? 'Online updates are also installed by themselves at night.' : 'Online updates are installed only when you press Install.'));
  }
  var src = form([{ key: 'url', label: 'Where to get updates', value: u.url || '', placeholder: 'https://...',
    hint: 'The web address your supplier gave you. Leave empty for no online updates.' },
    { key: 'auto', label: 'Install updates by itself at night', type: 'check', value: !!u.auto }]);
  parts.push(el('details', null, el('summary', { text: 'Automatic updates' }), src.node, el('div', { class: 'row' },
    button('Save update settings', function () { var v = src.values(); ask1({ op: 'update.source', url: v.url.trim(), auto: v.auto }); }))));
  if (u.previous && u.previous !== u.current && !busy) {
    parts.push(el('div', { class: 'row' }, button('Go back to version ' + u.previous, function () {
      sure('Go back to version ' + u.previous + '? Your settings stay, but ones that only the newer version has are lost. Download a backup first. ' +
        'Phones stop working for a few minutes.', 'Go back').then(function (ok) { if (ok) ask1({ op: 'update.previous' }); });
    })));
  }
  var older = el('input', { type: 'checkbox' });
  var fwFile = el('input', { type: 'file', accept: '.fvfw' });
  var fwBtn = button('Upload and install', function () {
    var f = fwFile.files[0];
    if (!f) return ctx.say('Choose an update file (.fvfw) first.', 'warn');
    sure('Install this update file? Only genuine FusionVoice files are accepted. Phones stop working for a few minutes.', 'Install').then(function (ok) {
      if (!ok) return null;
      return askCode().then(function (code) {
        if (code === null) throw new Error('Cancelled. Nothing was changed.');
        fwBtn.disabled = true;
        ctx.say('Uploading...', 'warn');
        return fetch('/api/update/upload', { method: 'POST', credentials: 'same-origin', body: f,
          headers: { 'Content-Type': 'application/octet-stream', 'X-FV-CSRF': S.me.csrf, 'X-FV-Code': code, 'X-FV-Older': older.checked ? '1' : '' } })
          .then(function (r) { return r.json(); }).then(function (j) {
            if (!j.ok) throw new Error(j.error || 'refused');
            ctx.say('Uploaded. Checking and installing now; the result appears here in a moment.', 'ok');
            S.timer = setTimeout(function () { ctx.reload(); }, 6000);
          });
      }).catch(function (e) { fwBtn.disabled = false; ctx.say(e.message, 'bad'); });
    });
  });
  parts.push(el('details', null, el('summary', { text: 'Install an update file, or restart the box' }),
    intro('Install an update file (.fvfw) from your supplier, get security fixes for the system, or restart the box.'),
    el('label', { class: 'field' }, el('span', { text: 'Update file (.fvfw)' }), fwFile),
    el('label', { class: 'field switch' }, older, el('span', { text: 'Allow going back to an older version (download a backup first)' })),
    el('div', { class: 'row' }, fwBtn,
      button('Install security fixes', function () {
        sure('Look for security fixes for the system and install them now?', 'Install').then(function (ok) {
          if (ok) send('/api/op', { op: 'update.os' }).then(function () {
            ctx.say('System update started. Refresh in a minute to see the result.', 'ok');
            S.timer = setTimeout(function () { ctx.reload(); }, 10000);
          }).catch(function (e) { ctx.say(e.message, 'bad'); });
        });
      }),
      button('Restart box', function () {
        sure('Restart the whole FusionVoice box now? Calls in progress cannot run until it starts back up.', 'Restart box').then(function (ok) {
          if (ok) send('/api/op', { op: 'update.reboot' }).then(function () { ctx.say('Restarting the box now. Wait a minute, then reload this page.', 'warn'); })
            .catch(function (e) { ctx.say(e.message, 'bad'); });
        });
      }, 'danger'))));
  if (busy) S.timer = setTimeout(function () { if (location.hash === '#settings') ctx.reload(); }, 10000);
  return card('Updates', parts);
}

/* the same erase as at the box's own screen, asked from here with a six-digit code */
function resetSection(ctx) {
  var f = form([{ key: 'confirm', label: 'Type ERASE to confirm', placeholder: 'ERASE' }]);
  return el('details', null, el('summary', { text: 'Factory reset' }), intro('Erases every user, phone, line, rule, recording and message, and returns the box to how it came. ' +
    'Download a backup first (Backups page). To set it up again you need the one-time link from its screen or a USB stick.'),
    f.node, el('div', { class: 'row' }, button('Erase this box', function () {
      if (f.values().confirm.trim() !== 'ERASE') return ctx.say('Type ERASE in capital letters first.', 'warn');
      return sure('Erase everything on this box now? This cannot be undone.', 'Erase').then(function (ok) {
        if (!ok) return null;
        return send('/api/op', { op: 'factory.reset', confirm: 'ERASE' }).then(function () {
          ctx.say('Erasing now. This page stops working; the box is ready again in a few minutes.', 'warn');
        });
      }).catch(function (e) { ctx.say(e.message, 'bad'); });
    }, 'danger')));
}

/* the backup is encrypted on the box; the passphrase is never stored anywhere */
function backupCard(ctx) {
  var make = form([{ key: 'pass', label: 'Password for the backup file', type: 'password', hint: 'At least 10 characters. Write it down: without it the backup cannot be opened.' },
    { key: 'again', label: 'The same backup password again', type: 'password' },
    { key: 'settings', label: 'Settings only: a small file without messages, recordings or call history', type: 'check' }]);
  function withCode(run) {
    return askCode().then(function (code) { if (code === null) throw new Error('Cancelled. Nothing was changed.'); return run(code); });
  }
  var down = button('Download a backup', function () {
    var v = make.values();
    if (v.pass.length < 10) return ctx.say('Choose a backup password of at least 10 characters.', 'warn');
    if (v.pass !== v.again) return ctx.say('The two backup passwords are not the same.', 'warn');
    down.disabled = true;
    return withCode(function (code) {
      return fetch('/api/backup', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-FV-CSRF': S.me.csrf },
        body: JSON.stringify({ passphrase: v.pass, code: code, settings_only: v.settings }) }).then(function (r) {
        if ((r.headers.get('Content-Type') || '').indexOf('application/json') === 0) return r.json().then(function (j) { throw new Error(j.error); });
        var name = (/filename="([^"]+)"/.exec(r.headers.get('Content-Disposition') || '') || [])[1] || 'fusionvoice-backup.fvbk';
        return r.blob().then(function (blob) {
          var a = el('a', { href: URL.createObjectURL(blob), download: name });
          document.body.appendChild(a); a.click(); a.remove();
          ctx.say('Backup saved as ' + name + '. Keep it, and its password, somewhere safe and away from this box.', 'ok');
        });
      });
    }).catch(function (e) { ctx.say(e.message, 'bad'); }).then(function () { down.disabled = false; });
  }, 'primary');

  var file = el('input', { type: 'file', accept: '.fvbk' });
  var open = form([{ key: 'pass', label: 'Password of that backup file', type: 'password' }]);
  var up = button('Restore', function () {
    var f = file.files[0], v = open.values();
    if (!f) return ctx.say('Choose the backup file first.', 'warn');
    if (!v.pass) return ctx.say('Type the password of the backup file.', 'warn');
    return sure('Restore this backup? Phones, rules and users on this box are replaced by those in the file. A full backup also replaces the voice messages and call history.', 'Restore').then(function (ok) {
      if (!ok) return null;
      return withCode(function (code) {
        up.disabled = true;
        ctx.say('Restoring. This can take a few minutes; leave this page open.', 'warn');
        var secret = btoa(String.fromCharCode.apply(null, new TextEncoder().encode(v.pass)));
        return fetch('/api/restore', { method: 'POST', credentials: 'same-origin', body: f,
          headers: { 'Content-Type': 'application/octet-stream', 'X-FV-CSRF': S.me.csrf, 'X-FV-Code': code, 'X-FV-Passphrase': secret } })
          .then(function (r) { return r.json(); }).then(function (j) {
            if (!j.ok) throw new Error(j.error);
            location.hash = '';
            return start().then(function () {
              view().insertBefore(note('Restored. Log in with a user name and password from the backup.', 'ok'), view().firstChild);
            });
          });
      }).catch(function (e) { up.disabled = false; ctx.say(e.message, 'bad'); });
    });
  }, 'danger');

  return card('Backup and restore',
    intro('A backup holds the phones, lines, rules, voicemail, call history, users and the newest call recordings (up to 1 GB). It is locked with a password you choose.'),
    make.node, el('div', { class: 'row' }, down),
    el('details', null, el('summary', { text: 'Restore from a backup' }),
      intro('Use this on a new or reset box. Phones keep their passwords, so they reconnect by themselves if the box has the same address.'),
      el('label', { class: 'field' }, el('span', { text: 'Backup file' }), file), open.node, el('div', { class: 'row' }, up)));
}

page('settings', 'Settings', true, function (ctx) {
  return Promise.all([api('/api/config'), api('/api/update')]).then(function (x) {
    var c = x[0], s = c.settings, b = clear(ctx.body);
    var f = form([{ key: 'outbound_enabled', label: 'Phones may call outside numbers (turn off to stop all outside calls)', type: 'check', value: s.outbound_enabled },
      { key: 'ring_seconds', label: 'How long a phone rings', type: 'select', value: s.ring_seconds, options: [10, 15, 20, 25, 30, 35, 40, 45, 60].map(function (n) { return [n, n + ' seconds']; }) },
      { key: 'encrypt_all', label: 'Only encrypted phones: phones without encryption stop working', type: 'check', value: s.encrypt_all, more: true,
        hint: 'Every phone app must then use TLS on port 5061 and SRTP. In Zoiper on Android and iPhone that needs the paid Premium version.' },
      { key: 'sip_port', label: 'Port that phones connect to', type: 'number', value: s.sip_port, more: true }, { key: 'rtp_start', label: 'First port for call sound', type: 'number', value: s.rtp_start, more: true },
      { key: 'rtp_end', label: 'Last port for call sound', type: 'number', value: s.rtp_end, more: true },
      { key: 'external_address', label: 'Internet address of your office', value: s.external_address, hint: 'Leave empty. Needed only when phones reach this box through a router from outside.', more: true },
      { key: 'local_nets', label: 'Your office networks', value: s.local_nets.join(', '), hint: 'Leave empty unless phones are on more than one network. Example: 192.168.1.0/24', more: true },
      { key: 'provider_nets', label: 'Phone company addresses to let in', value: (s.provider_nets || []).join(', '), more: true,
        hint: 'Leave empty. Fill in only if calls from your phone company do not arrive; ask it for its addresses, such as 203.0.113.0/24. Your router must pass them on too.' }]);
    add(b, card('Settings', f.node, button('Save', function () {
      var v = f.values(), changed = {};
      v.ring_seconds = Number(v.ring_seconds);
      ['local_nets', 'provider_nets'].forEach(function (k) { v[k] = v[k].split(',').map(function (x) { return x.trim(); }).filter(Boolean); });
      Object.keys(v).forEach(function (k) { if (JSON.stringify(v[k]) !== JSON.stringify(s[k])) changed[k] = v[k]; });
      if (!Object.keys(changed).length) return ctx.say('Nothing to save.');
      return op(ctx, { op: 'settings.save', settings: changed });
    }, 'primary')));
    add(b, updateCard(ctx, x[1].update || {}));
    add(b, card('Maintenance', intro('"Apply settings again" is safe. Restarting the phone system ends every call in progress.'), el('div', { class: 'row' },
      button('Apply settings again', function () { op(ctx, { op: 'reload' }, function () { return 'Settings applied again.'; }); }),
      button('Restart phone system', function () {
        sure('Restart now? Calls in progress are cut.', 'Restart').then(function (ok) { if (ok) op(ctx, { op: 'restart' }, function () { return 'Phone system restarted.'; }); });
      }, 'danger')), resetSection(ctx)));
  });
});

page('backups', 'Backups', true, function (ctx) {
  return api('/api/watch').then(function (w) {
    var b = clear(ctx.body), k = w.backup;
    ctx.body.classList.add('pair');
    var f = form([{ key: 'every', label: 'Make a backup by itself', type: 'select', value: k.every, options: [['off', 'No'], ['daily', 'Every day'], ['weekly', 'Every week']] },
      { key: 'hour', label: 'At', type: 'select', value: k.hour, hint: 'Time on the box now: ' + w.box_time,
        options: Array.apply(null, Array(24)).map(function (x, i) { return [i, (i < 10 ? '0' : '') + i + ':00']; }) },
      { key: 'passphrase', label: 'Password for these backup files', type: 'password',
        hint: k.has_passphrase ? 'Saved on the box. Leave empty to keep it.' : 'At least 10 characters. Write it down: you need it to restore.' },
      { key: 'keep', label: 'How many days of backups to keep', type: 'number', value: k.keep, more: true, hint: 'The newest backup of each day is kept.' },
      { key: 'settings_only', label: 'Settings only: without messages, recordings or call history', type: 'check', value: k.settings_only, more: true }]);
    var rows = w.files.map(function (x) {
      return [x.name.replace(/^fusionvoice-auto-(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)\.fvbk$/, '$1-$2-$3 $4:$5'), Math.max(1, Math.round(x.size / 1024)) + ' KB',
        button('Download', function () { downloadStored(ctx, x.name); }, 'small')];
    });
    add(b, card('Automatic backups',
      w.error ? note('The last automatic backup failed: ' + w.error, 'bad') : null,
      intro(w.last ? 'Last backup: ' + new Date(w.last * 1000).toLocaleString() + '.' : 'No backup has been made yet.'), f.node,
      el('div', { class: 'row' }, button('Save', function () {
        var v = f.values(); v.hour = Number(v.hour);
        send('/api/watch', { section: 'backup', values: v }).then(function () { return ctx.reload('Saved.'); }).catch(function (e) { ctx.say(e.message, 'bad'); });
      }, 'primary'), button('Back up now', function () {
        send('/api/watch/run', {}).then(function () { return ctx.reload('Backup made.'); }).catch(function (e) { ctx.say(e.message, 'bad'); });
      })),
      table(['Made', 'Size', ''], rows, 'No stored backup yet.', 4),
      intro('A copy outside the box: put an empty file named fusionvoice-backups.txt on a USB stick and leave the stick in a ready-made box.')));
    add(b, backupCard(ctx));
  });
});

/* a stored backup leaves the box only with a fresh code */
function downloadStored(ctx, name) {
  askCode().then(function (code) {
    if (code === null) return null;
    return fetch('/api/watch/download', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-FV-CSRF': S.me.csrf },
      body: JSON.stringify({ name: name, code: code }) }).then(function (r) {
      if ((r.headers.get('Content-Type') || '').indexOf('application/json') === 0) return r.json().then(function (j) { throw new Error(j.error); });
      return r.blob().then(function (blob) {
        var a = el('a', { href: URL.createObjectURL(blob), download: name });
        document.body.appendChild(a); a.click(); a.remove();
        ctx.say('Saved as ' + name + '.', 'ok');
      });
    });
  }).catch(function (e) { ctx.say(e.message, 'bad'); });
}

page('alerts', 'Alerts', true, function (ctx) {
  return api('/api/watch').then(function (w) {
    var b = clear(ctx.body), a = w.alerts, m = a.email, t = a.telegram;
    var what = form([{ key: 'engine', label: 'The phone system stops', type: 'check', value: a.engine },
      { key: 'line', label: 'An outside line stops working', type: 'check', value: a.line },
      { key: 'disk', label: 'The disk is almost full', type: 'check', value: a.disk },
      { key: 'backup', label: 'An automatic backup fails', type: 'check', value: a.backup },
      { key: 'update', label: 'An update fails', type: 'check', value: a.update },
      { key: 'phones', label: 'A phone is not connected', type: 'check', value: a.phones }]);
    var mail = form([{ key: 'on', label: 'Send alerts by e-mail', type: 'check', value: m.on },
      { key: 'to', label: 'Your e-mail address', value: m.to }, { key: 'sender', label: 'Send from this address', value: m.sender },
      { key: 'host', label: 'Mail server', value: m.host, hint: 'Your mail provider tells you this, for example smtp.example.com.' },
      { key: 'user', label: 'Mail user name', value: m.user },
      { key: 'password', label: 'Mail password', type: 'password', hint: m.has_password ? 'Saved. Leave empty to keep it.' : '' },
      { key: 'port', label: 'Mail port', type: 'number', value: m.port, more: true },
      { key: 'security', label: 'Protection', type: 'select', value: m.security, options: [['starttls', 'STARTTLS (port 587)'], ['tls', 'TLS (port 465)']], more: true }]);
    var tg = form([{ key: 'on', label: 'Send by Telegram', type: 'check', value: t.on },
      { key: 'token', label: 'Bot token', type: 'password', hint: t.has_token ? 'Saved. Leave empty to keep it.' : 'In Telegram, ask BotFather for a new bot; it gives you this.' },
      { key: 'chat', label: 'Your chat number', value: t.chat, hint: 'Send your bot a message first; a "userinfo" bot tells you your number.' }]);
    add(b, card('Tell me when', w.active.map(function (x) { return note(x, 'bad'); }),
      intro('A problem is reported after it has lasted 5 minutes, and again when it is fixed. Problems are also shown on Home.'), what.node,
      el('details', null, el('summary', { text: 'E-mail' }), intro('Also used to e-mail voicemail to phones that have an address.'), mail.node), el('details', null, el('summary', { text: 'Telegram' }), tg.node),
      el('div', { class: 'row' }, button('Save', function () {
        var values = what.values(), e = mail.values();
        e.port = Number(e.port);
        values.email = e;
        values.telegram = tg.values();
        send('/api/watch', { section: 'alerts', values: values }).then(function () { return ctx.reload('Saved.'); }).catch(function (x) { ctx.say(x.message, 'bad'); });
      }, 'primary'), button('Send a test message', function () {
        send('/api/watch/test', {}).then(function () { ctx.say('Test message sent.', 'ok'); }).catch(function (x) { ctx.say(x.message, 'bad'); });
      }))));
    add(b, card('What was reported', table(['When', 'What'], w.history.map(function (h) { return [new Date(h.ts * 1000).toLocaleString(), h.text]; }), 'Nothing so far.')));
  });
});

page('users', 'Users', true, function (ctx) {
  return api('/api/users').then(function (r) {
    var b = clear(ctx.body);
    function act(body, label) {
      send('/api/users', body).then(function (x) { return ctx.reload('Done.').then(x.password ? once(ctx, label, x.password) : function () {}); })
        .catch(function (e) { ctx.say(e.message, 'bad'); });
    }
    function confirmAct(question, yes, body, label) { sure(question, yes).then(function (ok) { if (ok) act(body, label); }); }
    var rows = r.users.map(function (u) {
      var own = u.name === S.me.user;
      return [u.name, u.role === 'admin' ? 'administrator' : 'viewer', u.two_factor ? 'on' : 'not set up', own ? el('span', { class: 'muted', text: 'you' }) : el('div', { class: 'row' },
        button('New password', function () { confirmAct('Give ' + u.name + ' a new password?', 'New password', { action: 'reset', name: u.name }, 'password of ' + u.name); }),
        button('Lost phone', function () { confirmAct('Reset the six-digit codes and password of ' + u.name + '?', 'Reset', { action: 'reset', name: u.name, two_factor: true }, 'new password of ' + u.name); }),
        button('Delete', function () { confirmAct('Delete user ' + u.name + '?', 'Delete', { action: 'delete', name: u.name }); }, 'danger'))];
    });
    var f = form([{ key: 'name', label: 'User name' }, { key: 'role', label: 'What may they do?', type: 'select', value: 'viewer', options: [['viewer', 'only look'], ['admin', 'change everything']] }]);
    add(b, [card('Users', intro('People who may open this web page. They are not phones.'), table(['Name', 'Role', 'Six-digit codes', ''], rows)),
      card('Add a user', f.node, button('Add', function () { var v = f.values(); act({ action: 'add', name: v.name, role: v.role }, 'first password of ' + v.name); }, 'primary'))]);
  });
});
