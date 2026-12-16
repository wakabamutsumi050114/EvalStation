// proctor-cut-live.mjs - TEST ONLY: prove proctor_cut really stops the target and
// that cutting one candidate does NOT affect the other one.
//
// It starts two harmless sleeper processes ("candidate A" and "candidate B"),
// registers their pid files, cuts A, and asserts B is still alive. It never touches
// a live candidate: the "candidates" are sleep processes.
import { spawn } from 'node:child_process';
import { writeFileSync, mkdirSync, existsSync, rmSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { apply } from '../proctor-gateway/index.js';

const HERE = dirname(new URL(import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1'));
const proj = dirname(HERE);
const logsDir = join(proj, 'state', 'logs');
mkdirSync(logsDir, { recursive: true });

function alive(pid) {
  try { process.kill(pid, 0); return true; } catch { return false; }
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
function startVictim(name) {
  const p = spawn('powershell', ['-NoProfile', '-Command', 'Start-Sleep 300'], { stdio: 'ignore', windowsHide: true });
  writeFileSync(join(logsDir, 'candidate-' + name + '.pid'), String(p.pid), 'utf8');
  return p;
}

const A = 'exam-cut-a';
const B = 'exam-cut-b';
const victimA = startVictim(A);
const victimB = startVictim(B);
await sleep(500);
console.log('victim A pid=' + victimA.pid + ' alive=' + alive(victimA.pid));
console.log('victim B pid=' + victimB.pid + ' alive=' + alive(victimB.pid));

const ctx = { tools: { handlers: {}, register(def) { this.handlers[def.name] = def; } } };
apply(ctx, {
  projectDir: proj,
  runner: 'wsl',
  wslDistro: 'Ubuntu',
  sessions: [{ id: A, httpPort: 0, debugPort: 0 }, { id: B, httpPort: 0, debugPort: 0 }],
});

const cutA = await ctx.tools.handlers.proctor_cut.execute({ session: A, reason: 'unit test: cut A only' }, {});
await sleep(700);
const aGone = !alive(victimA.pid);
const bAlive = alive(victimB.pid);
console.log('proctor_cut(A):', JSON.stringify(cutA));
console.log('after cut: A alive=' + alive(victimA.pid) + ' B alive=' + bAlive);

const termB = await ctx.tools.handlers.proctor_terminate.execute({ session: B, reason: 'unit test cleanup' }, {});
const markerA = existsSync(join(logsDir, 'terminated-' + A + '.json'));
const markerB = existsSync(join(logsDir, 'terminated-' + B + '.json'));

let pass = 0;
let total = 0;
function check(name, cond) { total++; if (cond) pass++; console.log((cond ? 'PASS' : 'FAIL') + '  ' + name); }
check('proctor_cut(A) returned ok', cutA && cutA.ok === true);
check('A is stopped after cut', aGone);
check('B is NOT affected by cutting A', bAlive);
check('proctor_terminate(B) works independently', termB && termB.ok === true);
check('terminate markers are per session', markerB && !markerA);

try { if (alive(victimA.pid)) victimA.kill(); } catch { /* gone */ }
try { if (alive(victimB.pid)) victimB.kill(); } catch { /* gone */ }
for (const f of [join(logsDir, 'candidate-' + A + '.pid'), join(logsDir, 'candidate-' + B + '.pid'),
  join(logsDir, 'terminated-' + A + '.json'), join(logsDir, 'terminated-' + B + '.json')]) {
  rmSync(f, { force: true });
}
console.log(`\nTOTAL=${total} PASS=${pass} FAIL=${total - pass}`);
process.exit(pass === total ? 0 : 1);
