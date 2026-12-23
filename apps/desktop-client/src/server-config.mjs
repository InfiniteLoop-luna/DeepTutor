import http from 'node:http';
import https from 'node:https';
import { randomUUID } from 'node:crypto';
import { mkdir, readFile, rename, rm, writeFile } from 'node:fs/promises';
import { BlockList, isIP } from 'node:net';
import path from 'node:path';
import { DEFAULT_FALLBACK_URLS, DEFAULT_FRONTEND_PORT } from './defaults.mjs';

export const CONFIG_SCHEMA_VERSION = 1;

const privateNetworks = new BlockList();
for (const [network, bits] of [
  ['127.0.0.0', 8], ['10.0.0.0', 8], ['172.16.0.0', 12], ['192.168.0.0', 16],
  ['169.254.0.0', 16], ['100.64.0.0', 10],
]) {
  privateNetworks.addSubnet(network, bits);
}
privateNetworks.addAddress('::1', 'ipv6');
privateNetworks.addSubnet('fc00::', 7, 'ipv6');
privateNetworks.addSubnet('fe80::', 10, 'ipv6');

export function shouldBypassProxy(origin) {
  const host = new URL(origin).hostname.replace(/^\[|\]$/g, '').replace(/\.$/, '');
  const family = isIP(host);
  if (family) return privateNetworks.check(host, family === 6 ? 'ipv6' : 'ipv4');
  return !host.includes('.') || host.endsWith('.local') || host.endsWith('.ts.net');
}

function isBareLanOrIpHost(hostname) {
  if (!hostname) return false;
  if (hostname === 'localhost' || hostname.startsWith('[')) return true;
  if (/^\d{1,3}(?:\.\d{1,3}){3}$/.test(hostname)) return true;
  // Single-label LAN machine hostname like "lijing-20251104" or ".local" mDNS
  if (!hostname.includes('.') || hostname.endsWith('.local')) return true;
  return false;
}

