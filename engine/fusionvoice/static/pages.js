'use strict';
/* FusionVoice web page: home, phones, ring groups, help, account. (calls.js has the call pages.) Each page returns a promise and fills ctx.body. */
function slug(name, taken) {
  var base = (name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^[^a-z]+|-+$/g, '') || 'rule').slice(0, 16), id = base, n = 2;
  if (base.length < 2) id = base = base + 'x';
  while (taken.indexOf(id) >= 0) id = base + '-' + (n++);
  return id;
}
/* run one change and reload the page; the answer is handed to `after` for the text to show */
function change(ctx, path, body, after) {
  return send(path, body).then(function (r) {
    var text = after ? after(r) : 'Saved.';
    if (r.restart_needed) text += ' One more step: restart the phone system under Settings.';
    return ctx.reload(text);
  }).catch(function (e) { ctx.say(e.message, 'bad'); });
}
function op(ctx, body, after) { return change(ctx, '/api/op', body, after); }
function ask(ctx, question, yes, body) { return sure(question, yes).then(function (ok) { if (ok) return op(ctx, body); return null; }); }
function editor(ctx, box, title, f, save) {
  var go = button('Save', function () {
    var gaps = f.missing();
    if (gaps.length) return ctx.say('Please fill in: ' + gaps.join(', ') + '.', 'warn');
    go.disabled = true;
    Promise.resolve(save(f.values())).then(function () { go.disabled = false; });
  }, 'primary');
  modal(box, card(title, f.node, el('div', { class: 'row' }, go, button('Cancel', function () { clear(box); }))));
}
/* editing happens in a window over the page, so the page itself does not grow */
function modal(box, content) {
  var d = el('dialog', { class: 'editor' }, el('div', { class: 'msg' }), content);
  d.addEventListener('close', function () { if (d.parentNode) d.parentNode.removeChild(d); });
  clear(box).appendChild(d);
  d.showModal();
}
function once(ctx, label, value) {
  return function () {
    ctx.body.insertBefore(card('Shown once: ' + label, intro('Write it down or copy it now. It cannot be shown again.'),
      el('div', { class: 'row' }, el('span', { class: 'mono secret', text: value }), copyButton(value))), ctx.body.firstChild);
  };
}

/* where a call can go: [[value, label]] for a select box */
function destinations(c, skip) {
  var out = [['hangup', 'hang up'], ['busy', 'play busy'], ['congestion', 'play "call not possible"']];
  c.extensions.forEach(function (e) { if (e.enabled) out.push(['ext:' + e.ext, 'phone ' + e.ext + ' ' + e.name]); });
  c.extensions.forEach(function (e) { if (e.enabled && e.voicemail) out.push(['vm:' + e.ext, 'voicemail of ' + e.ext + ' ' + e.name]); });
  c.groups.forEach(function (g) { out.push(['group:' + g.number, 'ring group ' + g.number + ' ' + g.name]); });
  (c.queues || []).forEach(function (q) { out.push(['queue:' + q.number, 'queue ' + q.number + ' ' + q.name]); });
  (c.conferences || []).forEach(function (cf) { out.push(['conf:' + cf.number, 'conference ' + cf.number + ' ' + cf.name]); });
  c.schedules.forEach(function (t) { out.push(['time:' + t.id, 'office hours: ' + t.name]); });
  (c.ivrs || []).forEach(function (m) { out.push(['ivr:' + m.id, 'menu: ' + m.name]); });
  return out.filter(function (o) { return o[0] !== skip; });
}
function destName(c, value) {
  var hit = destinations(c).filter(function (o) { return o[0] === value; })[0];
  return hit ? hit[1] : (value || 'hang up');
}
function phoneName(c, ext) {
  var e = c.extensions.filter(function (x) { return x.ext === ext; })[0];
  return e ? ext + ' ' + e.name : ext;
}

function uptimeText(sec) {
  if (!sec && sec !== 0) return '';
  var d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  if (d) return 'up ' + d + 'd ' + h + 'h';
  if (h) return 'up ' + h + 'h ' + m + 'm';
  return 'up ' + m + 'm';
}

