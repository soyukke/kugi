'use strict';
try {
const fs = require('node:fs');
const path = require('node:path');
const cp = require('node:child_process');
const [mode, location, pkg, version, registry, scripts, ...bins] = process.argv.slice(1);
const spec = {name: 'kugi-npm-environment', version: '1.0.0', private: true, dependencies: {[pkg]: version}};
const runtimePrefix = process.env.KUGI_NPM_RUNTIME_PATH || '';
const runtime = {node: process.version, providers: runtimePrefix.split(path.delimiter).filter(Boolean).map(dir => path.basename(path.dirname(dir)))};
const validateRuntime = lock => {
  if (JSON.stringify(lock.kugiRuntime) !== JSON.stringify(runtime)) throw new Error('npm runtime changed; run kugi lock');
};
const quote = value => "'" + value.replaceAll("'", "'\\''") + "'";
const npm = (cwd, args) => {
  const cache = path.join(cwd, '.kugi-npm-cache');
  const result = cp.spawnSync('npm', [...args, '--cache=' + cache, '--no-audit', '--no-fund', '--update-notifier=false', '--package-lock=true', '--lockfile-version=3', '--global=false', '--workspaces=false', '--bin-links=true', '--install-strategy=hoisted', '--include=dev', '--include=optional', '--include=peer', '--ignore-scripts=' + (mode === 'lock' || scripts !== 'true'), ...(registry ? ['--registry=' + registry] : [])], {cwd, stdio: ['ignore', 'ignore', 1], env: {...process.env, NODE_OPTIONS: ''}});
  fs.rmSync(cache, {recursive: true, force: true});
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error('npm failed');
};
const validate = lock => {
  if (lock.lockfileVersion !== 3 || lock.packages?.['']?.dependencies?.[pkg] !== version || lock.packages?.['node_modules/' + pkg]?.version !== version) throw new Error('invalid npm lock');
  for (const [name, entry] of Object.entries(lock.packages)) {
    if (!name) continue;
    if (name.startsWith('/') || name.split('/').includes('..')) throw new Error('invalid npm package path');
    if (entry.inBundle) continue;
    if (entry.link || !/^https?:/.test(entry.resolved || '') || !/^sha(256|384|512)-/.test(entry.integrity || '')) throw new Error('npm dependencies require registry URLs and integrity');
  }
};
if (mode === 'lock') {
  const dir = fs.mkdtempSync(location + '.npm-');
  try {
    fs.writeFileSync(path.join(dir, 'package.json'), JSON.stringify(spec));
    npm(dir, ['install', '--package-lock-only', '--ignore-scripts=true']);
    const lock = JSON.parse(fs.readFileSync(path.join(dir, 'package-lock.json')));
    validate(lock);
    lock.kugiRuntime = runtime;
    fs.writeFileSync(location, JSON.stringify(lock));
  } finally {
    fs.rmSync(dir, {recursive: true, force: true});
  }
} else if (mode === 'stage') {
  const [payload, ...mappings] = bins;
  const lock = JSON.parse(fs.readFileSync(payload));
  validate(lock);
  validateRuntime(lock);
  fs.mkdirSync(location, {recursive: true});
  fs.writeFileSync(path.join(location, 'package.json'), JSON.stringify(spec));
  fs.writeFileSync(path.join(location, 'package-lock.json'), JSON.stringify(lock));
  npm(location, ['ci']);
  fs.mkdirSync(path.join(location, 'bin'));
  const stagingRoot = fs.realpathSync(location);
  const packageRoot = fs.realpathSync(path.join(stagingRoot, 'node_modules', pkg));
  if (!packageRoot.startsWith(stagingRoot + path.sep)) throw new Error('npm package escapes staging root');
  const manifest = JSON.parse(fs.readFileSync(path.join(packageRoot, 'package.json')));
  const commands = typeof manifest.bin === 'string' ? {[pkg.split('/').pop()]: manifest.bin} : manifest.bin;
  for (const mapping of mappings) {
    const [source, dest] = mapping.split(':');
    if (!commands || !Object.hasOwn(commands, source)) throw new Error('missing npm bin: ' + source);
    const target = fs.realpathSync(path.resolve(packageRoot, commands[source]));
    if (!target.startsWith(packageRoot + path.sep)) throw new Error('npm bin escapes package');
    const relative = path.relative(stagingRoot, target);
    if (!relative || path.isAbsolute(relative) || relative.split(path.sep).includes('..')) throw new Error('npm bin escapes staging root');
    const launcher = '#!/bin/sh\n' + (runtimePrefix ? 'export PATH=' + quote(runtimePrefix) + '"$PATH"\n' : '') + 'self=$0\nwhile [ -L "$self" ]; do\n link=$(readlink "$self") || exit 1\n case "$link" in /*) self=$link;; *) self=$(dirname "$self")/$link;; esac\ndone\nbase=$(CDPATH= cd -- "$(dirname -- "$self")/.." && pwd) || exit 1\nexec "$base"/' + quote(relative) + ' "$@"\n';
    fs.writeFileSync(path.join(location, 'bin', dest), launcher, {mode: 0o755});
  }
} else if (mode === 'check') {
  validateRuntime(JSON.parse(fs.readFileSync(path.join(location, 'package-lock.json'))));
} else {
  throw new Error('invalid npm operation');
}

} catch (error) { console.log(error.stack); process.exitCode = 1; }
