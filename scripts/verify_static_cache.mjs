import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readdirSync, readFileSync, rmdirSync, rmSync } from 'node:fs';
import http from 'node:http';
import https from 'node:https';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { gunzipSync } from 'node:zlib';

const frontend = fileURLToPath(new URL('../frontend/', import.meta.url));
const dist = join(frontend, 'dist');
const files = readdirSync(join(dist, 'assets')).filter(name => /\.(js|css)$/.test(name));
assert.ok(files.some(name => name.endsWith('.js')) && files.some(name => name.endsWith('.css')));
const docker = (...args) => execFileSync('docker', args, { encoding: 'utf8' }).trim();
const tls = mkdtempSync(join(tmpdir(), 'ops-cache-'));

async function verify(secure) {
  const conf = join(frontend, secure ? 'nginx.production.conf' : 'nginx.conf');
  const port = secure ? '443' : '80';
  const id = docker('run', '-d', '--rm', '--add-host=backend:127.0.0.1',
    '-p', `127.0.0.1::${port}`, '-v', `${conf}:/etc/nginx/conf.d/default.conf:ro`,
    '-v', `${dist}:/usr/share/nginx/html:ro`, '-v', `${tls}:/etc/nginx/tls:ro`, 'nginx:1.27-alpine');
  try {
    docker('exec', id, 'nginx', '-t');
    const localPort = Number(docker('port', id, port).split(':').at(-1));
    const get = (path, headers = {}) => new Promise((resolve, reject) => {
      const request = (secure ? https : http).get({
        host: '127.0.0.1', port: localPort, path, headers, agent: false,
        ...(secure ? { ca: readFileSync(join(tls, 'fullchain.pem')) } : {}),
      }, async response => {
        try {
          const chunks = [];
          for await (const chunk of response) chunks.push(chunk);
          resolve({ status: response.statusCode, headers: response.headers, body: Buffer.concat(chunks) });
        } catch (error) { reject(error); }
      });
      request.setTimeout(5000, () => request.destroy(new Error(`Timeout: ${path}`)));
      request.on('error', reject);
    });
    const immutable = 'public, max-age=31536000, immutable';
    for (const path of ['/', '/index.html', '/app/fallback']) {
      const page = await get(path);
      assert.equal(page.status, 200);
      assert.equal(page.headers['cache-control'], 'no-cache');
      assert.equal(page.headers['x-frame-options'], 'DENY');
      const unchanged = await get(path, { 'If-None-Match': page.headers.etag });
      assert.equal(unchanged.status, 304);
      assert.equal(unchanged.headers['cache-control'], 'no-cache');
    }
    let compressed = 0;
    for (const name of files) {
      const path = `/assets/${name}`;
      const original = readFileSync(join(dist, 'assets', name));
      const headers = { 'Accept-Encoding': 'gzip' };
      const response = await get(path, headers);
      assert.equal(response.status, 200);
      assert.equal(response.headers['cache-control'], immutable, path);
      assert.equal(response.headers['x-content-type-options'], 'nosniff');
      assert.ok(response.headers['content-security-policy']);
      if (original.length >= 1024) {
        assert.equal(response.headers['content-encoding'], 'gzip');
        assert.match(response.headers.vary, /Accept-Encoding/);
        compressed++;
        assert.deepEqual(gunzipSync(response.body), original);
      } else assert.deepEqual(response.body, original);
      const cached = await get(path, { ...headers, 'If-None-Match': response.headers.etag });
      assert.equal(cached.status, 304);
      assert.equal(cached.body.length, 0);
      assert.equal(cached.headers['cache-control'], immutable);
    }
    const range = await get(`/assets/${files[0]}`, { Range: 'bytes=0-7' });
    assert.equal(range.status, 206);
    assert.equal(range.headers['cache-control'], immutable);
    for (const path of ['/assets/no-file-abcdefgh.js', '/assets/no-file.css', '/api/health']) {
      const response = await get(path);
      assert.equal(response.status, path.startsWith('/api/') ? 502 : 404);
      assert.equal(response.headers['cache-control'], undefined);
    }
    console.log({ secure, checked: files.length, compressed, validated: files.length });
  } finally { docker('rm', '-f', id); }
}

try {
  execFileSync(process.env.OPENSSL_PATH || 'openssl', ['req', '-x509', '-newkey', 'rsa:2048',
    '-nodes', '-days', '1', '-subj', '/CN=localhost', '-addext', 'subjectAltName=IP:127.0.0.1',
    '-keyout', join(tls, 'privkey.pem'), '-out', join(tls, 'fullchain.pem')], { stdio: 'pipe' });
  await verify(false);
  await verify(true);
} finally {
  for (const file of ['privkey.pem', 'fullchain.pem']) rmSync(join(tls, file), { force: true });
  rmdirSync(tls);
}