page('dashboard', 'Home', false, function (ctx) {
  return Promise.all([api('/api/status'), api('/api/config')]).then(function (x) {
    var s = x[0], c = x[1], up = s.asterisk && s.asterisk.up, b = clear(ctx.body);
    function stat(t, v, kind, sub, barPct, dot) {
      return card(t, el('div', { class: 'big ' + (kind || '') }, dot ? el('span', { class: 'pdot ' + (up ? 'live' : '') }) : null, v),
        sub ? el('div', { class: 'stat-sub', text: sub }) : null,
        barPct !== undefined ? el('progress', { class: 'pbar ' + (kind || ''), max: 100, value: barPct }) : null);
    }
    var steps = [
      [c.extensions.length > 0, 'Add your first phone', 'A phone is a person or a desk, with its own number.', 'extensions', false],
      [up && s.phones.registered > 0, 'Connect a phone', 'Put the number and password into Zoiper.', 'extensions', false],
      [c.inbound.length > 0, 'Choose who rings', 'Which phones ring when somebody calls from outside.', 'inbound', false],
      [c.trunks.length > 0, 'Add your outside line', 'The line from your phone provider.', 'trunks', true],
      [c.outbound.length > 0, 'Allow calls to the outside', 'Which numbers may be dialled, and over which line.', 'outbound', false]];
    var todo = steps.filter(function (p) { return !p[0]; });
    var start = null;
    if (ctx.admin && todo.length) {
      var done = steps.length - todo.length, pct = Math.round((done * 100) / steps.length);
      start = card('Getting started',
        c.extensions.length ? null : el('div', { class: 'wizline' }, el('div', null, el('strong', { text: 'First-time configuration wizard' }),
          el('div', { class: 'muted', text: 'Phones, outside line and call routing in one go.' })), link('Start setup wizard', 'wizard', 'primary')),
        intro(done + ' of ' + steps.length + ' steps done. Calls between your own phones work after the first two.'),
        el('progress', { class: 'pbar ok', max: 100, value: pct }),
        el('ol', { class: 'steps' }, steps.map(function (p) {
          return el('li', { class: p[0] ? 'done' : (p === todo[0] ? 'next' : '') }, el('div', null, el('strong', { text: p[1] }), el('div', { class: 'muted', text: p[2] })),
            p[0] ? badge('done', 'ok') : link('Do it', p[3], p === todo[0] ? 'primary' : ''));
        })));
    }
    var reg = up ? s.phones.registered : 0, tot = up ? s.phones.total : 0;
    var phonePct = tot ? Math.round((reg * 100) / tot) : 0;
    var trunks = s.trunks || [], onTrunks = trunks.filter(function (t) { return t.enabled; }), upTrunks = onTrunks.filter(function (t) { return t.reachable; });
    add(b, el('div', { class: 'stats' },
      stat('Phone system', up ? 'Running' : 'Stopped', up ? 'ok' : 'bad', up ? uptimeText(s.asterisk.uptime) : 'Restart the box, or check logs.', undefined, true),
      stat('Phones connected', up ? reg + ' of ' + tot : '-', reg === tot && tot > 0 ? 'ok' : '', tot ? phonePct + '% online' : 'no phones yet', tot ? phonePct : undefined),
      stat('Calls now', up ? String(s.asterisk.calls) : '-', up && s.asterisk.calls > 0 ? 'ok' : '', up && s.asterisk.calls > 0 ? 'in progress' : 'all quiet'),
      stat('Outside lines', onTrunks.length ? upTrunks.length + ' of ' + onTrunks.length : '0', onTrunks.length && upTrunks.length === onTrunks.length ? 'ok' : (onTrunks.length ? 'warn' : ''),
        onTrunks.length ? 'reachable' : 'internal calls only')));
    if (s.restart_needed) add(b, note('One more step: restart the phone system under Settings so the change works.', 'warn'));
    (s.alerts || []).forEach(function (text) { add(b, note(text, 'bad')); });
    if (s.problems && s.problems.length) add(b, note('Something did not load: ' + s.problems.join('; ') + '. Try Settings, Reload.', 'bad'));
    add(b, el('div', { class: 'dash' }, start, card('Outside lines', table(['Line', 'Working', 'Sign-in with provider'], trunks.map(function (t) {
      return [t.name, !t.enabled ? badge('switched off') : badge(t.reachable ? 'yes' : 'no', t.reachable ? 'ok' : 'bad'), t.registration || '-'];
    }), 'No outside line yet: your phones can call each other only.'))));
    S.timer = setTimeout(function () { if (location.hash.slice(1) === 'dashboard' || !location.hash) ctx.reload(); }, 15000);
  });
});

/* the address a phone must use: the one in the browser, unless the page was opened on the box itself */
function serverName(c) { return /^(localhost|127\.|\[::1\])/.test(location.hostname) && c.box ? c.box : location.hostname; }

/* everything a person needs to type into the phone app */
function connectCard(c, e, password, pin) {
  var secure = !!(e.encrypted || c.settings.encrypt_all), server = serverName(c) + ':' + (secure ? 5061 : c.settings.sip_port);
  function row(label, value, secret) {
    return el('div', { class: 'detail' }, el('span', { class: 'muted', text: label }), el('span', { class: 'mono' + (secret ? ' secret' : ''), text: value }), copyButton(value));
  }
  return card('Connect phone ' + e.ext,
    el('ol', null, el('li', { text: 'Install Zoiper on the phone or computer and choose to add a SIP account.' }), el('li', { text: 'Type these in:' })),
    row('Server (domain)', server), row('User name', e.ext),
    password ? row('Password', password, true) : intro('The password was shown when the phone was added. If it is lost, press "New password".'),
    row('Transport', secure ? 'TLS' : 'UDP'),
    secure ? [row('Sound encryption (SRTP)', 'on, mandatory'),
      intro('In Zoiper on Android and iPhone, TLS and SRTP need the paid Premium version. If the app refuses the certificate, install the box\'s certificate on that device.'),
      el('div', { class: 'row' }, el('a', { class: 'button', href: '/api/ca.crt', download: 'fusionvoice-ca.crt', text: 'Download the box\'s certificate' }))] : null,
    pin ? [row('Voicemail PIN', pin, true), intro('To hear messages, dial *97 on this phone and type the PIN, then #.')] : null,
    password ? note('Copy the password now. It cannot be shown again.', 'warn') : null,
    intro('Then dial 600: you should hear your own voice. The phone and this box must be on the same network (or connected by VPN).'));
}

