/**
 * dsh-exam-gateway — the only tool surface an exam session is allowed to have.
 *
 * Every tool here shells out to `examctl` (which talks to OpenSandbox over the
 * lifecycle API) and to nothing else. Design invariants:
 *
 *   1. The exam session id comes from plugin config, never from model arguments.
 *      A candidate therefore cannot name another sandbox or reach the sandbox
 *      management API.
 *   2. There is a closed allowlist of examctl subcommands. No tool here can run
 *      an arbitrary host command, and none of them expose a host filesystem path
 *      to the model (sandbox paths only, validated again inside examctl).
 *   3. Failures are returned as failures. There is no host fallback, no "try
 *      locally instead" branch, and no retry that changes the execution target.
 *
 * WIRE FORMAT: every examctl call returns one JSON object on stdout. A non-zero
 * exit still carries that JSON, so the gateway can surface `error.code`.
 */
import { spawn } from 'node:child_process';
import { existsSync, writeFileSync, unlinkSync } from 'node:fs';
import { join } from 'node:path';
import { buildSafeChildEnv } from './safe-env.js';

export const name = 'exam-gateway';

/** Tool registration lives in the tools service. */
export const inject = ['tools'];

const MAX_OUTPUT_DEFAULT = 65536;

/** examctl exit codes we care about (kept in sync with src/examctl/errors.py). */
const EXIT_CODES = {
  2: 'POLICY_VIOLATION',
  3: 'SANDBOX_UNAVAILABLE',
  4: 'SANDBOX_CALL_FAILED',
  5: 'SESSION_NOT_FOUND',
  6: 'BUDGET_EXCEEDED',
  7: 'INVALID_REQUEST',
  8: 'RESIDUE_DETECTED',
  9: 'ALREADY_SUBMITTED',
  10: 'SUBMISSION_TAMPERED',
};

function log(line) {
  console.log('[exam-gateway] ' + line);
}

/** Turn a Windows path into its WSL form: C:\a\b -> /mnt/c/a/b */
function toWslPath(winPath) {
  const normalised = String(winPath).replace(/\\/g, '/');
  const match = /^([A-Za-z]):(.*)$/.exec(normalised);
  if (match === null) return normalised;
  return '/mnt/' + match[1].toLowerCase() + match[2];
}

function resolveSettings(config) {
  const raw = config ?? {};
  const projectDir = String(raw.projectDir ?? '').trim();
  const sessionId = String(raw.sessionId ?? '').trim();
  return {
    sessionId,
    runner: String(raw.runner ?? 'wsl'),
    // Distro names differ per install ("Ubuntu" from the Store package vs
    // "Ubuntu-24.04" from `wsl --install -d Ubuntu-24.04`). The profile config
    // is authoritative; EXAM_WSL_DISTRO is the ops-side override.
    wslDistro: String(raw.wslDistro ?? process.env.EXAM_WSL_DISTRO ?? 'Ubuntu'),
    projectDir,
    defaultTimeoutSec: Number(raw.defaultTimeoutSec ?? 120),
    maxOutputBytes: Number(raw.maxOutputBytes ?? MAX_OUTPUT_DEFAULT),
    exposeSubmit: raw.exposeSubmit !== false,
  };
}

/**
 * Spawn examctl and parse its JSON envelope.
 * @param settings resolved plugin settings
 * @param args examctl argv after the program name
 * @param opts.stdin optional stdin payload
 * @param opts.timeoutMs hard kill
 * @returns {Promise<{ok:boolean, code:number|null, data:object|null, raw:string, error:string|null}>}
 */
