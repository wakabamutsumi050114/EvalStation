// conv-iso-drive.mjs - TEST-ONLY browser driver for the conversation-isolation check.
//
// This is NOT the proctor observer (proctor-page.mjs is read-only). This script
// deliberately types into a throw-away test page, to create a real conversation
// that we can then try to find from the *other* candidate's page. Never point it
// at a live candidate.
//
//   node conv-iso-drive.mjs launch --url <url> --debug-port 9226 --profile-dir <dir> --out <dir>
//   node conv-iso-drive.mjs send   --debug-port 9226 --text "..." --out <dir> --label a --wait-ms 45000
//   node conv-iso-drive.mjs snap   --debug-port 9226 --out <dir> --label b
//   node conv-iso-drive.mjs close  --debug-port 9226 --out <dir>
import { spawn } from 'node:child_process';
import { writeFileSync, mkdirSync, existsSync, readFileSync, rmSync } from 'node:fs';
import { dirname, join } from 'node:path';

const HERE = dirname(new URL(import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1'));
const EDGE_CANDIDATES = [
  'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
  'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe',
];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const args = process.argv.slice(2);
const mode = args[0];
function opt(name, fallback = '') {
  const i = args.indexOf('--' + name);
  return i >= 0 && i + 1 < args.length ? args[i + 1] : fallback;
}
const outDir = opt('out', join(HERE, 'out'));
mkdirSync(outDir, { recursive: true });
const port = Number(opt('debug-port', '0'));

class Cdp {
  constructor(ws) {
    this.ws = ws; this.id = 1; this.pending = new Map();
    ws.addEventListener('message', (e) => {
      const m = JSON.parse(e.data);
      if (m.id && this.pending.has(m.id)) {
        const { resolve, reject } = this.pending.get(m.id);
        this.pending.delete(m.id);
        if (m.error) reject(new Error(m.error.message)); else resolve(m.result);
      }
    });
  }
  send(method, params = {}) {
    const id = this.id++;
    this.ws.send(JSON.stringify({ id, method, params }));
    return new Promise((res, rej) => this.pending.set(id, { resolve: res, reject: rej }));
  }
  async eval(expression) {
    const r = await this.send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
    return r.result?.value;
  }
}

async function target() {
  // A reused Edge profile can open extra pages (sync dialog, extension home).
  // Always pick the page that points at the exam server we asked for.
  const match = opt('match', '127.0.0.1:');
  for (let i = 0; i < 120; i++) {
    try {
      const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
      const pages = list.filter((t) => t.type === 'page' && t.webSocketDebuggerUrl);
      const page = pages.find((t) => t.url.includes(match)) || pages[0];
      if (page) return page;
    } catch {}
    await sleep(250);
  }
  throw new Error('no DevTools target on port ' + port);
}

async function attach() {
  const t = await target();
  const ws = new WebSocket(t.webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.addEventListener('open', res); ws.addEventListener('error', rej); });
  const cdp = new Cdp(ws);
  await cdp.send('Runtime.enable');
  await cdp.send('Page.enable');
  return cdp;
}

const BODY_TEXT = 'document.body.innerText';

async function dumpText(cdp) {
  return (await cdp.eval(BODY_TEXT)) || '';
}

async function waitInk(cdp, ms) {
  const before = (await dumpText(cdp)).length;
  const deadline = Date.now() + ms;
  let last = before;
  while (Date.now() < deadline) {
    await sleep(1000);
    const now = (await dumpText(cdp)).length;
    if (now > last + 5) last = now;
    // stop early when the page reports it is done (no "思考中/生成中/停止" markers)
    const busy = await cdp.eval(
      `(() => { const t = document.body.innerText; return /思考中|生成中|正在思考|停止生成|Stop/.test(t); })()`,
    );
    if (!busy && now > before + 10) return now - before;
  }
  return last - before;
}

async function dismissFirstRun(cdp) {
  // A fresh DSH_HOME shows the "预览版说明" first-run dialog. Irrelevant to the
  // isolation test, but it traps focus, so click its 继续 button (test page only).
  return await cdp.eval(`(() => {
    const bad = /预览版说明/;
    if (!bad.test(document.body.innerText)) return 'no-dialog';
    const buttons = Array.from(document.querySelectorAll('button'));
    const go = buttons.find((b) => /^(继续|知道了|确定|开始使用)$/.test((b.innerText || '').trim()));
    if (!go) return 'dialog-but-no-button';
    go.click();
    return 'dismissed:' + (go.innerText || '').trim();
  })()`);
}

async function sendMessage(cdp, text) {
  // The composer is the WIDEST visible contenteditable/textarea. Picking the
  // "last" one hit a small help link instead (measured 2026-12-12).
  const focused = await cdp.eval(`(() => {
    const cands = [];
    for (const s of ['[contenteditable="true"]', 'textarea', '[role="textbox"]', 'input[type="text"]']) {
      for (const el of Array.from(document.querySelectorAll(s))) {
        const r = el.getBoundingClientRect();
        const st = getComputedStyle(el);
        if (r.width < 200 || r.height < 20) continue;
        if (st.visibility === 'hidden' || st.display === 'none') continue;
        cands.push({ el, s, area: r.width * r.height, w: r.width, h: r.height });
      }
    }
    cands.sort((a, b) => b.area - a.area);
    const pick = cands[0];
    if (!pick) return { ok: false, candidates: [] };
    pick.el.scrollIntoView({ block: 'center' });
    pick.el.focus();
    const active = document.activeElement === pick.el;
    return {
      ok: true,
      active,
      sel: pick.s,
      size: [Math.round(pick.w), Math.round(pick.h)],
      candidates: cands.map((c) => ({ s: c.s, w: Math.round(c.w), h: Math.round(c.h) })),
    };
  })()`);
  if (!focused || !focused.ok) throw new Error('composer not found: ' + JSON.stringify(focused));
  await cdp.send('Input.insertText', { text });
  await sleep(400);
  const composed = await cdp.eval(`(() => {
    const el = document.activeElement;
    if (!el) return { text: '', active: false };
    return { text: (el.innerText || el.value || '').slice(0, 300), tag: el.tagName, cls: (typeof el.className === 'string' ? el.className : '') };
  })()`);
  if (!composed || !composed.text.includes(text.slice(0, 6))) {
    throw new Error('insertText did not land in the composer: ' + JSON.stringify({ focused, composed }));
  }
  // Enter submits; send keyDown only (a synthetic char event would insert a newline)
  await cdp.send('Input.dispatchKeyEvent', {
    type: 'keyDown',
    key: 'Enter',
    code: 'Enter',
    windowsVirtualKeyCode: 13,
    nativeVirtualKeyCode: 13,
  });
  await cdp.send('Input.dispatchKeyEvent', {
    type: 'keyUp',
    key: 'Enter',
    code: 'Enter',
    windowsVirtualKeyCode: 13,
    nativeVirtualKeyCode: 13,
  });
  await sleep(800);
  const afterEnter = await cdp.eval('document.body.innerText');
  return { focused, submitted: !(afterEnter.includes(text.slice(0, 20))) || afterEnter.length > 0 };
}

if (mode === 'launch') {
  const url = opt('url');
  const profileDir = opt('profile-dir');
  if (!url || !profileDir || !port) throw new Error('need --url --profile-dir --debug-port');
  const edge = EDGE_CANDIDATES.find((p) => existsSync(p));
  if (!edge) throw new Error('msedge.exe not found');
  if (existsSync(profileDir)) rmSync(profileDir, { recursive: true, force: true });
  const child = spawn(edge, [
    '--headless=new',
    '--disable-gpu',
    '--hide-scrollbars',
    '--disable-extensions',
    '--no-first-run',
    '--no-default-browser-check',
    '--window-size=1500,1000',
    `--remote-debugging-port=${port}`,
    `--user-data-dir=${profileDir}`,
    url,
  ], { stdio: 'ignore', detached: true });
  child.unref();
  writeFileSync(join(outDir, `.edge-${port}.pid`), String(child.pid), 'utf8');
  const cdp = await attach();
  for (let i = 0; i < 120; i++) {
    if (await cdp.eval('document.readyState === "complete" && document.body.innerText.trim().length > 0')) break;
    await sleep(500);
  }
  await sleep(2000);
  const png = join(outDir, opt('label', 'launch') + '.png');
  const shot = await cdp.send('Page.captureScreenshot', { format: 'png' });
  writeFileSync(png, Buffer.from(shot.data, 'base64'));
  console.log('LAUNCHED pid=' + child.pid + ' shot=' + png);
  process.exit(0);
}

if (mode === 'close') {
  const f = join(outDir, `.edge-${port}.pid`);
  if (existsSync(f)) {
    try { process.kill(Number(readFileSync(f, 'utf8').trim())); console.log('closed'); } catch (e) { console.log('close: ' + e); }
  } else console.log('no pid file');
  process.exit(0);
}

if (mode === 'send') {
  const textFile = opt('text-file', '');
  const text = textFile ? readFileSync(textFile, 'utf8').trim() : opt('text');
  const label = opt('label', 'send');
  const waitMs = Number(opt('wait-ms', '45000'));
  const cdp = await attach();
  const dismissed = await dismissFirstRun(cdp);
  await sleep(700);
  const before = await dumpText(cdp);
  const focused = await sendMessage(cdp, text);
  const grew = await waitInk(cdp, waitMs);
  const after = await dumpText(cdp);
  writeFileSync(join(outDir, label + '.txt'), after, 'utf8');
  const shot = await cdp.send('Page.captureScreenshot', { format: 'png' });
  writeFileSync(join(outDir, label + '.png'), Buffer.from(shot.data, 'base64'));
  console.log(JSON.stringify({ dismissed, focused, beforeLen: before.length, afterLen: after.length, grew, hasNonce: after.includes(opt('nonce', text.split(' ')[0])) }));
  process.exit(0);
}

if (mode === 'snap') {
  const label = opt('label', 'snap');
  const nonce = opt('nonce', '');
  const cdp = await attach();
  const text = await dumpText(cdp);
  writeFileSync(join(outDir, label + '.txt'), text, 'utf8');
  const shot = await cdp.send('Page.captureScreenshot', { format: 'png' });
  writeFileSync(join(outDir, label + '.png'), Buffer.from(shot.data, 'base64'));
  console.log(JSON.stringify({ len: text.length, nonceFound: nonce ? text.includes(nonce) : null, hasHistoryWord: /历史|搜索会话名称/.test(text) }));
  process.exit(0);
}

if (mode === 'pickmodel') {
  const name = opt('name', '');
  const cdp = await attach();
  // The menu may already be open from a previous call (the trigger toggles).
  const state = await cdp.eval(`(() => {
    const radios = Array.from(document.querySelectorAll('[role="menuitemradio"]')).filter((el) => {
      const r = el.getBoundingClientRect();
      return r.width > 40 && r.height > 14;
    });
    if (radios.length) return { opened: false, radios: radios.length };
    const btn = Array.from(document.querySelectorAll('button')).find((b) => {
      const t = ((b.innerText || '') + ' ' + (b.getAttribute('aria-label') || '') + ' ' + (b.getAttribute('title') || ''));
      return /请选择模型|选择模型/.test(t);
    });
    if (!btn) return { opened: false, error: 'no model trigger' };
    btn.click();
    return { opened: true };
  })()`);
  await sleep(1000);
  const menu = await cdp.eval(`(() => {
    return Array.from(document.querySelectorAll('[role="menuitemradio"],[role="menuitem"],[role="option"]')).map((el) => {
      const r = el.getBoundingClientRect();
      return { t: (el.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 100), role: el.getAttribute('role'), top: Math.round(r.top), left: Math.round(r.left), visible: r.width > 40 && r.height > 14 };
    });
  })()`);
  let clicked = '';
  if (name) {
    clicked = await cdp.eval(`(() => {
      const target = ${JSON.stringify(name)};
      for (const el of Array.from(document.querySelectorAll('[role="menuitemradio"],[role="menuitem"],[role="option"]'))) {
        const r = el.getBoundingClientRect();
        if (r.width < 40 || r.height < 14) continue;
        const t = (el.innerText || '').trim().replace(/\\s+/g, ' ');
        if (t.includes(target)) { el.click(); return t.slice(0, 100); }
      }
      return '';
    })()`);
    await sleep(1200);
  }
  const after = await dumpText(cdp);
  const shot = await cdp.send('Page.captureScreenshot', { format: 'png' });
  writeFileSync(join(outDir, opt('label', 'pickmodel') + '.png'), Buffer.from(shot.data, 'base64'));
  writeFileSync(join(outDir, opt('label', 'pickmodel') + '.txt'), after, 'utf8');
  console.log(JSON.stringify({ state, menu, clicked, selected: (after.match(/(DeepSeek-V[^\n]{0,28})/g) || []).slice(0, 3), stillUnselected: after.includes('请选择模型') }));
  process.exit(0);
}

throw new Error('unknown mode: ' + mode);