page('extensions', 'Phones', false, function (ctx) {
  return api('/api/config').then(function (c) {
    var b = clear(ctx.body), top = el('div'), box = el('div');
    b.classList.add('aside');
    function showPin(ext, pin) {
      return function () {
        ctx.body.insertBefore(card('Voicemail PIN of phone ' + ext, el('div', { class: 'row' }, el('span', { class: 'mono secret', text: pin }), copyButton(pin)),
          intro('Shown once. To hear messages, dial *97 on that phone and type the PIN, then #.')), ctx.body.firstChild);
      };
    }
    function withPin(body, text) {
      return send('/api/op', body).then(function (r) { return ctx.reload(text).then(r.pin ? showPin(body.ext, r.pin) : function () {}); })
        .catch(function (err) { ctx.say(err.message, 'bad'); });
    }
    function connect(e, password) { clear(top).appendChild(connectCard(c, e, password)); top.scrollIntoView({ block: 'start' }); }
    var rows = c.extensions.map(function (e) {
      var rtt = e.contact && e.contact.rtt_ms !== null && e.contact.rtt_ms !== undefined ? Math.round(e.contact.rtt_ms) + ' ms' : '';
      var status = !e.enabled ? badge('switched off') : el('div', null, badge(e.registered ? 'connected' : 'not connected', e.registered ? 'ok' : 'warn'),
        rtt ? el('div', { class: 'muted', text: rtt }) : null,
        e.dnd ? el('div', null, badge('do not disturb', 'warn')) : null);
      var fwd = [];
      if (e.fwd_always) fwd.push('always → ' + destName(c, e.fwd_always));
      if (e.fwd_busy) fwd.push('busy → ' + destName(c, e.fwd_busy));
      if (e.fwd_noanswer) fwd.push('no answer → ' + destName(c, e.fwd_noanswer));
      var actions = el('div', { class: 'row' }, button('How to connect', function () { connect(e); }), !ctx.admin ? null : [
        button('Edit', function () {
          var fwdOpts = [['', 'off']].concat(destinations(c, 'ext:' + e.ext));
          editor(ctx, box, 'Phone ' + e.ext, form([{ key: 'name', label: 'Name', value: e.name }, { key: 'device', label: 'Which app or device (just a note)', value: e.device },
            { key: 'enabled', label: 'This phone is switched on', type: 'check', value: e.enabled }, { key: 'outbound', label: 'This phone may call outside numbers', type: 'check', value: e.outbound },
            { key: 'voicemail', label: 'Voicemail: callers can leave a message', type: 'check', value: e.voicemail },
            { key: 'email', label: 'E-mail new voicemail to', value: e.email || '', placeholder: 'name@example.com', show: function (v) { return v.voicemail; },
              hint: 'Optional. The mail server is set up on the Alerts page.' },
            { key: 'dnd', label: 'Do not disturb: this phone does not ring', type: 'check', value: e.dnd },
            { key: 'fwd_always', label: 'Send every call somewhere else', type: 'select', value: e.fwd_always || '', options: fwdOpts, more: true },
            { key: 'fwd_busy', label: 'When busy or on do not disturb, send calls to', type: 'select', value: e.fwd_busy || '', options: fwdOpts, more: true },
            { key: 'fwd_noanswer', label: 'When nobody answers, send calls to', type: 'select', value: e.fwd_noanswer || '', options: fwdOpts, more: true },
            { key: 'record', label: 'Record calls on this phone (asks for your six-digit code)', type: 'check', value: e.record, more: true },
            { key: 'encrypted', label: 'Encrypted calls: this phone must use TLS and SRTP', type: 'check', value: e.encrypted, more: true,
              hint: 'In Zoiper on Android and iPhone this needs the paid Premium version. How to connect shows what to set.' }]),
          function (v) {
            var body = { op: 'ext.update', ext: e.ext, name: v.name, device: v.device, dnd: v.dnd,
              fwd_always: v.fwd_always, fwd_busy: v.fwd_busy, fwd_noanswer: v.fwd_noanswer };
            if (v.enabled !== e.enabled) body.enabled = v.enabled;
            if (v.outbound !== e.outbound) body.outbound = v.outbound;
            if (v.voicemail !== e.voicemail) body.voicemail = v.voicemail;
            if (v.record !== e.record) body.record = v.record;
            if (v.encrypted !== e.encrypted) body.encrypted = v.encrypted;
            if (v.email.trim() !== (e.email || '')) body.email = v.email.trim();
            return withPin(body, 'Saved.');
          });
        }),
        button('New password', function () {
          sure('Make a new password for phone ' + e.ext + '? The phone using the old one stops working until you type in the new one.', 'Make a new password').then(function (ok) {
            if (!ok) return null;
            return send('/api/op', { op: 'ext.password', ext: e.ext }).then(function (r) {
              return ctx.reload('New password made.').then(function () { ctx.body.insertBefore(connectCard(c, e, r.password), ctx.body.firstChild); });
            }).catch(function (err) { ctx.say(err.message, 'bad'); });
          });
        }),
        e.voicemail ? button('New voicemail PIN', function () {
          sure('Make a new voicemail PIN for phone ' + e.ext + '?', 'Make a new PIN').then(function (ok) {
            return ok ? withPin({ op: 'ext.pin', ext: e.ext }, 'New PIN made.') : null;
          });
        }) : null,
        button('Delete', function () { ask(ctx, 'Delete phone ' + e.ext + ' (' + e.name + ')? Its voicemail messages are deleted too.', 'Delete', { op: 'ext.delete', ext: e.ext }); }, 'danger')]);
      return [el('strong', { text: e.ext }), el('div', null, e.name, el('div', { class: 'muted', text: e.device }),
        fwd.length ? el('div', { class: 'muted', text: fwd.join(' · ') }) : null, e.record ? badge('recorded', 'warn') : null),
        status, e.outbound ? 'yes' : 'no', e.voicemail ? 'on' : 'off', actions];
    });
    add(b, [top, card('Your phones', table(['Number', 'Name', 'Status', 'Outside calls', 'Voicemail', ''], rows, 'No phone yet. Add the first one below.')), box]);
    if (ctx.admin) {
      var f = form([{ key: 'name', label: 'Name', placeholder: 'for example: Reception' }, { key: 'device', label: 'Which app or device (just a note)', value: 'Zoiper', more: true },
        { key: 'outbound', label: 'This phone may call outside numbers', type: 'check', value: true },
        { key: 'voicemail', label: 'Voicemail: callers can leave a message', type: 'check', value: true },
        { key: 'record', label: 'Record calls on this phone', type: 'check', value: false, more: true }]);
      var go = button('Add phone', function () {
        var v = f.values();
        if (!v.name.trim()) return ctx.say('Type a name first, for example "Reception".', 'warn');
        go.disabled = true;
        return send('/api/op', { op: 'ext.create', name: v.name, device: v.device, outbound: v.outbound, voicemail: v.voicemail, record: v.record }).then(function (r) {
          return ctx.reload('Phone ' + r.ext + ' added.').then(function () {
            ctx.body.insertBefore(connectCard(c, { ext: r.ext }, r.password, r.pin), ctx.body.firstChild);
          });
        }).catch(function (err) { go.disabled = false; ctx.say(err.message, 'bad'); });
      }, 'primary');
      add(b, card('Add a phone', intro('The box picks the next free number and makes a password.'), f.node, go));
    }
  });
});

