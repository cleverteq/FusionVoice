// Drive the web page in a real headless Chromium-family browser against the test stack (web_stack.py up).
// Usage: node browser_test.mjs <browser.exe> <set-up link> <screenshot folder> [wsl instance]
import { spawn, execFileSync } from 'node:child_process';
import { createHmac } from 'node:crypto';
import { existsSync, mkdtempSync, readFileSync, unlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';

const [browser, link, shots, instance] = process.argv.slice(2);
const results = [];
const check = (name, ok, detail = '') => { results.push(!!ok); console.log((ok ? 'PASS ' : 'FAIL ') + name + (!ok && detail ? `  [${detail}]` : '')); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function base32(s) {
  let bits = '';
  for (const c of s) bits += 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'.indexOf(c).toString(2).padStart(5, '0');
  return Buffer.from(bits.match(/.{8}/g).map((b) => parseInt(b, 2)));
}
let secret = '', lastStep = 0;
async function nextCode() {
  const want = Math.max(Math.floor(Date.now() / 30000), lastStep + 1);        // every code works once
  while (want > Math.floor(Date.now() / 30000) + 1) await sleep(1000);
  lastStep = want;
  const msg = Buffer.alloc(8); msg.writeBigUInt64BE(BigInt(want));
  const mac = createHmac('sha1', base32(secret)).update(msg).digest();
  const off = mac[mac.length - 1] & 15;
  return String((mac.readUInt32BE(off) & 0x7fffffff) % 1000000).padStart(6, '0');
}

const profile = mkdtempSync(join(tmpdir(), 'fv-browser-'));
const proc = spawn(browser, ['--headless=new', '--remote-debugging-port=9339', `--user-data-dir=${profile}`, '--ignore-certificate-errors',
  '--no-first-run', '--window-size=1100,900', 'about:blank'], { stdio: 'ignore' });
let ws, seq = 0;
const pending = new Map(), problems = [], sent = new Map(), netfails = [];
const cdp = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++seq; pending.set(id, { resolve, reject }); ws.send(JSON.stringify({ id, method, params }));
});
async function js(expression) {
  const r = await cdp('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.text + ' ' + (r.exceptionDetails.exception?.description || ''));
  return r.result.value;
}
async function until(expression, what, ms = 45000) {
  const end = Date.now() + ms;
  while (Date.now() < end) { if (await js(`!!(${expression})`)) return true; await sleep(250); }
  throw new Error('timed out waiting for ' + what + ': ' + (await js('document.body.innerText.slice(0,400)')));
}
const text = () => js('document.body.innerText');
// helpers that act like a user: find a field by its label, a button by its text
const HELPERS = `window.T = {
  field(label, root) { const l = [...(root || document).querySelectorAll('.field')].find(f => f.querySelector('span') && f.querySelector('span').textContent === label); if (!l) throw new Error('no field ' + label); return l.querySelector('input,select'); },
  fill(label, value) { const i = T.field(label); i.value = value; },
  click(name, root) { const b = [...(root || document).querySelectorAll('button')].find(x => x.textContent.trim() === name && x.offsetParent !== null); if (!b) throw new Error('no button ' + name); b.click(); },
  card(title) { return [...document.querySelectorAll('.card')].find(c => c.querySelector('h2') && c.querySelector('h2').textContent === title); }
};`;
const h = (code) => js(HELPERS + code);
async function answerCode() {
  await until(`document.getElementById('codebox').open`, 'the code box');
  const code = await nextCode();
  await h(`document.getElementById('codeinput').value='${code}'; T.click('Continue', document.getElementById('codebox'));`);
}
async function go(route, title) {
  await js(`location.hash = '${route}'`);
  await until(`[...document.querySelectorAll('.card h2')].some(x => x.textContent === ${JSON.stringify(title)})`, title);
}
async function shot(name, width) {
  if (width) await cdp('Emulation.setDeviceMetricsOverride', { width, height: 800, deviceScaleFactor: 1, mobile: width < 600 });
  await sleep(300);
  const r = await cdp('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true });
  writeFileSync(join(shots, name + '.png'), Buffer.from(r.data, 'base64'));
}

/* the screen as a user sees it: how far the page goes beyond it, and a picture of just the screen */
async function screen(width, height) {
  await cdp('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: width < 600 });
  await sleep(250);
}
const beyond = (width, height) => js(`[document.documentElement.scrollHeight - ${height}, document.documentElement.scrollWidth - ${width}]`);
async function snap(name) {
  const r = await cdp('Page.captureScreenshot', { format: 'png' });
  writeFileSync(join(shots, name + '.png'), Buffer.from(r.data, 'base64'));
}
const SIZES = [[1919, 905], [1366, 768], [390, 844]];

try {
  let target;
  for (let i = 0; i < 60 && !target; i++) {
    await sleep(500);
    try { target = (await (await fetch('http://127.0.0.1:9339/json')).json()).find((t) => t.type === 'page'); } catch { /* not up yet */ }
  }
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((r, j) => { ws.onopen = r; ws.onerror = j; });
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.id) { const p = pending.get(m.id); pending.delete(m.id); if (m.error) p.reject(new Error(m.error.message)); else p.resolve(m.result); return; }
    if (m.method === 'Network.requestWillBeSent') sent.set(m.params.requestId, new URL(m.params.request.url).pathname);
    if (m.method === 'Network.loadingFailed') netfails.push(`${sent.get(m.params.requestId)} ${m.params.errorText}`);
    if (m.method === 'Runtime.exceptionThrown') problems.push(m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text);
    if (m.method === 'Log.entryAdded' && m.params.entry.level === 'error' && m.params.entry.source !== 'network') problems.push(m.params.entry.text);
  };
  await cdp('Runtime.enable'); await cdp('Log.enable'); await cdp('Page.enable'); await cdp('Network.enable');
  await cdp('Page.navigate', { url: link });

  await until(`document.querySelector('form h2') && document.querySelector('form h2').textContent === 'Create the administrator'`, 'the set-up form');
  await h(`T.fill('Choose a user name','boss'); T.fill('Choose a password','browser-test-password'); T.fill('The same password again','browser-test-password'); T.click('Create');`);
  await until(`document.querySelector('.secret')`, 'the two-factor step');
  check('set-up link leads to two-factor, with a QR code', await js(`!!document.querySelector('.qr svg')`));
  secret = (await js(`document.querySelector('.secret').textContent`)).trim();
  await shot('1-two-factor');
  const first = await nextCode();
  await h(`T.fill('Code shown by the app','${first}'); T.click('Confirm');`);
  await until(`document.body.innerText.includes('Step 1: Your first phones')`, 'the wizard after the first set-up');
  check('the wizard opens by itself after the first set-up, with Configure later', (await text()).includes('Configure later'));
  await snap('wizard-first-login');
  await js(`[...document.querySelectorAll('a')].find(a => a.textContent === 'Configure later').click()`);
  await until(`T.card && T.card('Phone system') || [...document.querySelectorAll('h2')].some(x => x.textContent === 'Phone system')`, 'the dashboard');
  check('dashboard shows the phone engine running', (await text()).includes('Running'));
  check('the home page offers a guided start', (await text()).includes('Getting started') && (await text()).includes('Add your first phone'));
  check('the home page offers the first-time setup wizard', (await text()).includes('First-time configuration wizard'));
  await shot('0-home-first-visit');
  for (const [w, ht] of SIZES) {
    await screen(w, ht);
    await go('calls', 'History'); await go('dashboard', 'Phone system'); await sleep(300);
    const [down, side] = await beyond(w, ht);
    check(`new box: Home fits ${w}x${ht} without scrolling`, down <= 0 && side <= 0, `${down} px down, ${side} px sideways`);
    await snap(`home-new-${w}`);
  }
  await cdp('Emulation.clearDeviceMetricsOverride');
  await h(`location.hash = 'wizard'`);
  await until(`document.body.innerText.includes('Step 1: Your first phones')`, 'wizard step 1');
  await h(`T.click('Next: Outside line')`);
  await until(`document.body.innerText.includes('Step 2: Outside phone line')`, 'wizard step 2');
  await h(`T.click('Next: Call routing')`);
  await until(`document.body.innerText.includes('Step 3: How calls are handled')`, 'wizard step 3');
  await h(`T.click('Next: Review')`);
  await until(`document.body.innerText.includes('Step 4: Review and apply')`, 'wizard step 4');
  check('setup wizard walks through all 4 steps', (await text()).includes('Finish setup'));
  await shot('0-wizard');
  await h(`T.click('Back')`); await h(`T.click('Back')`);
  await until(`document.body.innerText.includes('Step 2: Outside phone line')`, 'wizard step 2 again');
  await h(`(() => { const t = T.field('How will you make outside calls?'); t.value = 'sip'; t.dispatchEvent(new Event('change', { bubbles: true })); })()`);
  await h(`T.click('Next: Call routing')`);
  check('the wizard will not go on while needed fields are empty, and marks them', (await text()).includes('Please fill in: Phone company server, User name, Password')
    && await js(`document.querySelectorAll('.field.bad').length === 3 && document.body.innerText.includes('Step 2: Outside phone line')`));
  await go('dashboard', 'Phone system');

  await go('extensions', 'Add a phone');
  await h(`T.fill('Name','Desk'); T.click('Add phone');`);
  await answerCode();
  await until(`[...document.querySelectorAll('h2')].some(x => x.textContent.startsWith('Connect phone'))`, 'the connection details');
  const password = await js(`document.querySelector('.secret').textContent`);
  check('a phone is added and its password shown once', password.length >= 20);
  check('the connection details are all on one card', (await text()).includes('Server (domain)') && (await text()).includes(':5060'));
  check('the server shown is one a phone can use', !(await js(`document.querySelector('.detail .mono').textContent`)).startsWith('127.'));
  await shot('5-connect-phone');
  check('a new phone has voicemail, and its PIN is shown once', (await text()).includes('Voicemail PIN') && (await text()).includes('*97'));
  if (instance) {
    const out = execFileSync('wsl', ['-d', instance, '--', 'python3', '-B', '/mnt/d/Projects/fusionvoice/tests/e2e/register_check.py', '1001', password]).toString().trim();
    check('a phone logs in with the password from the page', out.endsWith('200'), out);
  }
  await js(`location.hash='dashboard'`); await go('extensions', 'Your phones');
  check('the password is gone after leaving the page', !(await text()).includes(password));

  await go('inbound', 'Who rings when a call comes in');
  await h(`T.click('Add a rule');`);
  await h(`T.fill('Name','Everyone'); [...document.querySelectorAll('.checks input')][0].checked = true; T.click('Save');`);
  await until(`document.body.innerText.includes('Saved.')`, 'the saved rule');
  check('an incoming rule is added without a code', (await text()).includes('Everyone'));

  await go('trunks', 'Lines to the outside world');
  await h(`T.click('Add a line');`);
  const pick = (id) => h(`(() => { const p = T.field('Phone company'); p.value = '${id}'; p.dispatchEvent(new Event('change', { bubbles: true })); })()`);
  await pick('telnyx');
  check('choosing a provider fills the server and port', await h(`T.field('Server').value + ' ' + T.field('Name').value + ' ' + T.field('Port').value`) === 'sip.telnyx.com Telnyx 5060');
  await h(`document.querySelector('.pick[title^="Jio"]').click()`);
  check('the Jio tile fills a bridge line with its port', await h(`T.field('How it connects').value + ' ' + T.field('Port').value + ' ' + T.field('Where the helper program puts the caller number').value + ' ' + T.field('Second port the helper program calls on (0 = none)').value`) === 'bridge 5070 X-Jio-Caller 5560');
  check('the chosen tile is marked', await js(`document.querySelector('.pick[aria-pressed="true"]').title.startsWith('Jio')`));
  await snap('provider-tiles');
  await h(`T.fill('Server','my.example.com');`); await pick('');
  check('manual leaves what was typed', await h(`T.field('Server').value`) === 'my.example.com');
  await h(`T.fill('Name','Test line'); T.fill('How it connects','bridge'); T.fill('Server','127.0.0.1'); T.fill('Port','5099'); T.click('Save');`);
  await answerCode();
  await until(`document.body.innerText.includes('Saved.')`, 'the saved line');
  check('a line is added', (await text()).includes('127.0.0.1:5099'));

  await go('outbound', 'Calling outside numbers');
  await h(`T.click('Add a rule');`);
  await h(`T.fill('Name','Mobiles'); T.fill('Which numbers?','in-mobile'); T.click('Save');`);
  await answerCode();
  await until(`document.body.innerText.includes('Saved.')`, 'the ready-made rule');
  check('a ready-made choice makes a rule without writing a pattern', (await text()).includes('Indian mobile numbers'));
  await h(`T.click('Add a rule');`);
  await h(`T.fill('Name','Local'); T.fill('Which numbers?','custom'); T.fill('Number pattern','_0X.'); T.click('Save');`);
  await answerCode();
  await until(`document.body.innerText.includes('_0X.')`, 'the saved outgoing rule');
  check('an outgoing rule is added', (await text()).includes('_0X.'));

  await go('dashboard', 'Phone system'); await go('outbound', 'Calling outside numbers');
  await h(`T.click('Add a rule');`);
  await h(`T.fill('Name','<img src=x onerror=alert(1)>'); T.fill('Which numbers?','one'); T.fill('The number','911'); T.click('Save');`);
  await answerCode();
  await until(`document.querySelector('.note.bad')`, 'the refusal');
  check('a hostile name is refused and shown as text', await js(`!document.querySelector('main img') && document.querySelector('.note.bad').textContent.length > 0`));

  await go('groups', 'Ring groups');
  await h(`T.click('Add a ring group');`);
  await h(`T.fill('Name','Sales'); [...document.querySelectorAll('.checks input')][0].checked = true; T.click('Save');`);
  await until(`document.body.innerText.includes('Saved.')`, 'the saved ring group');
  check('a ring group is added', (await text()).includes('2001') && (await text()).includes('all together'));

  await go('queues', 'Call queues');
  await h(`T.click('Add a queue');`);
  await h(`T.fill('Name','Support'); [...document.querySelectorAll('.checks input')][0].checked = true; T.click('Save');`);
  await until(`document.body.innerText.includes('Saved.')`, 'the saved queue');
  check('a call queue is added', (await text()).includes('3001') && (await text()).includes('Support'));

  await go('conferences', 'Conference rooms');
  await h(`T.click('Add a room');`);
  await h(`T.fill('Name','Team meeting'); T.fill('Room PIN (optional)','2468'); T.click('Save');`);
  await until(`document.body.innerText.includes('Saved.')`, 'the saved conference room');
  check('a conference room is added', (await text()).includes('4001') && (await text()).includes('PIN 2468'));

  await go('hours', 'Office hours');
  await h(`T.click('Add office hours');`);
  await h(`T.fill('When open, the call goes to','group:2001'); T.fill('When closed, the call goes to','ext:1001'); T.click('Save');`);
  await until(`document.body.innerText.includes('Saved.')`, 'the saved office hours');
  check('office hours are added', (await text()).includes('09:00-17:00') && (await text()).includes('ring group 2001'));

  await go('ivrs', 'Voice menus');
  await h(`T.click('Add a menu');`);
  await h(`T.fill('Name','Main menu'); document.querySelector('.ivr-row input').value = 'Sales'; document.querySelector('.ivr-row select[aria-label="Destination"]').value = 'group:2001'; T.click('Save');`);
  await until(`document.body.innerText.includes('Saved.')`, 'the saved menu');
  check('an IVR menu is added', (await text()).includes('Main menu') && (await text()).includes('Press 1: Sales'));
  await shot('5-ivrs');

  await go('inbound', 'Who rings when a call comes in');
  await h(`T.click('Edit');`);
  await h(`T.fill('Send the call to','time:office-hours'); T.click('Save');`);
  await until(`document.body.innerText.includes('Saved.')`, 'the rule pointing to office hours');
  check('an incoming rule can send calls to office hours', (await text()).includes('office hours: Office hours'));

  await go('groups', 'Ring groups');
  await h(`T.click('Delete');`);
  await until(`document.getElementById('confirmbox').open`, 'the question before deleting');
  check('deleting asks first, in plain words', await js(`document.getElementById('confirmtext').textContent.startsWith('Delete ring group')`));
  await h(`T.click('Delete', document.getElementById('confirmbox'));`);
  await until(`document.querySelector('.note.bad')`, 'the refusal');
  check('a ring group that is in use cannot be deleted', (await text()).includes('still used by'));

  if (instance) {
    execFileSync('wsl', ['-d', instance, '-u', 'root', '--', 'runuser', '-u', 'asterisk', '--', 'python3', '-B', '/mnt/d/Projects/fusionvoice/tests/e2e/put_message.py', '1001']);
    await go('voicemail', 'Messages');
    check('a voicemail message is listed', (await text()).includes('+910000012345'));
    await h(`T.click('Play');`);
    await until(`document.querySelector('audio') && document.querySelector('audio').duration > 0.5`, 'the recording to load', 20000);
    check('the recording loads in the player', true);
    await shot('6-voicemail');
    await h(`T.click('Delete');`);
    await until(`document.getElementById('confirmbox').open`, 'the question before deleting a message');
    await h(`T.click('Delete', document.getElementById('confirmbox'));`);
    await answerCode();                        // a deleted message cannot be brought back
    await until(`document.body.innerText.includes('No message.')`, 'the empty mailbox');
    check('the message can be deleted on the page', true);
  }

  await go('extensions', 'Your phones');
  await h(`T.click('Edit');`);
  await h(`T.field('Do not disturb: this phone does not ring').checked = true; T.fill('When nobody answers, send calls to','hangup');
    T.field('Record calls on this phone (asks for your six-digit code)').checked = true; T.click('Save');`);
  await answerCode();
  await until(`document.body.innerText.includes('Saved.')`, 'the saved phone options');
  check('do not disturb, forwarding and recording are set on a phone, with a code',
    (await text()).includes('do not disturb') && (await text()).includes('no answer \u2192 hang up') && (await text()).includes('recorded'));
  await shot('9-phone-options');
  await go('dashboard', 'Outside lines'); await go('extensions', 'Your phones');
  await h(`T.click('Edit');`);
  await h(`T.field('Do not disturb: this phone does not ring').checked = false; T.fill('When nobody answers, send calls to','');
    T.field('Record calls on this phone (asks for your six-digit code)').checked = false; T.click('Save');`);
  await until(`document.body.innerText.includes('Saved.')`, 'the options switched off');
  check('and switched off again without a code', !(await text()).includes('do not disturb'));

  for (const [route, title] of [['dashboard', 'Outside lines'], ['calls', 'History'], ['recordings', 'Call recordings'], ['log', 'Technical log (passwords hidden)'], ['settings', 'Settings'],
    ['users', 'Users'], ['account', 'Password'], ['help', 'Set up a phone']]) {
    await go(route, title);
    check(`page ${route} opens`, true);
  }
  await go('settings', 'Updates');
  check('settings show the update card', (await text()).includes('Updates') && (await text()).includes('Install an update file'));
  await shot('7-settings');
  await go('dashboard', 'Outside lines'); await shot('2-dashboard');
  await go('extensions', 'Your phones'); await shot('3-extensions');
  await go('inbound', 'Who rings when a call comes in'); await shot('4-incoming-phone-width', 390);
  check('no sideways scrolling on a phone', await js('document.documentElement.scrollWidth <= window.innerWidth'),
    await js('document.documentElement.scrollWidth + " > " + window.innerWidth'));
  const PAGES = [['dashboard', 'Phone system'], ['extensions', 'Your phones'], ['groups', 'Ring groups'], ['queues', 'Call queues'],
    ['conferences', 'Conference rooms'], ['inbound', 'Who rings when a call comes in'], ['hours', 'Office hours'], ['ivrs', 'Voice menus'],
    ['outbound', 'Calling outside numbers'], ['trunks', 'Lines to the outside world'], ['calls', 'History'], ['voicemail', 'Messages'],
    ['recordings', 'Call recordings'], ['users', 'Users'], ['settings', 'Updates'], ['backups', 'Automatic backups'], ['alerts', 'Tell me when'], ['log', 'Changes and logins'],
    ['account', 'Password'], ['help', 'Set up a phone']];
  const sideways = [];
  for (const [w, ht] of SIZES) {
    await screen(w, ht);
    const tall = [];
    for (const [route, title] of PAGES) {
      await go(route, title); await sleep(250);
      const [down, side] = await beyond(w, ht);
      if (down > 0) tall.push(`${route} +${down}`);
      if (side > 0) sideways.push(`${route}@${w} +${side}`);
      if (route === 'dashboard') { check(`Home fits ${w}x${ht} without scrolling`, down <= 0, `${down} px`); await snap(`home-${w}`); }
      if (route === 'settings' || route === 'extensions') await snap(`${route}-${w}`);
    }
    console.log(`INFO ${w}x${ht}: pages that still scroll: ${tall.join(', ') || 'none'}`);
  }
  check('no page scrolls sideways at any of the three sizes', !sideways.length, sideways.join(', '));
  for (const [w, ht] of [[1919, 905], [1670, 699]]) {
    await screen(w, ht);
    await go('dashboard', 'Phone system');
    await go('log', 'Technical log (passwords hidden)');
    const [down] = await beyond(w, ht);
    const [first, second] = await js(`[...document.querySelectorAll('.page > .card')].map(c => { const r = c.getBoundingClientRect(); return [r.top, r.bottom, r.width]; })`);
    check(`log page at ${w}x${ht}: engine log is below the activity, full width, no scrolling`,
      second[0] >= first[1] && Math.abs(first[2] - second[2]) < 2 && down <= 0, `${down} px down`);
    await snap(`log-${w}`);
  }
  await screen(390, 844);
  await go('dashboard', 'Phone system');
  check('phone: the menu is closed at first', await js(`document.getElementById('nav').offsetParent === null`));
  await h(`document.getElementById('menubtn').click()`); await sleep(200);
  check('phone: the Menu button opens every page', await js(`[...document.querySelectorAll('#nav a')].filter(a => a.offsetParent !== null).length >= 17`));
  await snap('menu-390');
  await h(`document.querySelector('#nav a[href="#help"]').click()`);
  await until(`document.getElementById('nav').offsetParent === null`, 'the menu to close');
  check('phone: choosing a page closes the menu', true);
  await go('extensions', 'Your phones'); await h(`T.click('Edit');`); await sleep(300);
  check('editing opens a window over the page', await js(`!!document.querySelector('dialog.editor[open]')`));
  await snap('edit-390');
  await h(`T.click('Cancel');`);
  check('and Cancel closes it', await js(`!document.querySelector('dialog.editor')`));
  await cdp('Emulation.clearDeviceMetricsOverride');

  await h(`T.click('Log out');`);
  await until(`document.querySelector('form h2') && document.querySelector('form h2').textContent === 'Log in'`, 'the login form');
  const again = await nextCode();
  await h(`T.fill('User name','boss'); T.fill('Password','browser-test-password'); T.fill('Six-digit code','${again}'); T.click('Log in');`);
  await until(`!document.getElementById('top').hidden`, 'the logged-in page');
  check('log out and log in again with two-factor', true);

  // backup through the page, change something, restore the file through the page
  await cdp('Page.setDownloadBehavior', { behavior: 'allow', downloadPath: resolve(shots) });
  await cdp('DOM.enable');
  await go('backups', 'Backup and restore');
  await h(`T.fill('Password for the backup file','browser backup words'); T.fill('The same backup password again','browser backup words'); T.click('Download a backup');`);
  await answerCode();
  await until(`document.body.innerText.includes('Backup saved as')`, 'the backup', 60000);
  const file = join(resolve(shots), (await js(`document.body.innerText.match(/fusionvoice-backup-[0-9-]+\.fvbk/)[0]`)));
  for (let i = 0; i < 40 && !existsSync(file); i++) await sleep(250);
  check('a backup is downloaded, encrypted', existsSync(file) && readFileSync(file).subarray(0, 9).toString() === 'FVBACKUP1');
  await shot('8-backup');
  await go('extensions', 'Add a phone');
  await h(`T.fill('Name','After backup'); T.click('Add phone');`);
  await answerCode();
  await until(`document.body.innerText.includes('After backup')`, 'the phone added after the backup');
  await go('backups', 'Backup and restore');
  await js(`document.querySelectorAll('details').forEach(d => d.open = true)`);
  const doc = await cdp('DOM.getDocument', { depth: 1 });
  const input = await cdp('DOM.querySelector', { nodeId: doc.root.nodeId, selector: 'input[type=file][accept=".fvbk"]' });
  await cdp('DOM.setFileInputFiles', { nodeId: input.nodeId, files: [file] });
  await h(`T.fill('Password of that backup file','browser backup words'); T.click('Restore');`);
  await until(`document.getElementById('confirmbox').open`, 'the question before restoring');
  await h(`T.click('Restore', document.getElementById('confirmbox'));`);
  await answerCode();
  await until(`document.querySelector('form h2') && document.querySelector('form h2').textContent === 'Log in'`, 'the login form after restoring', 90000);
  check('after restoring, the page asks to log in again', (await text()).includes('Restored.'));
  const last = await nextCode();
  await h(`T.fill('User name','boss'); T.fill('Password','browser-test-password'); T.fill('Six-digit code','${last}'); T.click('Log in');`);
  await until(`!document.getElementById('top').hidden`, 'the logged-in page');
  await go('extensions', 'Your phones');
  check('what was added after the backup is gone again', !(await text()).includes('After backup') && (await text()).includes('Desk'));
  unlinkSync(file);
  await go('settings', 'Updates');
  check('the settings page offers the update address and the provider addresses', (await text()).includes('Automatic updates')
    && await js(`[...document.querySelectorAll('.field > span')].some(s => s.textContent === 'Where to get updates') && [...document.querySelectorAll('.field > span')].some(s => s.textContent === 'Phone company addresses to let in')`));
  await go('settings', 'Maintenance');
  await js(`document.querySelectorAll('details').forEach(d => d.open = true)`);
  check('updates offer going back to an older version',
    await js(`['Allow going back to an older version (download a backup first)'].every(t => [...document.querySelectorAll('.field span')].some(s => s.textContent === t))`));
  await h(`T.fill('Type ERASE to confirm','erase'); T.click('Erase this box');`);
  await sleep(400);
  check('factory reset needs the word ERASE', (await text()).includes('Type ERASE in capital letters first'));
  await go('backups', 'Automatic backups');
  check('the backup page offers a settings-only file', await js(`[...document.querySelectorAll('.field span')].some(s => s.textContent === 'Settings only: a small file without messages, recordings or call history')`));
  await h(`T.fill('Make a backup by itself','daily'); T.fill('Password for these backup files','nightly backup words'); T.click('Save', T.card('Automatic backups'));`);
  await answerCode();
  await until(`document.body.innerText.includes('Saved on the box. Leave empty to keep it.')`, 'the saved schedule');
  await h(`T.click('Back up now');`);
  await until(`document.body.innerText.includes('Last backup:')`, 'the backup made now', 90000);
  check('a schedule is saved with a code and a backup is made and listed', (await js(`document.querySelectorAll('tbody tr').length`)) >= 1 && (await text()).includes('KB'));
  await shot('10-backups');
  await go('extensions', 'Your phones'); await h(`T.click('Edit');`); await sleep(300);
  check('a phone can have its voicemail e-mailed', await js(`[...document.querySelectorAll('dialog.editor .field span')].some(s => s.textContent === 'E-mail new voicemail to')`));
  check('a phone can be made to use encryption', await js(`[...document.querySelectorAll('dialog.editor .field span')].some(s => s.textContent === 'Encrypted calls: this phone must use TLS and SRTP')`));
  await h(`T.click('Cancel');`);
  await go('alerts', 'Tell me when');
  await h(`T.click('Send a test message');`);
  await sleep(600);
  check('a test message needs a channel first', (await text()).includes('Switch on e-mail or Telegram and save first.'));
  await js(`document.querySelectorAll('details').forEach(d => d.open = true)`);
  await h(`T.field('Send by Telegram').checked = true; T.fill('Bot token','123456789:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA'); T.fill('Your chat number','123456789'); T.click('Save');`);
  await answerCode();
  await until(`document.body.innerText.includes('Saved.')`, 'the saved alert settings');
  check('alert settings are saved and the token is not sent back', !(await js(`document.documentElement.outerHTML`)).includes('123456789:AAAA'));
  await shot('11-alerts');
  check('no script or content-policy errors in the browser', problems.length === 0, problems.slice(0, 3).join(' | '));
} catch (e) {
  check('browser run finished', false, e.message.slice(0, 600));
  console.log('browser problems:', problems.slice(0, 5));
  console.log('failed requests:', netfails.slice(-5));
} finally {
  if (ws) ws.close();
  proc.kill();                     // only the browser this script started
  console.log(`== ${results.filter(Boolean).length}/${results.length} passed`);
  process.exit(results.every(Boolean) ? 0 : 1);
}
