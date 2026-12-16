// dsh-submit-probe - TEST ONLY: prove a real DSH process can finish a candidate
// flow with the exam gateway: write -> read -> status -> exam_submit (export).
//
// The probe registers no tool. It waits until the gateway's five tools exist,
// drives them through their real definitions (gateway -> wsl -> examctl -> live
// sandbox), records the answers, then exits so the boot does not stay up.
import { existsSync, mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

export const name = 'submit-probe';
export const inject = ['tools'];

const OUT_DIR = process.env.EXAM_PROBE_OUT || join(process.cwd(), 'tests', 'harness', 'out');
const OUT_FILE = join(OUT_DIR, 'submit-result.json');

function writeOut(payload) {
    try {
        mkdirSync(OUT_DIR, { recursive: true });
        writeFileSync(OUT_FILE, JSON.stringify(payload, null, 2), 'utf8');
    } catch {
        /* host test reports a missing file */
    }
}

export function apply(ctx) {
    const tools = ctx.tools;
    const wanted = ['exam_status', 'exam_exec', 'exam_write', 'exam_read', 'exam_submit'];
    let attempts = 0;
    const has = () => wanted.filter((n) => { try { return !!tools.get(n); } catch { return false; } });

    const run = async (n, args) => {
        try {
            const def = tools.get(n);
            if (!def) return { ok: false, error: 'tool not registered' };
            const started = Date.now();
            const value = await def.execute(args ?? {}, { signal: new AbortController().signal });
            return { ok: true, ms: Date.now() - started, value };
        } catch (error) {
            return { ok: false, error: String((error && error.message) || error) };
        }
    };

    const tick = setInterval(async () => {
        attempts += 1;
        const present = has();
        if (present.length < wanted.length) {
            if (attempts > 240) {
                clearInterval(tick);
                writeOut({ phase: 'timeout', attempts, present });
                process.exit(2);
            }
            return;
        }
        clearInterval(tick);
        const wrote = await run('exam_write', {
            path: '/workspace/answer.md',
            content: '# Answer\n\nmigration acceptance answer\n',
        });
        const read = await run('exam_read', { path: '/workspace/answer.md' });
        const before = await run('exam_status', {});
        const submit = await run('exam_submit', {});
        const after = await run('exam_status', {});
        writeOut({
            phase: 'done',
            at: new Date().toISOString(),
            attempts,
            tools: present,
            results: { write: wrote, read, status_before: before, submit, status_after: after },
        });
        process.exit(0);
    }, 250);

    setTimeout(() => {
        if (!existsSync(OUT_FILE)) writeOut({ phase: 'boot', attempts, present: has() });
    }, 1500);
}