page('groups', 'Ring groups', false, function (ctx) {
  return api('/api/config').then(function (c) {
    var b = clear(ctx.body), box = el('div');
    function edit(g) {
      var free = 2001;
      while (c.groups.some(function (x) { return x.number === String(free); })) free++;
      editor(ctx, box, g ? 'Ring group ' + g.number : 'New ring group', form([
        { key: 'name', label: 'Name', value: g ? g.name : '', placeholder: 'for example: Sales' },
        { key: 'members', label: 'Which phones ring', type: 'checks', value: g ? g.members : [], options: c.extensions.map(function (e) { return [e.ext, e.ext + ' ' + e.name]; }) },
        { key: 'strategy', label: 'Ring them', type: 'select', value: g ? g.strategy : 'ringall', options: [['ringall', 'all together'], ['inorder', 'one after another, in the order shown']] },
        { key: 'seconds', label: 'How long to ring (one after another: each phone this long)', type: 'select', value: g ? g.seconds : 20, options: [10, 15, 20, 30, 45, 60].map(function (n) { return [n, n + ' seconds']; }) },
        { key: 'no_answer', label: 'If nobody answers', type: 'select', value: g ? g.no_answer : 'hangup', options: destinations(c, g ? 'group:' + g.number : '') },
        { key: 'number', label: 'Number to dial for this group', value: g ? g.number : String(free), hint: 'Four digits that no phone uses. Cannot be changed later.', more: true }]),
      function (v) {
        if (g && v.number !== g.number) return ctx.say('The number of a group cannot be changed. Add a new group instead.', 'bad');
        v.seconds = Number(v.seconds);
        return op(ctx, { op: 'group.save', group: v });
      });
    }
    var rows = c.groups.map(function (g) {
      return [el('strong', { text: g.number }), g.name, g.members.map(function (m) { return phoneName(c, m); }).join(', ') || 'nobody',
        g.strategy === 'ringall' ? 'all together' : 'one after another', destName(c, g.no_answer),
        ctx.admin ? el('div', { class: 'row' }, button('Edit', function () { edit(g); }),
          button('Delete', function () { ask(ctx, 'Delete ring group ' + g.number + ' (' + g.name + ')?', 'Delete', { op: 'group.delete', number: g.number }); }, 'danger')) : ''];
    });
    add(b, [card('Ring groups', intro('One number that rings several phones, for example "Sales". Calls from outside can be sent to it.'),
      table(['Number', 'Name', 'Phones', 'How', 'If no answer', ''], rows, 'No ring group yet. You only need one if several phones should share a number.'),
      ctx.admin ? el('div', { class: 'row' }, button('Add a ring group', function () { edit(null); }, 'primary')) : null), box]);
  });
});

