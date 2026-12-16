// Minimal environment for examctl/observer child processes. Provider API keys,
// DSH_HOME, WSLENV, NODE_OPTIONS and arbitrary host variables are not forwarded.
const SAFE_NAMES = [
  'PATH', 'PATHEXT', 'SYSTEMROOT', 'WINDIR', 'SYSTEMDRIVE', 'COMSPEC',
  'USERPROFILE', 'HOMEDRIVE', 'HOMEPATH', 'HOME', 'USERNAME', 'USERDOMAIN',
  'APPDATA', 'LOCALAPPDATA', 'PROGRAMDATA', 'PROGRAMFILES',
  'PROGRAMFILES(X86)', 'PROGRAMW6432', 'TEMP', 'TMP', 'TMPDIR',
  'NUMBER_OF_PROCESSORS', 'OS', 'PROCESSOR_ARCHITECTURE',
  'PROCESSOR_IDENTIFIER', 'PROCESSOR_LEVEL', 'PROCESSOR_REVISION',
  'ELECTRON_RUN_AS_NODE', 'DSH_TELEMETRY_DISABLED', 'EXAM_WSL_DISTRO',
];

const SAFE_SET = new Set(SAFE_NAMES);

export function buildSafeChildEnv(extra = {}) {
  const source = new Map(Object.entries(process.env).map(([name, value]) => [name.toUpperCase(), value]));
  const env = {};
  for (const name of SAFE_NAMES) {
    const value = source.get(name);
    if (value !== undefined) env[name] = value;
  }
  for (const [name, value] of Object.entries(extra)) {
    if (!SAFE_SET.has(name.toUpperCase())) {
      throw new Error('SAFE_ENV_REFUSED: ' + name + ' is not on the exam child allowlist');
    }
    env[name.toUpperCase()] = String(value);
  }
  return env;
}
