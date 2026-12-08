import test from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import {
  DEFAULT_FALLBACK_URLS,
  DEFAULT_FRONTEND_PORT,
} from '../src/defaults.mjs';
import {
  loadConnectionConfig,
  normalizeServerURL,
  orderedCandidateUrls,
  probeServer,
  resolveActiveServer,
  saveConnectionConfig,
  shouldBypassProxy,
} from '../src/server-config.mjs';

test('default fallback URLs point to host LAN, Tailscale, and localhost on port 3782', () => {
  assert.deepEqual(DEFAULT_FALLBACK_URLS, [
    'http://192.168.1.36:3782',
    'http://192.168.1.88:3782',
    'http://100.97.172.57:3782',
    'http://127.0.0.1:3782',
  ]);
  assert.equal(DEFAULT_FRONTEND_PORT, 3782);
});

test('normalizeServerURL handles bare IPs, hostnames, explicit ports, and HTTPS origins', () => {
  assert.equal(normalizeServerURL('192.168.1.36'), 'http://192.168.1.36:3782');
  assert.equal(normalizeServerURL('http://192.168.1.36/'), 'http://192.168.1.36:3782');
  assert.equal(normalizeServerURL('100.97.172.57:3782'), 'http://100.97.172.57:3782');
  assert.equal(normalizeServerURL('lijing-20251104'), 'http://lijing-20251104:3782');
  assert.equal(normalizeServerURL('http://192.168.1.36:8080/chat'), 'http://192.168.1.36:8080');
  assert.equal(normalizeServerURL('https://tutor.example.com/chat'), 'https://tutor.example.com');
  assert.equal(normalizeServerURL('http://tutor.example.com'), 'http://tutor.example.com');
  assert.equal(normalizeServerURL(normalizeServerURL('192.168.1.36:80')), 'http://192.168.1.36:80');

  assert.throws(() => normalizeServerURL(''));
  assert.throws(() => normalizeServerURL('ftp://192.168.1.36'));
  assert.throws(() => normalizeServerURL('http://user:pass@192.168.1.36:3782'));
});

test('only private addresses and local names bypass the system proxy', () => {
  assert.ok(shouldBypassProxy('http://127.0.0.1:3782'));
  assert.ok(shouldBypassProxy('http://100.97.172.57:3782'));
  assert.ok(shouldBypassProxy('http://[::1]:3782'));
  assert.ok(shouldBypassProxy('https://server.example.ts.net'));
  assert.equal(shouldBypassProxy('https://100.128.0.1'), false);
  assert.equal(shouldBypassProxy('https://tutor.example.com'), false);
});

test('probe rejects a missing web page and redirects to another origin', async t => {
  const server = http.createServer((req, res) => {
    if (req.url === '/api/settings/ui') {
      res.writeHead(200, { 'Content-Type': 'application/json' }).end('{"theme":"dark","language":"zh"}');
      return;
    }
    res.writeHead(req.url === '/' ? status : 404, headers).end('No local web app');
  });
  let status = 404;
  let headers = { 'Content-Type': 'text/html' };
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(() => server.close());
  const origin = `http://127.0.0.1:${server.address().port}`;
  assert.equal((await probeServer(origin)).ok, false);
  status = 307;
  headers = { Location: 'https://example.com/' };
  assert.equal((await probeServer(origin)).ok, false);
  headers = { Location: '/chat' };
  assert.equal((await probeServer(origin)).ok, true);
});

test('loadConnectionConfig seeds from portable server.json and saves user overrides', async t => {
  const dir = await mkdtemp(path.join(os.tmpdir(), 'dt-client-test-'));
  t.after(() => rm(dir, { recursive: true, force: true }));

  const userFile = path.join(dir, 'user', 'connection.json');
  const seedFile = path.join(dir, 'server.json');
  await writeFile(
    seedFile,
    JSON.stringify({ mode: 'custom', customUrl: '100.97.172.57' }),
  );

  const fromSeed = await loadConnectionConfig(userFile, seedFile);
  assert.equal(fromSeed.mode, 'custom');
  assert.equal(fromSeed.customUrl, 'http://100.97.172.57:3782');

  await saveConnectionConfig(userFile, {
    mode: 'auto',
    customUrl: '192.168.1.88',
    lastConnectedUrl: 'http://100.97.172.57:3782',
  });
  const saved = await loadConnectionConfig(userFile, seedFile);
  assert.equal(saved.mode, 'auto');
  assert.equal(saved.customUrl, 'http://192.168.1.88:3782');
  // lastConnectedUrl moves to the front of candidate order in auto mode
  assert.equal(orderedCandidateUrls(saved)[0], 'http://100.97.172.57:3782');
});

test('resolveActiveServer skips unreachable hosts and connects to healthy DeepTutor server', async t => {
  const server = http.createServer((req, res) => {
    if (req.url === '/api/settings/ui') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ theme: 'dark', language: 'zh', response_language: 'zh' }));
      return;
    }
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
    res.end('<!doctype html><html><body>DeepTutor</body></html>');
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(() => server.close());

  const liveUrl = `http://127.0.0.1:${server.address().port}`;
  const attempts = [];
  const result = await resolveActiveServer(
    {
      mode: 'auto',
      fallbackUrls: ['http://127.0.0.1:1', liveUrl],
    },
    {
      timeoutMs: 800,
      onAttempt: info => attempts.push(info.url),
    },
  );

  assert.equal(result.ok, true);
  assert.equal(result.origin, liveUrl);
  assert.equal(result.ui.theme, 'dark');
  assert.equal(result.ui.language, 'zh');
  assert.deepEqual(attempts, ['http://127.0.0.1:1', liveUrl]);

  const directProbe = await probeServer(liveUrl, { timeoutMs: 800 });
  assert.equal(directProbe.ok, true);
});