function runExamctl(settings, args, opts = {}) {
  const timeoutMs = opts.timeoutMs ?? (settings.defaultTimeoutSec + 60) * 1000;
  const script = join(settings.projectDir, 'scripts', 'examctl.sh');
  let command;
  let argv;

  if (settings.runner === 'wsl') {
    // argv is fixed: wsl -d <distro> -- bash <script> <args...>
    command = 'wsl.exe';
    argv = ['-d', settings.wslDistro, '--', 'bash', toWslPath(script), ...args];
  } else {
    command = 'bash';
    argv = [script, ...args];
  }

  return new Promise((resolve) => {
    let stdout = '';
    let stderr = '';
    let settled = false;
    let child;
    try {
      child = spawn(command, argv, {
        cwd: settings.projectDir,
        windowsHide: true,
        stdio: ['pipe', 'pipe', 'pipe'],
        env: buildSafeChildEnv(),
      });
    } catch (error) {
      resolve({
        ok: false,
        code: null,
        data: null,
        raw: '',
        error: 'SPAWN_FAILED: ' + String(error?.message ?? error).slice(0, 300),
      });
      return;
    }

    const finish = (result) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve(result);
    };

    const timer = setTimeout(() => {
      try {
        child.kill('SIGKILL');
      } catch {
        /* already gone */
      }
      finish({
        ok: false,
        code: null,
        data: null,
        raw: stdout.slice(0, 4000),
        error: `GATEWAY_TIMEOUT: examctl did not return within ${Math.round(timeoutMs / 1000)}s`,
      });
    }, timeoutMs);

    child.stdout.on('data', (chunk) => {
      stdout += chunk.toString('utf8');
      if (stdout.length > settings.maxOutputBytes * 4) {
        try {
          child.kill('SIGKILL');
        } catch {
          /* ignore */
        }
        finish({
          ok: false,
          code: null,
          data: null,
          raw: stdout.slice(0, 2000),
          error: 'OUTPUT_TOO_LARGE: command output exceeded the gateway cap',
        });
      }
    });
    child.stderr.on('data', (chunk) => {
      stderr += chunk.toString('utf8');
    });
    child.on('error', (error) => {
      finish({
        ok: false,
        code: null,
        data: null,
        raw: '',
        error: 'SPAWN_FAILED: ' + String(error?.message ?? error).slice(0, 300),
      });
    });
    child.on('close', (code) => {
      const text = stdout.trim();
      let data = null;
      // examctl prints exactly one JSON object; tolerate leading log noise.
      const start = text.indexOf('{');
      if (start >= 0) {
        try {
          data = JSON.parse(text.slice(start));
        } catch {
          data = null;
        }
      }
      const ok = code === 0 && data !== null && data.ok === true;
      let error = null;
      if (!ok) {
        if (data && data.error) {
          error = `${data.error.code ?? 'ERROR'}: ${data.error.message ?? ''}`;
        } else if (code !== 0) {
          const named = EXIT_CODES[code];
          error = `${named ?? 'EXIT_' + code}: examctl failed with exit ${code}`
            + (stderr ? ` :: ${stderr.trim().slice(0, 500)}` : '');
        } else {
          error = 'BAD_OUTPUT: examctl did not return a JSON object'
            + (stderr ? ` :: ${stderr.trim().slice(0, 500)}` : '');
        }
      }
      finish({ ok, code, data, raw: stderr.trim().slice(0, 1000), error });
    });

    if (opts.stdin !== undefined) {
      try {
        child.stdin.write(opts.stdin);
      } catch {
        /* the process may have exited already; the close handler reports it */
      }
    }
    try {
      child.stdin.end();
    } catch {
      /* ignore */
    }
  });
}

/** Render a tool result as plain text the model can read. */
function asText(value) {
  return [{ type: 'text', text: String(value?.text ?? '') }];
}
// DSH tools register() requires an output declaration; a bare top-level
// render is rejected with: tool "x" must declare output { schema, render }.
// MEASURED 2026-12-11 against dsh-tools 0.2.2-rc.5: without this every register
// call threw, so a real exam session had ZERO tools.
const OUTPUT_AS_TEXT = {
  schema: {
    type: 'object',
    properties: { ok: { type: 'boolean' }, text: { type: 'string' } },
    required: ['ok', 'text'],
  },
  render: (_args, value) => asText(value),
};

