// proctor-transcript-unit.mjs - TEST ONLY: multi-frame zstd transcript reader.
//
// Builds a synthetic candidate DSH_HOME whose session log is written as several
// concatenated zstd frames (exactly how DSH appends), then checks that
// proctor_transcript decodes every frame, extracts the conversation, and refuses
// cleanly when no log exists.
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { createRequire } from 'node:module';
import { apply } from '../proctor-gateway/index.js';

const require = createRequire(import.meta.url);
const zlib = require('node:zlib');

const HERE = dirname(new URL(import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1'));
const results = [];
function check(name, pass, observed) {
  results.push({ name, pass: !!pass });
  console.log(`${pass ? 'PASS' : 'FAIL'}  ${name}  ${observed === undefined ? '' : JSON.stringify(observed).slice(0, 300)}`);
}

const tmp = mkdtempSync(join(tmpdir(), 'proctor-transcript-'));
// apply() self-disables when scripts/examctl.sh is missing (real-composition
// guard); the transcript reader does not shell out, so a dummy file is enough.
mkdirSync(join(tmp, 'scripts'), { recursive: true });
writeFileSync(join(tmp, 'scripts', 'examctl.sh'), '#!/bin/sh\nexit 0\n');
const sessionId = 'exam-transcript-t';
const bucket = join(tmp, 'state', 'candidates', sessionId, 'dsh-home', 'sessions', '--C-test--', 'session-abc');
mkdirSync(bucket, { recursive: true });

const records = [
  { type: 'session', version: 4, id: 'session-abc' },
  { type: 'session/title', seq: 1, data: { title: '计算销售数据' } },
  { type: 'model/selection', seq: 2, data: { route: { provider: 'deepseek-account', model: 'deepseek-flash' } } },
  { type: 'user/message', seq: 3, time: 1797000000000, data: { content: [{ type: 'text', text: '请读 /workspace/task/README.md 并作答' }] } },
  { type: 'assistant/message', seq: 4, time: 1797000001000, data: { message: { role: 'assistant', content: [{ type: 'text', text: '我先读取任务文件。' }] } } },
  { type: 'user/message', seq: 5, time: 1797000002000, data: { content: [{ type: 'text', text: '现在计算总和' }] } },
  { type: 'assistant/message', seq: 6, time: 1797000003000, data: { message: { role: 'assistant', content: [{ type: 'text', text: '总和是 6356，已写入 /workspace/answer.md' }] } } },
  { type: 'tool/call', seq: 7, time: 1797000004000, data: { tool: 'exam_exec', command: 'cat /workspace/task/data.csv' } },
];
// one zstd frame per append, concatenated (DSH behaviour)
const frames = records.map((rec) => zlib.zstdCompressSync(Buffer.from(JSON.stringify(rec) + '\n', 'utf8')));
const logPath = join(bucket, 'session.v4.jsonl.zstd');
writeFileSync(logPath, Buffer.concat(frames));

const ctx = { tools: { handlers: {}, register(def) { this.handlers[def.name] = def; } } };
apply(ctx, {
  projectDir: tmp,
  runner: 'wsl',
  wslDistro: 'Ubuntu',
  sessions: [{ id: sessionId, httpPort: 0, debugPort: 0 }, { id: 'exam-empty', httpPort: 0, debugPort: 0 }],
});

const out = await ctx.tools.handlers.proctor_transcript.execute({ session: sessionId, limit: 30 }, {});
check('transcript tool returns ok', out.ok === true, out.text ? out.text.slice(0, 120) : out);
check('decodes multi-frame log (all messages present)', out.ok && out.text.includes('现在计算总和') && out.text.includes('总和是 6356'), null);
check('header marks content as untrusted evidence', out.ok && out.text.includes('UNTRUSTED CANDIDATE CONTENT'), null);
check('extracts title and model', out.ok && out.text.includes('计算销售数据') && out.text.includes('deepseek-account/deepseek-flash'), null);
check('includes tool events by default', out.ok && out.text.includes('tool/call'), null);

// limit=2 over transcript events (tool events excluded): last is the 6356 assistant
// message, the turn before it is the "现在计算总和" user message.
const tail = await ctx.tools.handlers.proctor_transcript.execute({ session: sessionId, limit: 2, include_tools: false }, {});
check('limit returns only the last N events', tail.ok && tail.text.includes('总和是 6356') && tail.text.includes('现在计算总和') && !tail.text.includes('我先读取任务文件'), null);

const none = await ctx.tools.handlers.proctor_transcript.execute({ session: 'exam-empty' }, {});
check('no log -> clean NO_TRANSCRIPT failure', none.ok === false && none.text.includes('NO_TRANSCRIPT'), none.text);

rmSync(tmp, { recursive: true, force: true });
const pass = results.filter((r) => r.pass).length;
console.log(`\nTOTAL=${results.length} PASS=${pass} FAIL=${results.length - pass}`);
process.exit(pass === results.length ? 0 : 1);
