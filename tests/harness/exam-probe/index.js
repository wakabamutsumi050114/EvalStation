// dsh-exam-probe - measure the exam Agent's tool surface and prove the tools run.
//
// TEST-ONLY measurement plugin: registers no tool and changes no policy.
//   * on `agent/created`: record the Agent's visible tool set (what the model is
//     offered) via tools.definitions(agent) / tools.schemas(agent);
//   * if tmp\probe-exec.flag exists: poll until the gateway tools are registered,
//     call exam_status and exam_exec through their real definitions (gateway ->
//     wsl -> examctl -> live sandbox), write the results, then exit the process
//     so a web-profile boot does not stay up forever.
import { existsSync, mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

export const name = 'exam-probe';
export const inject = ['tools', 'agents'];

// The probe is copied into a profile's node_modules, so a relative import path
// would be wrong. Resolve the output dir from EXAM_PROBE_OUT (set by the harness
// scripts) and fall back to <cwd>/tests/harness/out; never hardcode the project
// path, so the project can be moved.
const OUT_DIR = process.env.EXAM_PROBE_OUT || join(process.cwd(), 'tests', 'harness', 'out');
const OUT_FILE = join(OUT_DIR, 'tool-registry.json');
const EXEC_FLAG = join(OUT_DIR, 'probe-exec.flag');

const capturedAgents = [];
let lastSnapshot = null;

function safe(fn, fallback) {
  try {
    return fn();
  } catch {
    return fallback;
  }
}

function toolName(entry) {
  if (typeof entry === 'string') return entry;
  if (!entry || typeof entry !== 'object') return String(entry);
  if (typeof entry.name === 'string') return entry.name;
  if (entry.toolName) return String(entry.toolName);
  if (entry.definition && typeof entry.definition.name === 'string') return entry.definition.name;
  return JSON.stringify(entry).slice(0, 120);
}

function writeOut(payload) {
  try {
    mkdirSync(OUT_DIR, { recursive: true });
    writeFileSync(OUT_FILE, JSON.stringify(payload, null, 2), 'utf8');
  } catch {
    /* the host test reports a missing file */
  }
}

export function apply(ctx) {
  const tools = safe(() => ctx.tools, null);
  const agentService = safe(() => ctx.agents, null);
  const registered = [];
  const proto = tools ? Object.getPrototypeOf(tools) : null;
  if (proto && typeof proto.register === 'function') {
    try {
      const original = proto.register;
      Object.defineProperty(proto, 'register', {
        configurable: true,
        writable: true,
        value: function patchedRegister(definition, options) {
          try {
            registered.push(toolName(definition));
          } catch {
            /* never break registration because of the probe */
          }
          return original.call(this, definition, options);
        },
      });
    } catch {
      /* prototype capture is best-effort */
    }
  }
  const toolList = (scope) => safe(() => (tools ? tools.definitions(scope).map(toolName) : null), 'error');

  const snapshot = (phase, extra) => {
    const live = safe(() => (agentService ? agentService.list() : []), []);
    const payload = {
      phase,
      at: new Date().toISOString(),
      ...extra,
      registered: registered.slice(),
      globalDefinitions: toolList(undefined),
      agents: Array.isArray(live)
        ? live.map((agent) => ({ id: safe(() => agent.id, null), definitions: toolList(agent) }))
        : 'error',
      capturedAgents,
    };
    lastSnapshot = payload;
    writeOut(payload);
  };

  // --- tool surface ---------------------------------------------------------
  safe(() => ctx.on('agent/created', ({ agent }) => {
    capturedAgents.push({ id: safe(() => agent.id, null), definitions: toolList(agent) });
    snapshot('agent-created', {});
  }), null);
  setTimeout(() => snapshot('timed'), 900);
  setTimeout(() => snapshot('timed-2s'), 2000);

  // --- execution proof (flag-gated) ----------------------------------------
  if (existsSync(EXEC_FLAG)) {
    let attempts = 0;
    let busy = false;
    const tick = setInterval(async () => {
      if (busy) return;
      attempts += 1;
      const status = safe(() => (tools ? tools.get('exam_status') : null), null);
      if (!status) {
        if (attempts > 240) {
          clearInterval(tick);
          writeOut({ phase: 'execute-timeout', at: new Date().toISOString(), attempts });
          process.exit(2);
        }
        return;
      }
      busy = true;
      clearInterval(tick);
      const run = async (name, args) => {
        try {
          const definition = tools.get(name);
          if (!definition) return { ok: false, error: 'tool not registered' };
          const started = Date.now();
          const value = await definition.execute(args, { signal: new AbortController().signal });
          return { ok: true, ms: Date.now() - started, value };
        } catch (error) {
          return { ok: false, error: String((error && error.message) || error) };
        }
      };
      const results = {
        exam_status: await run('exam_status', {}),
        exam_exec: await run('exam_exec', { command: 'echo probe-exec-ok; id -u' }),
        exam_write: await run('exam_write', { path: '/workspace/probe-check.md', content: 'probe-write-ok' }),
        exam_read: await run('exam_read', { path: '/workspace/probe-check.md' }),
      };
      writeOut({
        phase: 'execute-probe',
        at: new Date().toISOString(),
        attempts,
        agents: safe(() => (agentService ? agentService.list() : []).map((a) => ({ id: safe(() => a.id, null), definitions: toolList(a) })), 'error'),
        capturedAgents,
        results,
      });
      process.exit(0);
    }, 250);
  }

  process.on('exit', () => {
    if (lastSnapshot && !existsSync(EXEC_FLAG)) {
      writeOut({ ...lastSnapshot, phase: `${lastSnapshot.phase}+exit` });
    }
  });
}
