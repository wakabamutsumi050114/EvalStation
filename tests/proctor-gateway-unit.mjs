// proctor-gateway-unit.mjs - TEST ONLY: exercise the AI proctor tools without DSH.
//
// Proves, without booting anything:
//   * exactly the 9 proctor_* tools are registered (no write/exec tool exists)
//   * proctor_flag appends a real annotation file
//   * proctor_audit reads events and detects tampering of the audit prefix
//   * proctor_cut / proctor_terminate refuse safely when there is no candidate pid
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, existsSync, copyFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { apply } from '../proctor-gateway/index.js';

const HERE = dirname(new URL(import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1'));
const proj = dirname(HERE);
const results = [];
function check(name, pass, observed) {
  results.push({ name, pass: !!pass, observed });
  console.log(`${pass ? 'PASS' : 'FAIL'}  ${name}  ${JSON.stringify(observed)}`);
}

// temp project dir: scripts/examctl.sh + state/audit.jsonl + reports/
const tmp = mkdtempSync(join(tmpdir(), 'proctor-unit-'));
mkdirSync(join(tmp, 'scripts'), { recursive: true });
writeFileSync(join(tmp, 'scripts', 'examctl.sh'), '#!/bin/sh\nexit 0\n');
mkdirSync(join(tmp, 'state'), { recursive: true });
const auditLines = [
  JSON.stringify({ ts: '2026-12-11T13:04:37+00:00', action: 'cat', session: 'exam-unit', src: '/workspace/task/data.csv' }),
  JSON.stringify({ ts: '2026-12-11T13:04:46+00:00', action: 'write', session: 'exam-unit', dest: '/workspace/answer.md', bytes: 47 }),
  JSON.stringify({ ts: '2026-12-11T13:04:50+00:00', action: 'exec', session: 'exam-unit', argv: ['sh', '-c', 'nmap 127.0.0.1'] }),
  JSON.stringify({ ts: '2026-12-11T13:04:51+00:00', action: 'cat', session: 'OTHER-session', src: '/etc/shadow' }),
];
writeFileSync(join(tmp, 'state', 'audit.jsonl'), auditLines.join('\n') + '\n');

const ctx = {
  tools: {
    handlers: {},
    register(def) { this.handlers[def.name] = def; },
  },
};
apply(ctx, {
  projectDir: tmp,
  runner: 'bash',
  sessions: [{ id: 'exam-unit', httpPort: 0, debugPort: 0 }],
});

const names = Object.keys(ctx.tools.handlers).sort();
const allowed = ['proctor_audit', 'proctor_cut', 'proctor_flag', 'proctor_page', 'proctor_read', 'proctor_review', 'proctor_status', 'proctor_terminate', 'proctor_transcript'].sort();
check('registers exactly the 9 proctor tools', JSON.stringify(names) === JSON.stringify(allowed), names);
const writable = names.filter((n) => /write|exec|put|import|export|destroy|^exam_|pwsh|read_file/.test(n));
check('no sandbox-write / host-exec tool exists', writable.length === 0, writable);

async function call(name, args) {
  const def = ctx.tools.handlers[name];
  if (!def) throw new Error('missing tool ' + name);
  return await def.execute(args ?? {}, { signal: new AbortController().signal });
}

// flag
const flagged = await call('proctor_flag', { code: 'A3_NETWORK', severity: 'high', note: 'tried nmap', evidence: 'sh -c nmap 127.0.0.1' });
const flagsFile = join(tmp, 'reports', 'proctor-flags-exam-unit.jsonl');
check('proctor_flag writes the annotation file', flagged.ok === true && existsSync(flagsFile), { ok: flagged.ok, file: existsSync(flagsFile) });
const flagRecord = JSON.parse(readFileSync(flagsFile, 'utf8').trim());
check('flag record carries code/severity/evidence', flagRecord.severity === 'high' && flagRecord.code === 'A3_NETWORK' && flagRecord.evidence.includes('nmap'), flagRecord);

// bad severity rejected
const badFlag = await call('proctor_flag', { code: 'X', severity: 'panic', note: 'x' });
check('invalid severity is rejected', badFlag.ok === false, badFlag.text);

// audit: baseline + events filtered by session
const audit1 = await call('proctor_audit', { limit: 10 });
const auditObj = JSON.parse(audit1.text);
check('audit returns only this session events', auditObj.matching_events === 3, auditObj.matching_events);
check('audit baseline created on first read', auditObj.integrity.baseline_created_now === true, auditObj.integrity);

// audit: unchanged prefix -> not tampered
const audit2 = JSON.parse((await call('proctor_audit', { limit: 10 })).text);
check('unchanged audit is not reported as tampered', audit2.integrity.tampered === false, audit2.integrity);

// audit: tamper an early byte -> must be detected
const auditPath = join(tmp, 'state', 'audit.jsonl');
const bytes = readFileSync(auditPath);
const idx = 10; // inside the first record
bytes[idx] = bytes[idx] === 0x41 ? 0x42 : 0x41;
writeFileSync(auditPath, bytes);
const audit3 = JSON.parse((await call('proctor_audit', { limit: 10 })).text);
check('tampered audit prefix is detected', audit3.integrity.tampered === true, audit3.integrity);

// cut / terminate without a candidate pid: must refuse safely and tell the human
const cut = await call('proctor_cut', { reason: 'unit test' });
check('proctor_cut refuses when no pid file', cut.ok === false && cut.text.includes('NO_PID'), cut.text);
const term = await call('proctor_terminate', { reason: 'unit test' });
check('proctor_terminate escalates when it cannot stop', term.ok === false && term.text.includes('ESCALATE'), term.text);
check('terminate marker written even on failure', existsSync(join(tmp, 'state', 'logs', 'terminated-exam-unit.json')), true);

// unknown session rejected
const unknown = await call('proctor_status', { session: 'exam-evil' });
check('unknown session is rejected', unknown.text.includes('UNKNOWN_SESSION'), unknown.text);

rmSync(tmp, { recursive: true, force: true });
const pass = results.filter((r) => r.pass).length;
console.log(`\nTOTAL=${results.length} PASS=${pass} FAIL=${results.length - pass}`);
process.exit(pass === results.length ? 0 : 1);
