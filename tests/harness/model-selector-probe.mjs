// model-selector-probe.mjs - TEST-ONLY, read-mostly probe for the DSH model picker.
//
// It may click the model/reasoning selectors when --name/--reasoning is given,
// but it never types into the composer, sends a message, or calls a model.
//
//   node model-selector-probe.mjs inspect --debug-port 9231 --match 127.0.0.1:18132 --out <dir>
//   node model-selector-probe.mjs select --debug-port 9231 --match 127.0.0.1:18132 --out <dir> --name DeepSeek-V4-Pro

import { writeFileSync, mkdirSync } from 'node:fs';
import { dirname, join } from 'node:path';

const HERE = dirname(new URL(import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1'));
const args = process.argv.slice(2);
const mode = args[0];
if (!['inspect', 'select'].includes(mode)) {
  throw new Error('usage: model-selector-probe.mjs inspect|select [--debug-port N] [--match text] [--out dir] [--name model]');
}
function opt(name, fallback = '') {
  const i = args.indexOf('--' + name);
  return i >= 0 && i + 1 < args.length ? args[i + 1] : fallback;
}
const port = Number(opt('debug-port', '0'));
const match = opt('match', '127.0.0.1:');
const outDir = opt('out', join(HERE, 'out'));
const wantedModel = opt('name', '').trim();
const modelId = opt('model-id'), badge = opt('badge'), effort = opt('reasoning', opt('effort'));
if (badge && !/^\d{4}$/.test(badge)) throw new Error('Invalid version badge');
if (badge && !modelId) throw new Error('Version checks require --model-id');
if (!port) throw new Error('--debug-port is required');
if (mode === 'select' && !wantedModel) throw new Error('select mode requires --name');
mkdirSync(outDir, { recursive: true });

class Cdp {
  constructor(ws) {
    this.ws = ws;
    this.id = 1;
    this.pending = new Map();
    ws.addEventListener('message', (e) => {
      const m = JSON.parse(e.data);
      if (m.id && this.pending.has(m.id)) {
        const p = this.pending.get(m.id);
        this.pending.delete(m.id);
        if (m.error) p.reject(new Error(m.error.message));
        else p.resolve(m.result);
      }
    });
  }
  send(method, params = {}) {
    const id = this.id++;
    this.ws.send(JSON.stringify({ id, method, params }));
    return new Promise((resolve, reject) => this.pending.set(id, { resolve, reject }));
  }
  async eval(expression) {
    const r = await this.send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) {
      throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
    }
    return r.result?.value;
  }
  async waitFor(expression, timeoutMs = 8000) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      if (await this.eval(expression)) return true;
      await new Promise((r) => setTimeout(r, 50));
    }
    return false;
  }
}

async function target() {
  const deadline = Date.now() + 10000;
  while (Date.now() < deadline) {
    try {
      const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
      const pages = list.filter((t) => t.type === 'page' && t.webSocketDebuggerUrl);
      const page = pages.find((t) => t.url.includes(match));
      if (page) return page;
    } catch {}
    await new Promise((r) => setTimeout(r, 100));
  }
  throw new Error(`no DevTools page target on port ${port}`);
}

async function attach() {
  const t = await target();
  const ws = new WebSocket(t.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener('open', resolve);
    ws.addEventListener('error', reject);
  });
  const cdp = new Cdp(ws);
  await cdp.send('Runtime.enable');
  await cdp.send('Page.enable');
  return cdp;
}

const triggerExpr = `(() => {
  const b = Array.from(document.querySelectorAll('button,[role="button"]')).find((el) =>
    (el.getAttribute('aria-label') || '').includes('选择模型'));
  return b ? { text: (b.innerText || '').trim(), aria: b.getAttribute('aria-label'), title: b.getAttribute('title') } : null;
})()`;

async function dismissFirstRun(cdp) {
  return await cdp.eval(`(() => {
    const dialog = document.querySelector('[role="dialog"][aria-label="预览版说明"]');
    if (!dialog) return 'no-dialog';
    const b = Array.from(dialog.querySelectorAll('button')).find((el) =>
      /^(继续|知道了|确定|开始使用)$/.test((el.innerText || '').trim()));
    if (!b) return 'dialog-without-button';
    b.click();
    return 'dismissed';
  })()`);
}

