import base64
import hashlib
import http.server
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading

binary = str(Path(sys.argv[1]).resolve())


def archive(files):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode='w:gz') as tar:
        for name, data in files.items():
            raw = data.encode()
            info = tarfile.TarInfo('package/' + name)
            info.size = len(raw)
            info.mode = 0o755 if name.endswith('.js') or name.startswith('bin/') else 0o644
            tar.addfile(info, io.BytesIO(raw))
    return output.getvalue()


packages = {}
for name in ['mock-dependency', '@mock/cli', 'mock-cli']:
    manifest = {'name': name, 'version': '1.0.0'}
    if name != 'mock-dependency':
        manifest.update(bin={'mock-cli': 'cli.js'}, dependencies={'mock-dependency': '1.0.0'}, scripts={'postinstall': 'node install.js'})
        files = {'cli.js': '#!/usr/bin/env node\nconsole.log(require("mock-dependency"), require("./inner"), process.argv.slice(2).join("|"));', 'inner.js': 'module.exports = "relative";', 'install.js': 'require("fs").writeFileSync("installed", "yes");'}
    else:
        files = {'index.js': 'module.exports = "dependency";'}
    if name == 'mock-cli':
        manifest['bin'] = 'cli.js'
    files['package.json'] = json.dumps(manifest)
    packages[name] = (manifest, archive(files))


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        from urllib.parse import unquote
        name = unquote(self.path).strip('/')
        if name.endswith('.tgz'):
            name = name[:-4]
            body = packages[name][1]
        elif name in packages:
            manifest, content = packages[name]
            manifest = dict(manifest, dist={'tarball': registry + '/' + name + '.tgz', 'integrity': 'sha512-' + base64.b64encode(hashlib.sha512(content).digest()).decode()})
            body = json.dumps({'name': name, 'versions': {'1.0.0': manifest}, 'dist-tags': {'latest': '1.0.0'}}).encode()
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
registry = 'http://127.0.0.1:' + str(server.server_port)
thread = threading.Thread(target=server.serve_forever, daemon=True)
thread.start()
try:
    with tempfile.TemporaryDirectory(prefix='kugi-npm-test-') as tmp:
        root = Path(tmp).resolve()
        if '--symlink-home' in sys.argv[2:]:
            physical = root / 'physical'
            physical.mkdir()
            alias = root / 'alias'
            alias.symlink_to(physical, target_is_directory=True)
            root = alias
            assert root != root.resolve()
        env = dict(os.environ, KUGI_HOME=str(root / 'home'), npm_config_fetch_retries="0", npm_config_cache=str(root / 'cache'), npm_config_userconfig=os.devnull, npm_config_globalconfig=str(root / "empty-global-config"), npm_config_registry=registry)
        work = root / 'work'
        work.mkdir()
        manifest = '[tools.formatter]\nnpm = "@mock/cli"\nversion = "1.0.0"\nbin = ["mock-cli:format"]\nregistry = "' + registry + '"\n'
        (work / 'kugi.toml').write_text(manifest)

        def run(*args, cwd=work, ok=True):
            p = subprocess.run([binary, *args], cwd=cwd, env=env, text=True, capture_output=True)
            assert (p.returncode == 0) == ok, (args, p.stdout, p.stderr)
            return p

        run('lock')
        lock = (work / 'kugi.lock').read_bytes()
        run('sync')
        result = run('exec', '--', 'format', 'a b', 'c')
        assert result.stdout.strip() == 'dependency relative a b|c', result
        entries = list((root / 'home/store').glob('tool-npm-*'))
        assert len(entries) == 1
        entry = entries[0]
        launcher = (entry / 'bin/format').read_text()
        assert "exec \"$base\"/'node_modules/@mock/cli/cli.js'" in launcher, launcher
        assert str(root) not in launcher and str(root.resolve()) not in launcher, launcher
        assert not list((root / 'home/tmp').glob('final-*'))
        assert not (entry / 'node_modules/@mock/cli/installed').exists()
        assert subprocess.check_output([str(entry / 'bin/format'), 'direct'], env=env, text=True).strip() == 'dependency relative direct'
        other = root / 'other'
        other.mkdir()
        (other / 'kugi.toml').write_text(manifest)
        (other / 'kugi.lock').write_bytes(lock)
        shutil.rmtree(entry)
        processes = [subprocess.Popen([binary, 'sync'], cwd=d, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for d in [work, other]]
        for p in processes:
            out, err = p.communicate(timeout=30)
            assert p.returncode == 0, (out, err)
        assert len(list((root / 'home/store').glob('tool-npm-*'))) == 1
        broken = json.loads(lock)
        target = next(iter(broken['tools']['formatter']['targets'].values()))
        target['npm_lock'] += ' '
        shutil.rmtree(entry)
        (work / 'kugi.lock').write_text(json.dumps(broken))
        run('sync', ok=False)
        assert not entry.exists()
        bad_integrity = json.loads(lock)
        integrity_target = next(iter(bad_integrity['tools']['formatter']['targets'].values()))
        payload = json.loads(integrity_target['npm_lock'])
        payload['packages']['node_modules/@mock/cli']['integrity'] = 'sha512-' + base64.b64encode(bytes(64)).decode()
        integrity_target['npm_lock'] = json.dumps(payload)
        integrity_target['sha256'] = hashlib.sha256(integrity_target['npm_lock'].encode()).hexdigest()
        (work / 'kugi.lock').write_text(json.dumps(bad_integrity))
        run('sync', ok=False)
        assert not list((root / 'home/tmp').glob('final-*'))
        (work / 'kugi.lock').write_bytes(lock)
        run('sync')
        (work / 'kugi.toml').write_text(manifest + 'allow_scripts = true\n')
        run('sync', ok=False)
        run('lock')
        run('sync')
        assert any((p / 'node_modules/@mock/cli/installed').exists() for p in (root / 'home/store').glob('tool-npm-*'))
        shutil.rmtree(other)
        run('gc')
        run('exec', '--', 'format')
        node_path = str(Path(shutil.which('node')).resolve())
        npm_path = str(Path(shutil.which('npm')).resolve())
        runtime_tar = archive({'bin/node': '#!/bin/sh\nexec ' + json.dumps(node_path) + ' "$@"\n', 'bin/npm': '#!/bin/sh\nexec ' + json.dumps(npm_path) + ' "$@"\n'})
        packages['runtime'] = ({}, runtime_tar)
        runtime_manifest = manifest + '\n[tools.runtime]\nversion = "1.0.0"\nurl = "' + registry + '/runtime.tgz"\nextract = "all"\nbin = ["node", "npm"]\n'
        (work / 'kugi.toml').write_text(runtime_manifest)
        run('lock', '--tool', 'formatter', '--sync')
        run('exec', '--', 'format', 'managed')
        fake = root / 'fake'
        fake.mkdir()
        for command in ['node', 'npm']:
            script = fake / command
            script.write_text('#!/bin/sh\nexit 95\n')
            script.chmod(0o755)
        original_path = env['PATH']
        env['PATH'] = str(fake) + os.pathsep + original_path
        for cached in (root / 'home/store').glob('tool-npm-*'):
            shutil.rmtree(cached)
        run('sync')
        run('exec', '--', 'format', 'preferred')
        managed_entry = next((root / 'home/store').glob('tool-npm-*'))
        assert subprocess.check_output([str(managed_entry / 'bin/format'), 'direct'], env=env, text=True).strip() == 'dependency relative direct'
        env['PATH'] = original_path
        (work / 'kugi.toml').write_text(runtime_manifest.replace('[tools.runtime]\nversion = "1.0.0"', '[tools.runtime]\nversion = "2.0.0"'))
        run('sync', ok=False)
        for field in ['url = "https://example.invalid/a"', 'mode = "bootstrap"', 'archive = "auto"', 'npm = "another"']:
            (work / 'kugi.toml').write_text(manifest + field + '\n')
            run('lock', ok=False)
        (work / 'kugi.toml').write_text(manifest.replace('@mock/cli', 'mock-cli'))
        run('lock', '--sync')
        run('exec', '--', 'format', 'unscoped')
        shutil.rmtree(work)
        (root / 'kugi.toml').write_text('[store]\nmax_size = "1B"\n')
        run('gc', cwd=root)
        assert not list((root / 'home/store').glob('tool-npm-*'))
        print('npm integration: ok')
finally:
    server.shutdown()
    server.server_close()
    thread.join()