function hasExplicitPortInInput(raw) {
  // Strip scheme if present, then strip path/query/hash
  const withoutScheme = raw.replace(/^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//, '');
  const authority = withoutScheme.split(/[/?#]/, 1)[0] ?? '';
  if (authority.startsWith('[')) {
    const closeIdx = authority.indexOf(']');
    return closeIdx >= 0 && authority.slice(closeIdx + 1).startsWith(':');
  }
  return /:\d+$/.test(authority);
}

/**
 * Normalize a user-supplied server address into a clean HTTP(S) origin.
 * Examples:
 *  - "192.168.1.36"            -> "http://192.168.1.36:3782"
 *  - "http://192.168.1.36"     -> "http://192.168.1.36:3782"
 *  - "100.97.172.57:3782/"     -> "http://100.97.172.57:3782"
 *  - "https://tutor.demo.com"  -> "https://tutor.demo.com"
 *  - "http://tutor.demo.com"   -> "http://tutor.demo.com"
 */
export function normalizeServerURL(rawValue, defaultPort = DEFAULT_FRONTEND_PORT) {
  const raw = String(rawValue ?? '').trim();
  if (!raw) throw new Error('Server URL cannot be empty');

  const hadScheme = /^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//.test(raw);
  const explicitPort = hasExplicitPortInInput(raw);
  const candidate = hadScheme ? raw : `http://${raw}`;

  let parsed;
  try {
    parsed = new URL(candidate);
  } catch {
    throw new Error(`Invalid server URL: ${raw}`);
  }

  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    throw new Error('Server URL must use http:// or https://');
  }
  if (parsed.username || parsed.password) {
    throw new Error('Server URL must not embed credentials');
  }

  // Attach default frontend port when omitted for bare inputs or LAN/IP http hosts.
  if (
    !explicitPort &&
    parsed.protocol === 'http:' &&
    (!hadScheme || isBareLanOrIpHost(parsed.hostname))
  ) {
    parsed.port = String(defaultPort);
  }

  // URL.origin elides :80, which would be mistaken for an omitted LAN port on reload.
  if (explicitPort && parsed.protocol === 'http:' && !parsed.port && isBareLanOrIpHost(parsed.hostname)) {
    return `http://${parsed.hostname}:80`;
  }

  return parsed.origin;
}

export function externalURL(value) {
  try {
    const url = new URL(value);
    return ['https:', 'http:'].includes(url.protocol) && !url.username && !url.password;
  } catch {
    return false;
  }
}

export function defaultConnectionConfig() {
  return {
    schemaVersion: CONFIG_SCHEMA_VERSION,
    mode: 'auto',
    customUrl: DEFAULT_FALLBACK_URLS[0],
    lastConnectedUrl: '',
    fallbackUrls: [...DEFAULT_FALLBACK_URLS],
    recentUrls: [],
  };
}

export function sanitizeConnectionConfig(raw) {
  const base = defaultConnectionConfig();
  if (!raw || typeof raw !== 'object') return base;

  const mode = raw.mode === 'custom' ? 'custom' : 'auto';
  let customUrl = base.customUrl;
  if (typeof raw.customUrl === 'string' && raw.customUrl.trim()) {
    try {
      customUrl = normalizeServerURL(raw.customUrl);
    } catch {
      /* keep default */
    }
  }

  let lastConnectedUrl = '';
  if (typeof raw.lastConnectedUrl === 'string' && raw.lastConnectedUrl.trim()) {
    try {
      lastConnectedUrl = normalizeServerURL(raw.lastConnectedUrl);
    } catch {
      lastConnectedUrl = '';
    }
  }

  const fallbackUrls = [];
  const sourceFallbacks = Array.isArray(raw.fallbackUrls) && raw.fallbackUrls.length > 0
    ? raw.fallbackUrls
    : base.fallbackUrls;
  for (const item of sourceFallbacks) {
    try {
      const normalized = normalizeServerURL(item);
      if (!fallbackUrls.includes(normalized)) fallbackUrls.push(normalized);
    } catch {
      /* ignore invalid entry */
    }
  }
  if (fallbackUrls.length === 0) {
    fallbackUrls.push(...base.fallbackUrls);
  }

  const recentUrls = [];
  if (Array.isArray(raw.recentUrls)) {
    for (const item of raw.recentUrls) {
      try {
        const normalized = normalizeServerURL(item);
        if (!recentUrls.includes(normalized)) recentUrls.push(normalized);
      } catch {
        /* ignore */
      }
      if (recentUrls.length >= 8) break;
    }
  }

  return {
    schemaVersion: CONFIG_SCHEMA_VERSION,
    mode,
    customUrl,
    lastConnectedUrl,
    fallbackUrls,
    recentUrls,
  };
}

async function readJsonIfExists(filePath) {
  if (!filePath) return null;
  try {
    return JSON.parse(await readFile(filePath, 'utf8'));
  } catch (error) {
    if (error.code === 'ENOENT') return null;
    return null;
  }
}

/**
 * Load bootstrap connection config. If no user connection.json exists yet,
 * seeds from an optional portable ``server.json`` next to the executable.
 */
export async function loadConnectionConfig(userConfigFile, portableSeedFile = null) {
  const saved = await readJsonIfExists(userConfigFile);
  if (saved) return sanitizeConnectionConfig(saved);
  const seed = await readJsonIfExists(portableSeedFile);
  if (seed) return sanitizeConnectionConfig(seed);
  return defaultConnectionConfig();
}

export async function saveConnectionConfig(userConfigFile, config) {
  const clean = sanitizeConnectionConfig(config);
  await mkdir(path.dirname(userConfigFile), { recursive: true, mode: 0o700 });
  const tempFile = `${userConfigFile}.${randomUUID()}.tmp`;
  try {
    await writeFile(tempFile, JSON.stringify(clean, null, 2) + '\n', { mode: 0o600 });
    await rename(tempFile, userConfigFile);
  } finally {
    await rm(tempFile, { force: true });
  }
  return clean;
}

function requestRaw(urlString, { timeoutMs, signal, readBody }) {
  const deadline = AbortSignal.timeout(timeoutMs);
  const requestSignal = signal ? AbortSignal.any([signal, deadline]) : deadline;
  return new Promise((resolve, reject) => {
    const parsed = new URL(urlString);
    const transport = parsed.protocol === 'https:' ? https : http;
    const req = transport.request(
      parsed,
      {
        method: 'GET',
        agent: false,
        signal: requestSignal,
        headers: {
          Accept: 'application/json, text/html;q=0.9',
          'Cache-Control': 'no-cache',
        },
      },
      res => {
        const result = { statusCode: res.statusCode ?? 0, headers: res.headers, body: '' };
        res.on('error', reject);
        if (!readBody) {
          resolve(result);
          res.destroy();
          return;
        }
        const chunks = [];
        let total = 0;
        res.on('data', chunk => {
          total += chunk.length;
          if (total > 65_536) res.destroy(new Error('UI settings response is too large'));
          else chunks.push(chunk);
        });
        res.on('end', () => resolve({ ...result, body: Buffer.concat(chunks).toString('utf8') }));
      },
    );

    req.on('error', reject);
    req.end();
  });
}

/**
 * Probe whether ``origin`` is a live DeepTutor Web + API endpoint.
 * Also detects if the user accidentally entered the FastAPI backend port (e.g. :8001)
 * instead of the Next.js frontend port (:3782) and auto-checks :3782 on the same host!
 */
export async function probeServer(rawOrigin, { timeoutMs = 3500, signal, request = requestRaw } = {}) {
  const origin = normalizeServerURL(rawOrigin);
  const startedAt = Date.now();
  try {
    const uiRes = await request(`${origin}/api/settings/ui`, { timeoutMs, signal, readBody: true });
    if (uiRes.statusCode < 200 || uiRes.statusCode >= 300) {
      return {
        ok: false,
        origin,
        error: `HTTP ${uiRes.statusCode} from ${origin}/api/settings/ui`,
      };
    }
    const uiSettings = JSON.parse(uiRes.body);
    if (typeof uiSettings?.theme !== 'string' || typeof uiSettings.language !== 'string') {
      return { ok: false, origin, error: `${origin} did not return DeepTutor UI settings` };
    }

    // Verify root serves the Web UI rather than bare FastAPI backend JSON.
    const rootRes = await request(`${origin}/`, { timeoutMs, signal, readBody: false });
    const contentType = String(rootRes.headers['content-type'] ?? '').toLowerCase();
    const isRedirectToApp =
      rootRes.statusCode >= 300 &&
      rootRes.statusCode < 400 &&
      typeof rootRes.headers.location === 'string' &&
      new URL(rootRes.headers.location, origin).origin === new URL(origin).origin;
    const isHtml = rootRes.statusCode >= 200 && rootRes.statusCode < 300 &&
      contentType.includes('text/html');

    if (!isHtml && !isRedirectToApp && contentType.includes('application/json')) {
      // User pointed at backend API port (e.g. 8001); check sibling frontend port 3782!
      const parsed = new URL(origin);
      if (parsed.port && parsed.port !== String(DEFAULT_FRONTEND_PORT)) {
        const siblingOrigin = `${parsed.protocol}//${parsed.hostname}:${DEFAULT_FRONTEND_PORT}`;
        const siblingCheck = await probeServer(siblingOrigin, { timeoutMs, signal, request });
        if (siblingCheck.ok) {
          return { ...siblingCheck, redirectedFromBackendPort: origin };
        }
      }
      return {
        ok: false,
        origin,
        error: `${origin} is the API backend port without Web UI (start frontend with 'deeptutor start' on port ${DEFAULT_FRONTEND_PORT})`,
      };
    }

    if (!isHtml && !isRedirectToApp) {
      return { ok: false, origin, error: `No DeepTutor web page at ${origin} (HTTP ${rootRes.statusCode})` };
    }

    return {
      ok: true,
      origin,
      latencyMs: Math.max(1, Date.now() - startedAt),
      ui: {
        theme: uiSettings.theme,
        language: uiSettings.language,
      },
    };
  } catch (error) {
    return {
      ok: false,
      origin,
      error: error?.message || String(error),
    };
  }
}

/**
 * Build the ordered candidate URL list for ``config`` and return the first healthy server.
 */
export function orderedCandidateUrls(config) {
  const clean = sanitizeConnectionConfig(config);
  if (clean.mode === 'custom') {
    return [clean.customUrl];
  }
  const ordered = [];
  if (clean.lastConnectedUrl && clean.fallbackUrls.includes(clean.lastConnectedUrl)) {
    ordered.push(clean.lastConnectedUrl);
  }
  for (const url of clean.fallbackUrls) {
    if (!ordered.includes(url)) ordered.push(url);
  }
  return ordered;
}

export async function resolveActiveServer(
  config,
  { timeoutMs = 2800, onAttempt, signal, request } = {},
) {
  const candidates = orderedCandidateUrls(config);
  const errors = [];

  for (let index = 0; index < candidates.length; index += 1) {
    if (signal?.aborted) break;
    const url = candidates[index];
    onAttempt?.({ url, index: index + 1, total: candidates.length });
    const result = await probeServer(url, { timeoutMs, signal, request });
    if (result.ok) {
      return result;
    }
    errors.push(`${url} -> ${result.error}`);
  }

  return {
    ok: false,
    candidates,
    error: errors.join('\n'),
  };
}