var Q_STRAT = [['rrmemory', 'take turns'], ['ringall', 'all together'], ['leastrecent', 'the phone that has waited longest'], ['fewestcalls', 'the phone with the fewest calls today'], ['random', 'random']];
page('queues', 'Call queues', false, function (ctx) {
  return api('/api/config').then(function (c) {
    var b = clear(ctx.body), box = el('div'), queues = c.queues || [];
    function edit(q) {
      var free = 3001;
      while (c.extensions.some(function (x) { return x.ext === String(free); }) || c.groups.some(function (x) { return x.number === String(free); })
        || queues.some(function (x) { return x.number === String(free); }) || (c.conferences || []).some(function (x) { return x.number === String(free); })) free++;
      editor(ctx, box, q ? 'Call queue ' + q.number : 'New call queue', form([
        { key: 'name', label: 'Name', value: q ? q.name : '', placeholder: 'for example: Support' },
        { key: 'members', label: 'Phones that answer', type: 'checks', value: q ? q.members : [], options: c.extensions.map(function (e) { return [e.ext, e.ext + ' ' + e.name]; }) },
        { key: 'strategy', label: 'Which phone gets the next call', type: 'select', value: q ? q.strategy : 'rrmemory', options: Q_STRAT },
        { key: 'timeout', label: 'Ring each phone for', type: 'select', value: q ? q.timeout : 15, options: [10, 15, 20, 30, 45, 60].map(function (n) { return [n, n + ' seconds']; }) },
        { key: 'max_wait', label: 'Longest time a caller waits', type: 'select', value: q ? q.max_wait : 120, options: [30, 60, 120, 180, 300, 600].map(function (n) { return [n, n >= 60 ? (n / 60) + ' min' : n + ' s']; }) },
        { key: 'no_answer', label: 'If the wait gets too long', type: 'select', value: q ? q.no_answer : 'hangup', options: destinations(c, q ? 'queue:' + q.number : '') },
        { key: 'announce_pos', label: 'Tell callers their place in line', type: 'check', value: q ? !!q.announce_pos : true, more: true },
        { key: 'record', label: 'Record these calls (asks for your six-digit code)', type: 'check', value: q ? !!q.record : false, more: true },
        { key: 'number', label: 'Number to dial for this queue', value: q ? q.number : String(free), hint: 'Four digits not used anywhere else.', more: true }]),
      function (v) {
        if (q && v.number !== q.number) return ctx.say('The number of a queue cannot be changed.', 'bad');
        v.timeout = Number(v.timeout); v.max_wait = Number(v.max_wait);
        return op(ctx, { op: 'queue.save', queue: v });
      });
    }
    var stratName = {}; Q_STRAT.forEach(function (s) { stratName[s[0]] = s[1]; });
    var rows = queues.map(function (q) {
      return [el('strong', { text: q.number }), el('div', null, q.name, q.record ? [' ', badge('recorded', 'warn')] : null),
        q.members.map(function (m) { return phoneName(c, m); }).join(', ') || 'none',
        stratName[q.strategy] || q.strategy, q.max_wait >= 60 ? (q.max_wait / 60) + ' min' : q.max_wait + ' s', destName(c, q.no_answer),
        ctx.admin ? el('div', { class: 'row' }, button('Edit', function () { edit(q); }),
          button('Delete', function () { ask(ctx, 'Delete call queue ' + q.number + ' (' + q.name + ')?', 'Delete', { op: 'queue.delete', number: q.number }); }, 'danger')) : ''];
    });
    add(b, [card('Call queues', intro('Callers wait in line and hear music until someone is free. Phones on "do not disturb", or sending every call elsewhere, are skipped.'),
      table(['Number', 'Name', 'Agents', 'Order', 'Max wait', 'If no answer', ''], rows, 'No call queue yet.'),
      ctx.admin ? el('div', { class: 'row' }, button('Add a queue', function () { edit(null); }, 'primary')) : null), box]);
  });
});

