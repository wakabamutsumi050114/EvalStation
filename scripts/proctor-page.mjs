// proctor-page.mjs - READ-ONLY observer of a candidate page (used by proctor-gateway).
//
// It never types, clicks or dispatches events: it only reads the DOM and takes a
// screenshot. The proctor gateway spawns it as:
//   node scripts/proctor-page.mjs snap --port 9226 --match 127.0.0.1:56299 --out <dir> --label <name>
import { writeFileSync, mkdirSync } from 'node:fs';
import { join } from 'node:path';

const args = process.argv.slice(2);
const mode = args[0] || 'snap';
function opt(name, fallback = '') {
  const i = args.indexOf('--' + name);
  return i >= 0 && i + 1 < args.length ? args[i + 1] : fallback;
}
const port = Number(opt('port', '9224'));
const match = opt('match', '127.0.0.1:');
const outDir = opt('out', join(process.cwd(), 'tmp', 'proctor-live'));
const label = opt('label', 'snap-' + Date.now());
mkdirSync(outDir, { recursive: true });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

class Cdp {
  constructor(ws) {
    this.ws = ws;
    this.id = 1;
    this.pending = new Map();
    ws.addEventListener('message', (e) => {
      const m = JSON.parse(e.data);
      if (m.id && this.pending.has(m.id)) {
        const { resolve, reject } = this.pending.get(m.id);
        this.pending.delete(m.id);
        if (m.error) reject(new Error(m.error.message));
        else resolve(m.result);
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

async function findPage() {
  for (let i = 0; i < 60; i++) {
    try {
      const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
      const pages = list.filter((t) => t.type === 'page' && t.webSocketDebuggerUrl);
      const page = pages.find((t) => String(t.url).includes(match)) || pages[0];
      if (page) return page;
    } catch { /* not up yet */ }
    await sleep(250);
  }
  throw new Error('no DevTools page on port ' + port + ' matching ' + match);
}

async function main() {
  if (mode !== 'snap') throw new Error('unsupported mode: ' + mode);
  const page = await findPage();
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.addEventListener('open', res); ws.addEventListener('error', rej); });
  const cdp = new Cdp(ws);
  await cdp.send('Runtime.enable');
  await cdp.send('Page.enable');
  const text = (await cdp.eval('document.body ? document.body.innerText : ""')) || '';
  const shot = await cdp.send('Page.captureScreenshot', { format: 'png' });
  const txtPath = join(outDir, label + '.txt');
  const pngPath = join(outDir, label + '.png');
  writeFileSync(txtPath, text, 'utf8');
  writeFileSync(pngPath, Buffer.from(shot.data, 'base64'));
  console.log(JSON.stringify({ ok: true, page: page.url, chars: text.length, txt: txtPath, png: pngPath }));
  process.exit(0);
}

main().catch((error) => {
  console.error('proctor-page: ' + (error && error.message ? error.message : String(error)));
  process.exit(1);
});