async function clickModelTrigger(cdp) {
  const rect = await cdp.eval(`(() => {
    const b = Array.from(document.querySelectorAll('button,[role="button"]')).find((el) =>
      (el.getAttribute('aria-label') || '').includes('选择模型'));
    if (!b) return null;
    const r = b.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  })()`);
  if (!rect) return false;
  await cdp.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: rect.x, y: rect.y });
  await cdp.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: rect.x, y: rect.y, button: 'left', clickCount: 1 });
  await cdp.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: rect.x, y: rect.y, button: 'left', clickCount: 1 });
  return true;
}

async function openModelMenu(cdp) {
  const before = await cdp.eval(triggerExpr);
  if (!before) throw new Error('model trigger not found');
  let opened = false;
  for (let attempt = 0; attempt < 3; attempt++) {
    const state = await cdp.eval(`(() => {
      const visibleRadio = Array.from(document.querySelectorAll('[role="menuitemradio"]')).some((el) => {
        const r = el.getBoundingClientRect();
        return r.width > 40 && r.height > 14;
      });
      const modelItemOpen = Array.from(document.querySelectorAll('[role="menuitem"]'))
        .some((el) => /^模型/.test((el.innerText || '').trim()));
      return { visibleRadio, modelItemOpen };
    })()`);
    if (state.visibleRadio) return;
    if (state.modelItemOpen) { opened = true; break; }
    await cdp.waitFor(`(() => {
      const b = Array.from(document.querySelectorAll('button,[role="button"]')).find((el) =>
        (el.getAttribute('aria-label') || '').includes('选择模型'));
      return b && b.getAttribute('aria-expanded') === 'false';
    })()`);
    if (attempt === 1) {
      await cdp.eval(`(() => {
        const b = Array.from(document.querySelectorAll('button,[role="button"]')).find((el) =>
          (el.getAttribute('aria-label') || '').includes('选择模型'));
        if (b) b.focus();
      })()`);
      await cdp.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13 });
      await cdp.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13 });
    } else {
      await clickModelTrigger(cdp);
    }
    opened = await cdp.waitFor(`(() => {
      const radio = Array.from(document.querySelectorAll('[role="menuitemradio"]')).some((el) => {
        const r = el.getBoundingClientRect();
        return r.width > 40 && r.height > 14;
      });
      const item = Array.from(document.querySelectorAll('[role="menuitem"]'))
        .some((el) => /^模型/.test((el.innerText || '').trim()));
      return radio || item;
    })()`, 5000);
    if (opened) break;
  }
  if (!opened) throw new Error('model/reasoning menu did not open');
  if (await cdp.eval(`(() => Array.from(document.querySelectorAll('[role="menuitemradio"]'))
    .some((el) => { const r = el.getBoundingClientRect(); return r.width > 40 && r.height > 14; }))()`)) return;
  await cdp.eval(`(() => {
    const el = Array.from(document.querySelectorAll('[role="menuitem"]'))
      .find((item) => /^模型/.test((item.innerText || '').trim()));
    if (el) el.click();
  })()`);
  const ready = await cdp.waitFor(`(() => Array.from(document.querySelectorAll('[role="menuitemradio"]'))
    .some((el) => { const r = el.getBoundingClientRect(); return r.width > 40 && r.height > 14; }))()`);
  if (!ready) throw new Error('model radio list did not appear');
}

async function modelItems(cdp) {
  return await cdp.eval(`Array.from(document.querySelectorAll('[role="menuitemradio"]')).map((el) => {
    const r = el.getBoundingClientRect();
    return { text: (el.innerText || '').trim().replace(/\\s+/g, ' '), visible: r.width > 40 && r.height > 14 };
  }).filter((x) => x.visible)`);
}

async function selectModel(cdp, name) {
  const clicked = await cdp.eval(`(() => {
    const target = ${JSON.stringify(name)};
    const version = ${JSON.stringify(badge)};
    const label = version && target.endsWith(' '+version) ? target.slice(0,-version.length-1) : target;
    const matches = Array.from(document.querySelectorAll('[role="menuitemradio"]')).filter((item) => {
      const r = item.getBoundingClientRect();
      const text = (item.innerText || '').trim().replace(/\\s+/g, ' ');
      return r.width > 40 && r.height > 14 && (version ? [label+' '+version, version+' '+label].includes(text) : text===target);
    });
    if (matches.length!==1) return '';
    const el = matches[0];
    el.click();
    return (el.innerText || '').trim();
  })()`);
  if (!clicked) throw new Error(`model not found: ${name}`);
  const selected = await cdp.waitFor(`(() => {
    const b = Array.from(document.querySelectorAll('button,[role="button"]')).find((el) =>
      (el.getAttribute('aria-label') || '').includes('选择模型'));
    if (!b) return false;
    const label=b.getAttribute('aria-label')||'';
    const id=${JSON.stringify(modelId)}, version=${JSON.stringify(badge)}, level=${JSON.stringify(effort)};
    const expected=${JSON.stringify(badge && name.endsWith(' '+badge) ? name.slice(0,-badge.length-1) : name)};
    if (!label.includes(expected)) return false;
    if (id && b.querySelector('[data-model-id]')?.getAttribute('data-model-id')!==id) return false;
    if (version && b.querySelector('[data-tone]')?.innerText?.trim()!==version) return false;
    return !level || label.split(/[，, ]+/).includes(level);
  })()`);
  if (!selected) throw new Error(`model click did not update trigger: ${name}`);
}