page('conferences', 'Conference rooms', false, function (ctx) {
  return api('/api/config').then(function (c) {
    var b = clear(ctx.body), box = el('div'), confs = c.conferences || [];
    function edit(cf) {
      var free = 4001;
      while (c.extensions.some(function (x) { return x.ext === String(free); }) || c.groups.some(function (x) { return x.number === String(free); })
        || (c.queues || []).some(function (x) { return x.number === String(free); }) || confs.some(function (x) { return x.number === String(free); })) free++;
      editor(ctx, box, cf ? 'Conference room ' + cf.number : 'New conference room', form([
        { key: 'name', label: 'Name', value: cf ? cf.name : '', placeholder: 'for example: Team meeting' },
        { key: 'pin', label: 'Room PIN (optional)', value: cf ? cf.pin : '', placeholder: '4 to 8 digits, or leave empty for open room' },
        { key: 'wait_music', label: 'Play music while waiting for others to join', type: 'check', value: cf ? !!cf.wait_music : true, more: true },
        { key: 'announce', label: 'Announce when people join or leave', type: 'check', value: cf ? !!cf.announce : true, more: true },
        { key: 'record', label: 'Record the meeting (asks for your six-digit code)', type: 'check', value: cf ? !!cf.record : false, more: true },
        { key: 'number', label: 'Number to dial for this room', value: cf ? cf.number : String(free), hint: 'Dial this 4-digit number from any phone or send callers there from a menu.', more: true }]),
      function (v) {
        if (cf && v.number !== cf.number) return ctx.say('The number of a room cannot be changed.', 'bad');
        return op(ctx, { op: 'conf.save', conf: v });
      });
    }
    var rows = confs.map(function (cf) {
      return [el('strong', { text: cf.number }), el('div', null, cf.name, cf.record ? [' ', badge('recorded', 'warn')] : null),
        cf.pin ? badge('PIN ' + cf.pin, 'ok') : badge('open'),
        cf.wait_music ? 'music' : 'silent',
        ctx.admin ? el('div', { class: 'row' }, button('Edit', function () { edit(cf); }),
          button('Delete', function () { ask(ctx, 'Delete conference room ' + cf.number + ' (' + cf.name + ')?', 'Delete', { op: 'conf.delete', number: cf.number }); }, 'danger')) : ''];
    });
    add(b, [card('Conference rooms', intro('A meeting room for several people on one call. Dial its number from any phone, or let callers choose it in a menu.'),
      table(['Number', 'Name', 'Access', 'Waiting', ''], rows, 'No conference room yet.'),
      ctx.admin ? el('div', { class: 'row' }, button('Add a room', function () { edit(null); }, 'primary')) : null), box]);
  });
});

page('account', 'My account', false, function (ctx) {
  var b = clear(ctx.body);
  var f = form([{ key: 'old', label: 'Current password', type: 'password' }, { key: 'new', label: 'New password', type: 'password', hint: 'at least 12 characters' }]);
  add(b, card('Password', f.node, button('Change password', function () {
    api('/api/account/password', f.values()).then(function () { return ctx.reload('Password changed.'); }).catch(function (e) { ctx.say(e.message, 'bad'); });
  }, 'primary')));
  var two = el('div');
  add(b, card('Six-digit codes', intro('Use this when you get a new phone for your authenticator app.'), button('Move to a new phone', function () {
    send('/api/account/totp-begin', {}).then(function (r) {
      var t = totpSteps(r.secret, function () { return ctx.reload('Done. The new phone gives your codes now.'); });
      add(clear(two), [t.head, t.form.node, button('Confirm', function () { t.confirm().catch(function (e) { ctx.say(e.message, 'bad'); }); }, 'primary')]);
    }).catch(function (e) { ctx.say(e.message, 'bad'); });
  }), two));
  return Promise.resolve();
});

