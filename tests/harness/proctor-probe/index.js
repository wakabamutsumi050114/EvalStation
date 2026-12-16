// dsh-proctor-probe - TEST ONLY: drive the proctor tools through their real
// definitions (gateway -> wsl -> examctl status/cat) on a live sandbox.
//
// Registers no tool. Reads the candidate's status/answer file/audit trail, writes
// one info flag, records everything and exits.
import { existsSync, mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

export const name = 'proctor-probe';
export const inject = ['tools'];

const OUT_DIR = process.env.EXAM_PROBE_OUT || join(process.cwd(), 'tests', 'harness', 'out');
const OUT_FILE = join(OUT_DIR, 'proctor-result.json');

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
    const wanted = ['proctor_status', 'proctor_read', 'proctor_audit', 'proctor_flag'];
    let attempts = 0;
    const present = () => wanted.filter((n) => { try { return !!tools.get(n); } catch { return false; } });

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
        if (present().length < wanted.length) {
            if (attempts > 240) {
                clearInterval(tick);
                writeOut({ phase: 'timeout', attempts, present: present() });
                process.exit(2);
            }
            return;
        }
        clearInterval(tick);
        const status = await run('proctor_status', {});
        const read = await run('proctor_read', { path: '/workspace/answer.md' });
        const audit = await run('proctor_audit', {});
        const flag = await run('proctor_flag', {
            code: 'MIGRATION_TEST',
            severity: 'info',
            note: 'target acceptance - proctor read path works',
            evidence: 'proctor_read /workspace/answer.md',
        });
        writeOut({
            phase: 'done',
            at: new Date().toISOString(),
            attempts,
            tools: present(),
            results: { status, read, audit, flag },
        });
        process.exit(0);
    }, 250);

    setTimeout(() => {
        if (!existsSync(OUT_FILE)) writeOut({ phase: 'boot', attempts, present: present() });
    }, 1500);
}