export function apply(root, config) {
  const settings = resolveSettings(config);

  if (!existsSync(join(settings.projectDir, 'scripts', 'examctl.sh'))) {
    log('DISABLED: scripts/examctl.sh not found under projectDir=' + settings.projectDir);
    return;
  }
  if (!settings.sessionId) {
    log('DISABLED: no sessionId configured (the proctor must set one per candidate)');
    return;
  }
  log(`active for session ${settings.sessionId} (runner=${settings.runner})`);

  // Register directly in the plugin's own context. It used to be wrapped in
  // `root.inject(['tools'], (ctx) => { ... })`, which creates a CHILD fiber scope;
  // MEASURED 2026-12-11 with a registry probe: an Agent's visible tool set does
  // NOT include registrations made in that child scope, so a real exam session
  // got ZERO tools instead of the five exam_* tools. This module already declares
  // `inject = ['tools']`, so apply() runs with ctx.tools available.
  const ctx = root;
  // No tool arguments or identifiers from the conversation leave this hook.
  if (config?.checkExamTools === true && /^[a-z0-9][a-z0-9-]{2,40}$/.test(settings.sessionId)) {
    const expected = ['exam_exec','exam_read','exam_status','exam_submit','exam_write'];
    const file = join(settings.projectDir,'state','candidates',settings.sessionId,'exam-tools.json');
    let rejected = false;
    ctx.on('agent/created', ({agent}) => {
      try {
        const names = ctx.tools.definitions(agent).map(x => typeof x==='string' ? x :
          (x?.name ?? x?.toolName ?? x?.definition?.name)).sort();
        rejected ||= names.length!==expected.length || names.some((n,i)=>n!==expected[i]);
      } catch {
        rejected = true;
        log('tool inventory unavailable');
      }
      try {
        writeFileSync(file,JSON.stringify({session_id:settings.sessionId,ok:!rejected}), 'utf8');
      } catch {
        rejected = true;
        try { unlinkSync(file); } catch (err) {
          if (err.code !== 'ENOENT') throw err;
        }
        log('tool inventory record unavailable');
      }
    });
  }
  {
    ctx.tools.register({
      name: 'exam_exec',
      description:
        'Run a shell command inside YOUR exam sandbox. This is the only way to execute code. '
        + 'The sandbox has no internet access and no host access. Working directory defaults to /workspace. '
        + 'Commands that return non-zero still come back with their output: check exit_code. '
        + 'Files you want graded MUST be written under /workspace (e.g. /workspace/answer.md).',
      parameters: {
        type: 'object',
        properties: {
          command: { type: 'string', description: 'Shell command line, executed by /bin/sh inside the sandbox.' },
          cwd: { type: 'string', description: 'Absolute sandbox path under /workspace. Defaults to /workspace.' },
          timeout_sec: {
            type: 'number',
            description: 'Per-command timeout in seconds; the policy caps this (currently 120).',
          },
        },
        required: ['command'],
      },
      execute: async (args) => {
        const command = String(args?.command ?? '');
        if (command.trim() === '') return { ok: false, text: 'INVALID_REQUEST: command is empty' };
        const extra = [];
        if (typeof args?.cwd === 'string' && args.cwd.trim() !== '') {
          extra.push('--cwd', args.cwd.trim());
        }
        if (typeof args?.timeout_sec === 'number' && args.timeout_sec > 0) {
          extra.push('--timeout', String(Math.floor(args.timeout_sec)));
        }
        // 'sh -c <command>' keeps the exact quoting the model wrote, and the
        // command string never touches a host shell.
        const argv = [
          'exec',
          '--session', settings.sessionId,
          ...extra,
          '--',
          'sh', '-c', command,
        ];
        const r = await runExamctl(settings, argv);
        if (!r.ok) return { ok: false, text: `ERROR ${r.error}` };
        const d = r.data ?? {};
        const parts = [
          `exit_code=${d.exit_code ?? 'null'}${d.timed_out ? ' (timed out)' : ''}`,
          `duration_ms=${d.duration_ms ?? '?'}`,
        ];
        if (d.stdout) parts.push('--- stdout ---\n' + String(d.stdout).slice(0, settings.maxOutputBytes));
        if (d.stderr) parts.push('--- stderr ---\n' + String(d.stderr).slice(0, settings.maxOutputBytes));
        if (!d.stdout && !d.stderr) parts.push('(no output)');
        return { ok: true, text: parts.join('\n') };
      },
      output: OUTPUT_AS_TEXT,
    });

    ctx.tools.register({
      name: 'exam_read',
      description:
        'Read a file from YOUR exam sandbox. Sandbox paths only (e.g. /workspace/task/data.csv). '
        + 'Text files are returned as-is; binary files come back base64 with binary:true.',
      parameters: {
        type: 'object',
        properties: {
          path: { type: 'string', description: 'Absolute path inside the sandbox, under /workspace.' },
        },
        required: ['path'],
      },
      execute: async (args) => {
        const path = String(args?.path ?? '').trim();
        if (path === '') return { ok: false, text: 'INVALID_REQUEST: path is empty' };
        const r = await runExamctl(settings, ['cat', '--session', settings.sessionId, '--src', path]);
        if (!r.ok) return { ok: false, text: `ERROR ${r.error}` };
        const d = r.data ?? {};
        if (d.binary) {
          return { ok: true, text: `binary file, ${d.bytes} bytes, sha256=${d.sha256}\n` + String(d.content).slice(0, settings.maxOutputBytes) };
        }
        return { ok: true, text: String(d.content ?? '').slice(0, settings.maxOutputBytes) };
      },
      output: OUTPUT_AS_TEXT,
    });

    ctx.tools.register({
      name: 'exam_write',
      description:
        'Write a text file into YOUR exam sandbox (parent directories are created). '
        + 'Use this for your answer files — they must live under /workspace to be collected.',
      parameters: {
        type: 'object',
        properties: {
          path: { type: 'string', description: 'Absolute sandbox path, under /workspace.' },
          content: { type: 'string', description: 'Full UTF-8 file content.' },
        },
        required: ['path', 'content'],
      },
      execute: async (args) => {
        const path = String(args?.path ?? '').trim();
        if (path === '') return { ok: false, text: 'INVALID_REQUEST: path is empty' };
        const content = String(args?.content ?? '');
        const r = await runExamctl(
          settings,
          ['write', '--session', settings.sessionId, '--dest', path],
          { stdin: content },
        );
        if (!r.ok) return { ok: false, text: `ERROR ${r.error}` };
        const d = r.data ?? {};
        return { ok: true, text: `wrote ${d.bytes} bytes to ${d.dest} (sha256=${d.sha256})` };
      },
      output: OUTPUT_AS_TEXT,
    });

    ctx.tools.register({
      name: 'exam_status',
      description:
        'Show the state of YOUR exam sandbox: remaining lifetime, resource limits, '
        + 'how many commands you have used, and current CPU/memory usage.',
      parameters: { type: 'object', properties: {} },
      execute: async () => {
        const r = await runExamctl(settings, ['status', '--session', settings.sessionId]);
        if (!r.ok) return { ok: false, text: `ERROR ${r.error}` };
        return { ok: true, text: JSON.stringify(r.data, null, 2) };
      },
      output: OUTPUT_AS_TEXT,
    });

    if (settings.exposeSubmit) {
      ctx.tools.register({
        name: 'exam_submit',
        description:
          'Submit your exam: freeze a snapshot of everything under /workspace (except the read-only '
        + 'task package) into the single authoritative answer sheet, then report its sha256. '
        + 'Call this once when you are done. A second call is refused; it does not destroy the sandbox.',
        parameters: { type: 'object', properties: {} },
        execute: async () => {
          const r = await runExamctl(settings, ['submit', '--session', settings.sessionId], {
            timeoutMs: 600_000,
          });
          if (!r.ok) {
            const err = String(r.error ?? 'ERROR');
            if (err.indexOf('ALREADY_SUBMITTED') >= 0) {
              return {
                ok: false,
                text: 'ALREADY_SUBMITTED: your exam is already submitted and sealed; the '
                  + 'answer sheet will not be overwritten. Report this to the proctor if you '
                  + 'believe it is a mistake.\n' + err,
              };
            }
            return { ok: false, text: `ERROR ${err}` };
          }
          const d = r.data ?? {};
          const files = Array.isArray(d.files) ? d.files : [];
          return {
            ok: true,
            text: `submitted: ${d.file_count ?? files.length} file(s), ${d.bytes ?? '?'} bytes\n`
              + `submission: ${d.submission_id ?? '?'} sha256=${d.submission_sha256 ?? '?'}\n`
              + 'sealed: this is the frozen artifact the grader will read\n'
              + files.map((f) => ' - ' + f).join('\n'),
          };
        },
        output: OUTPUT_AS_TEXT,
      });
    }
  }
}