page('help', 'Help', false, function (ctx) {
  return api('/api/config').then(function (c) {
    var b = clear(ctx.body);
    function list(items) { return el('ol', null, items.map(function (t) { return el('li', { text: t }); })); }
    function question(q, items) { return el('details', null, el('summary', { text: q }), list(items)); }
    add(b, card('Set up a phone', list(['Install Zoiper and choose to add a SIP account.',
      'Server: ' + serverName(c) + ':' + c.settings.sip_port + '. If Zoiper asks for a connection type, choose UDP.',
      'User name: the phone number here. Password: the one shown when the phone was added.',
      'Allow Zoiper to use the microphone.',
      'Dial 600: you should hear your own voice.'])));
    add(b, card('Something does not work',
      question('The phone says "not connected"', ['Check the server, user name and password. "New password" on the Phones page makes a fresh one.',
        'The phone must be on the same network as this box, or connected by VPN.', 'After several wrong passwords the box blocks that device for an hour.']),
      question('I cannot hear anything, or they cannot hear me', ['Dial 600. If you do not hear yourself, the problem is between your phone and this box.',
        'Check that Zoiper may use the microphone and that mute is off.', 'Try without Bluetooth, and on another network.']),
      question('Calls from outside do not ring', ['On Home, check that the outside line shows "yes".', 'Check "Incoming calls": a rule must list your phone.',
        'The phone app must be open, or allowed to run in the background.']),
      question('How do I hear my voicemail?', ['Dial *97 on your own phone, type your PIN and press #.', 'A new message is also shown by the phone app.',
        'An administrator can play and delete messages on the Voicemail page, or have new ones e-mailed (Phones, Edit).', 'A forgotten PIN: an administrator presses "New voicemail PIN" on the Phones page.']),
      question('I cannot call outside', ['"Outgoing calls" must have a rule that allows that number.', 'The phone must have "May call outside numbers" on.',
        'Settings has one switch that stops all outside calls.'])));
    add(b, card('Stay safe', list(['Do not make this box reachable from the internet. When you are away, connect through a VPN.',
      'Give every person their own login and every desk its own phone password.'])));
  });
});