const cdp = await attach();
try {
  const dismissed = await dismissFirstRun(cdp);
  await cdp.waitFor(`document.readyState === 'complete' && document.body.innerText.trim().length > 0`);
  const triggerReady = await cdp.waitFor(triggerExpr, 15000);
  if (!triggerReady) {
    if (await cdp.eval("document.body.innerText.includes('waiting for service: workspaces')"))
      throw new Error('WORKSPACE_NOT_READY');
    throw new Error('model trigger did not appear');
  }
  const dismissedAfterReady = await dismissFirstRun(cdp);
  await cdp.waitFor(`!document.querySelector('[role="dialog"][aria-label="预览版说明"]')`, 10000);
  await openModelMenu(cdp);
  const items = await modelItems(cdp);
  if (items.length === 0) throw new Error('model list is empty');
  if (mode === 'select') {
    await selectModel(cdp, wantedModel);
  } else {
    await cdp.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27, nativeVirtualKeyCode: 27 });
    await cdp.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27, nativeVirtualKeyCode: 27 });
  }
  if (mode==='select' && modelId) {
    const observed=await cdp.eval(`(() => {
      const b=Array.from(document.querySelectorAll('button,[role="button"]')).find(el=>(el.getAttribute('aria-label')||'').includes('选择模型'));
      return {modelId:b?.querySelector('[data-model-id]')?.getAttribute('data-model-id')||null,
        badge:b?.querySelector('[data-tone]')?.innerText?.trim()||null,
        text:(b?.innerText||'').trim().replace(/\\s+/g,' ')};
    })()`);
    if(observed.modelId!==modelId || (badge && observed.badge!==badge) || (effort && !observed.text.split(' ').includes(effort)))
      throw new Error('model selection changed after verification');
    writeFileSync(join(outDir,'selected-model.json'), JSON.stringify(observed,null,2)+'\n','utf8');
  }
  const trigger = await cdp.eval(triggerExpr);
  const body = await cdp.eval('document.body.innerText');
  const shot = await cdp.send('Page.captureScreenshot', { format: 'png' });
  const label = mode === 'select' ? 'selected' : 'models';
  writeFileSync(join(outDir, label + '.png'), Buffer.from(shot.data, 'base64'));
  writeFileSync(join(outDir, label + '.txt'), body || '', 'utf8');
  const result = {
    ok: true,
    mode,
    dismissed: dismissedAfterReady === 'no-dialog' ? dismissed : dismissedAfterReady,
    models: items.map((x) => x.text),
    modelCount: items.length,
    requestedModel: wantedModel || null,
    verifiedSelection: mode==='select' ? {modelId:modelId||null,badge:badge||null,effort:effort||null} : null,
    trigger,
    stillUnselected: (body || '').includes('请选择模型'),
    note: 'Selector interaction only; no composer input and no model request was sent.',
  };
  writeFileSync(join(outDir, label + '.json'), JSON.stringify(result, null, 2) + '\n', 'utf8');
  console.log(JSON.stringify(result));
} catch (error) {
  try {
    const body = await cdp.eval('document.body.innerText');
    const shot = await cdp.send('Page.captureScreenshot', { format: 'png' });
    const dom = await cdp.eval(`Array.from(document.querySelectorAll('*')).filter((el) => {
      const text = (el.innerText || '').trim();
      const aria = el.getAttribute('aria-label') || '';
      return text === '请选择模型' || aria.includes('选择模型');
    }).slice(0, 20).map((el) => el.outerHTML).join('\\n')`);
    writeFileSync(join(outDir, 'failure.txt'), String(body || ''), 'utf8');
    writeFileSync(join(outDir, 'failure-dom.html'), String(dom || ''), 'utf8');
    writeFileSync(join(outDir, 'failure.png'), Buffer.from(shot.data, 'base64'));
  } catch {}
  throw error;
} finally {
  cdp.ws.close();
}