page('wizard', 'Setup wizard', true, function (ctx) {
  return api('/api/config').then(function (c) {
    var b = clear(ctx.body), step = 1;
    b.classList.add('single');
    var wiz = { p1: 'Reception', p2: '', vm: true, out: true, tprov: '', tkind: 'none', tname: 'Office line', thost: '', tuser: '', tsecret: '', tport: 5060,
      inbound: 'ring', outPreset: '' };
    var OUT_OPTS = [['', 'Choose one...'], ['none', 'Do not allow outside dialling yet'], ['in-mobile', 'Indian mobile numbers (10 digits, starting 6 to 9)'],
      ['nanp', 'US and Canada numbers (10 digits)'], ['plus', 'International numbers starting with +'], ['long', 'Any number of 8 digits or more']];
    var OUT_PAT = { 'in-mobile': '_[6-9]XXXXXXXXX', nanp: '_NXXNXXXXXX', plus: '_+X.', long: '_XXXXXXX.' };

    function render() {
      clear(b);
      var labels = ['1. Phones', '2. Outside line', '3. Call routing', '4. Review & apply'];
      add(b, el('div', { class: 'wiz-steps' }, labels.map(function (t, i) {
        return el('div', { class: 'wiz-step ' + (i + 1 === step ? 'on' : (i + 1 < step ? 'done' : '')), text: t });
      })));

      if (step === 1) {
        var f1 = form([
          { key: 'p1', label: 'First phone name', required: true, value: wiz.p1, placeholder: 'for example: Reception' },
          { key: 'p2', label: 'Second phone name (optional)', value: wiz.p2, placeholder: 'Leave empty for one phone, or e.g. Office' },
          { key: 'vm', label: 'Voicemail: callers can leave a message', type: 'check', value: wiz.vm },
          { key: 'out', label: 'These phones may call outside numbers', type: 'check', value: wiz.out }]);
        add(b, card('Step 1: Your first phones', intro('Give each phone a name, such as a person or a room. The box gives it a number and a password. You must fill in the fields marked *.'),
          f1.node, el('div', { class: 'row' },
            button('Next: Outside line', function () {
              var v = f1.values();
              if (f1.missing().length) return ctx.say('Type a name for the first phone.', 'warn');
              wiz.p1 = v.p1.trim(); wiz.p2 = v.p2.trim(); wiz.vm = v.vm; wiz.out = v.out;
              step = 2; return render();
            }, 'primary'),
            link('Configure later', 'dashboard'))));
      } else if (step === 2) {
        var sip = function (v) { return v.tkind === 'sip'; };
        var notNone = function (v) { return v.tkind !== 'none'; };
        var f2 = form([
          { key: 'tkind', label: 'How will you make outside calls?', type: 'select', value: wiz.tkind,
            options: [['none', 'Not yet: only calls between my phones'], ['sip', 'Through a phone company (user name and password)'], ['bridge', 'Through a helper program on this box (advanced)']] },
          providerField({ name: 'tname', kind: 'tkind', host: 'thost', port: 'tport' }, { value: wiz.tprov,
            hint: PROVIDERS.filter(function (p) { return p.id === wiz.tprov; })[0].hint }),
          { key: 'tname', label: 'A name for this line', required: true, value: wiz.tname, show: notNone },
          { key: 'thost', label: 'Phone company server', required: true, value: wiz.thost, hint: 'Your phone company tells you this, for example sip.example.com. Helper program: 127.0.0.1', show: notNone },
          { key: 'tuser', label: 'User name', required: true, value: wiz.tuser, show: sip },
          { key: 'tsecret', label: 'Password', type: 'password', required: true, value: wiz.tsecret, show: sip },
          { key: 'tport', label: 'Port', type: 'number', value: wiz.tport, more: true, show: notNone }]);
        add(b, card('Step 2: Outside phone line (optional)', intro('To call ordinary numbers you need a phone company. You can also add it later.'),
          f2.node, el('div', { class: 'row' },
            button('Back', function () { step = 1; render(); }),
            button('Next: Call routing', function () {
              var v = f2.values();
              var gaps = f2.missing();
              if (gaps.length) return ctx.say('Please fill in: ' + gaps.join(', ') + '.', 'warn');
              if (v.tkind === 'sip' && v.tsecret.length < 8) return ctx.say('The phone company password needs at least 8 characters.', 'warn');
              wiz.tprov = v.provider; wiz.tkind = v.tkind; wiz.tname = v.tname.trim(); wiz.thost = v.thost.trim(); wiz.tuser = v.tuser.trim(); wiz.tsecret = v.tsecret; wiz.tport = Number(v.tport) || 5060;
              step = 3; return render();
            }, 'primary'),
            link('Configure later', 'dashboard'))));
      } else if (step === 3) {
        var f3 = form([
          { key: 'inbound', label: 'When an incoming call arrives', type: 'select', value: wiz.inbound,
            options: [['ring', 'Ring all these phones at once'], ['ivr', 'Play a welcome menu ("Press 1 for...")']] },
          { key: 'outPreset', label: 'Which outside numbers may phones dial?', required: true, type: 'select', value: wiz.tkind === 'none' ? 'none' : wiz.outPreset,
            options: OUT_OPTS, show: function () { return wiz.tkind !== 'none'; } }]);
        add(b, card('Step 3: How calls are handled', intro('Choose what happens when someone calls you, and which numbers your phones may call.'),
          f3.node, el('div', { class: 'row' },
            button('Back', function () { step = 2; render(); }),
            button('Next: Review', function () {
              var v = f3.values();
              if (f3.missing().length) return ctx.say('Choose which outside numbers the phones may dial.', 'warn');
              wiz.inbound = v.inbound;
              if (wiz.tkind !== 'none') wiz.outPreset = v.outPreset;
              step = 4; render();
            }, 'primary'),
            link('Configure later', 'dashboard'))));
      } else if (step === 4) {
        var phones = [{ name: wiz.p1, device: 'Zoiper', voicemail: wiz.vm, outbound: wiz.out }];
        if (wiz.p2) phones.push({ name: wiz.p2, device: 'Zoiper', voicemail: wiz.vm, outbound: wiz.out });
        var summary = [
          'Phones: ' + phones.map(function (p) { return p.name; }).join(', ') + (wiz.vm ? ' (voicemail on)' : ' (no voicemail)'),
          'Outside line: ' + (wiz.tkind === 'none' ? 'none (internal calls only)' : wiz.tname + ' (' + wiz.thost + ')'),
          'Incoming calls: ' + (wiz.inbound === 'ivr' ? 'Welcome menu (IVR)' : 'Ring starting phones together')];
        if (wiz.tkind !== 'none') summary.push('Outgoing calls: ' + (OUT_OPTS.filter(function (o) { return o[0] === wiz.outPreset; })[0][1]));
        var applyBtn = button('Finish setup', function () {
          var req = { op: 'wizard.apply', phones: phones, inbound: wiz.inbound };
          if (wiz.tkind !== 'none') {
            req.trunk = { kind: wiz.tkind, name: wiz.tname, host: wiz.thost, port: wiz.tport, username: wiz.tuser, secret: wiz.tsecret };
            var preset = PROVIDERS.filter(function (p) { return p.id === wiz.tprov; })[0];
            if (wiz.tkind === 'bridge' && preset.header) { req.trunk.caller_header = preset.header; req.trunk.listen_port = preset.listen; }
            if (wiz.outPreset !== 'none') req.outbound = { name: 'Outside', pattern: OUT_PAT[wiz.outPreset] };
          }
          applyBtn.disabled = true;
          send('/api/op', req).then(function (r) {
            clear(b);
            ctx.say('Setup complete! Copy each phone password below to connect Zoiper.', 'ok');
            (r.phones || []).forEach(function (p) {
              add(b, connectCard(c, { ext: p.ext, name: p.name }, p.password, p.pin));
            });
            add(b, el('div', { class: 'row' }, link('Open Home', 'dashboard', 'primary'), link('Go to Phones', 'extensions')));
          }).catch(function (e) { applyBtn.disabled = false; ctx.say(e.message, 'bad'); });
        }, 'primary');
        add(b, card('Step 4: Review and apply', intro('Check your choices below, then click Finish setup and enter one six-digit code.'),
          el('ul', null, summary.map(function (t) { return el('li', { text: t }); })),
          el('div', { class: 'row' }, button('Back', function () { step = 3; render(); }), applyBtn, link('Configure later', 'dashboard'))));
      }
    }
    render();
  });
});
