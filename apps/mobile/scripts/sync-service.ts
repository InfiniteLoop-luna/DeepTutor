import { randomInt } from "node:crypto";
import type { IncomingMessage, ServerResponse } from "node:http";
import { gzipSync } from "node:zlib";
import { apiRoot, batchLimit, hashText, type Scope } from "../src/sync/protocol";
import { secret, type Snapshot } from "./sync-source";
import type { LearnerReport } from "../src/learnerReport";

type Reports = Partial<Record<LearnerReport["learner"], LearnerReport & { receivedAt: number }>>;
type Device = { id: string; added: number; scope: Scope; proof: string; reports?: Reports };
type Pending = { proof: string; code: string; scope: Scope; expires: number; approved: boolean };
export type Identity = { bank: string; devices: Device[] };

export class HttpError extends Error {
  constructor(readonly status: number) { super(String(status)); }
}

// Accept fixed-size counts only. Do not persist arbitrary fields sent by a device.
function readReport(data: Record<string, unknown>): LearnerReport {
  function count(n: unknown, max = 100_000_000): asserts n is number {
    if (typeof n !== "number" || !Number.isSafeInteger(n) || n < 0 || n > max) throw new HttpError(400);
  }
  const { learner, generatedAt, lastAt, total, due, overdue, pending, week } = data;
  if (Object.keys(data).length !== 8 || (learner !== "admin" && learner !== "zmx") ||
      !Array.isArray(week) || week.length !== 7) throw new HttpError(400);
  count(generatedAt, 8.64e15);
  if (lastAt !== null) count(lastAt, 8.64e15);
  count(total);
  count(due, total);
  count(overdue, due);
  count(pending, total);
  if ((lastAt === null) !== (total === 0)) throw new HttpError(400);
  let remaining = total;
  const days = week.map(day => {
    if (!day || typeof day !== "object" || Object.keys(day).length !== 3) throw new HttpError(400);
    const { answers, reviews, correct } = day;
    count(answers, remaining);
    count(reviews, answers);
    count(correct, reviews);
    remaining -= answers;
    return { answers, reviews, correct };
  });
  return { learner, generatedAt, lastAt, total, due, overdue, pending, week: days };
}

export async function readBody(req: IncomingMessage) {
  if (req.headers["content-type"]?.split(";")[0] !== "application/json") throw new HttpError(415);
  const parts: Buffer[] = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > 8192) throw new HttpError(413);
    parts.push(chunk);
  }
  try {
    const data = JSON.parse(Buffer.concat(parts).toString("utf8"));
    if (!data || typeof data !== "object" || Array.isArray(data)) throw new Error();
    return data as Record<string, unknown>;
  } catch { throw new HttpError(400); }
}

export function json(res: ServerResponse, data: unknown, status = 200, compress = false) {
  const body = JSON.stringify(data);
  res.setHeader("Content-Type", "application/json; charset=utf-8");
  res.statusCode = status;
  if (compress) res.setHeader("Content-Encoding", "gzip");
  res.end(compress ? gzipSync(body) : body);
}

export function onError(res: ServerResponse, error: unknown) {
  const status = error instanceof HttpError ? error.status : 503;
  if (status === 503) console.error("同步服务处理请求失败", (error as Error).message);
  if (status === 429) res.setHeader("Retry-After", "60");
  json(res, { error: status }, status);
}

// The control plane is deliberately separate. Only the loopback dashboard has
// access to invite/approve/revoke. The TLS listener never serves the dashboard.
export class SyncService {
  private invite?: { ticket: string; scope: Scope; expires: number };
  private pending?: Pending;
  private snapshots = new Map<string, { device: string; data: Snapshot }>();
  private rates = new Map<string, { until: number; count: number }>();

  constructor(private identity: Identity, private persist: (next: Identity) => void,
              private source: (scope: Scope) => Snapshot) {}

  private expire() {
    const now = Date.now();
    if (this.invite && now >= this.invite.expires) this.invite = undefined;
    if (this.pending && now >= this.pending.expires) this.pending = undefined;
    for (const [id, s] of this.snapshots) if (now >= s.data.manifest.expires_at) this.snapshots.delete(id);
    for (const [key, r] of this.rates) if (now >= r.until) this.rates.delete(key);
  }

  private limit(key: string, max: number) {
    const r = this.rates.get(key) ?? { count: 0, until: Date.now() + 60_000 };
    this.rates.set(key, r);
    if (++r.count > max) throw new HttpError(429);
  }

  createInvite(scope: Scope) {
    this.pending = undefined;
    this.invite = { ticket: secret(), scope, expires: Date.now() + 120_000 };
    return this.invite;
  }

  status() {
    this.expire();
    const p = this.pending;
    return {
      invite: this.invite,
      pending: p && { code: p.code, scope: p.scope, expires: p.expires, approved: p.approved },
      devices: this.identity.devices.map(({ id, scope, added, reports }) => ({ id, scope, added, reports })),
    };
  }

  approve(code: string) {
    this.expire();
    if (!this.pending || this.pending.code !== code) throw new HttpError(410);
    this.pending.approved = true;
  }

  cancel() { this.invite = this.pending = undefined; }

  private save(devices: Device[]) {
    const next = { ...this.identity, devices };
    this.persist(next);
    this.identity = next;
  }

  revoke(id: string) {
    this.save(this.identity.devices.filter(device => device.id !== id));
    for (const [key, s] of this.snapshots) if (s.device === id) this.snapshots.delete(key);
  }

  private pair(path: string, body: Record<string, unknown>, res: ServerResponse) {
    if (path === "/pair") {
      const invite = this.invite;
      if (!invite || body.ticket !== invite.ticket) throw new HttpError(403);
      this.invite = undefined;
      const p = this.pending = {
        proof: secret(), code: String(randomInt(100000, 1000000)), scope: invite.scope,
        expires: Date.now() + 120_000, approved: false,
      };
      return json(res, { proof: p.proof, code: p.code, bank: this.identity.bank, scope: p.scope }, 202);
    }
    const p = this.pending;
    if (!p || body.proof !== p.proof) throw new HttpError(410);
    if (!p.approved) return json(res, { waiting: true }, 202);
    const token = secret();
    const device = { id: secret().slice(0, 12), added: Date.now(), scope: p.scope, proof: hashText(token) };
    this.save([...this.identity.devices, device]);
    this.pending = undefined;
    return json(res, { token, bank: this.identity.bank, scope: device.scope, id: device.id });
  }

  async handle(req: IncomingMessage, res: ServerResponse) {
    res.setHeader("Cache-Control", "no-store");
    res.setHeader("X-Content-Type-Options", "nosniff");
    try {
      if (!req.url?.startsWith(apiRoot + "/") || req.headers.origin) throw new HttpError(404);
      const path = req.url.slice(apiRoot.length);
      const ip = req.socket.remoteAddress ?? "";
      this.expire();
      if (req.method === "POST" && (path === "/pair" || path === "/pair/confirm")) {
        this.limit(ip + path, path === "/pair" ? 12 : 90);
        const body = await readBody(req);
        this.expire();
        return this.pair(path, body, res);
      }
      const token = /^Bearer ([a-f0-9]{64})$/.exec(req.headers.authorization ?? "")?.[1];
      const proof = token && hashText(token);
      const device = proof && this.identity.devices.find(d => d.proof === proof);
      if (!device) throw new HttpError(401);
      const compress = /\bgzip\b/.test(req.headers["accept-encoding"] ?? "");
      if (path === "/pair/current" && req.method === "DELETE") {
        this.revoke(device.id);
        return json(res, { revoked: true });
      }
      if (path === "/progress" && req.method === "POST") {
        this.limit(device.id + path, 12);
        const report = readReport(await readBody(req));
        // Recheck after reading the body in case pairing was revoked meanwhile.
        const current = this.identity.devices.find(d => d.id === device.id && d.proof === proof);
        if (!current) throw new HttpError(401);
        const reports = { ...current.reports, [report.learner]: { ...report, receivedAt: Date.now() } };
        this.save(this.identity.devices.map(d => d === current ? { ...d, reports } : d));
        return json(res, { saved: true });
      }
      if (path === "/manifest" && req.method === "GET") {
        this.limit(device.id + "/manifest", 12);
        const data = this.source(device.scope);
        const m = data.manifest;
        const tag = '"' + m.etag + '"';
        res.setHeader("ETag", tag);
        if (req.headers["if-none-match"] === tag) {
          res.writeHead(304);
          return res.end();
        }
        // Retain two recent versions per device to bound memory while a download is in progress.
        const recent = [...this.snapshots].filter(([, s]) => s.device === device.id);
        for (const [key] of recent.slice(0, -1)) this.snapshots.delete(key);
        this.snapshots.set(m.snapshot_id, { device: device.id, data });
        return json(res, m, 200, compress);
      }
      const route = /^\/snapshots\/([0-9a-f]{64})\/(check|catalog|entries|images\/([0-9a-f]{64}))$/.exec(path);
      if (!route) throw new HttpError(404);
      const ids = route[2] === "entries" && req.method === "POST" ? (await readBody(req)).ids : undefined;
      this.expire();
      const snapshot = this.snapshots.get(route[1]);
      if (!snapshot || snapshot.device !== device.id) throw new HttpError(410);
      const data = snapshot.data;
      if (route[2] === "check" && req.method === "GET") return json(res, { etag: data.manifest.etag });
      if (route[2] === "catalog" && req.method === "GET") return json(res, data.catalog, 200, compress);
      if (route[2] === "entries" && req.method === "POST") {
        if (!Array.isArray(ids) || !ids.length || ids.length > batchLimit || new Set(ids).size !== ids.length ||
            ids.some(id => !data.entries.has(id))) throw new HttpError(400);
        return json(res, ids.map(id => data.entries.get(id)), 200, compress);
      }
      const image = route[3] && data.images.get(route[3]);
      if (!image || req.method !== "GET") throw new HttpError(404);
      res.setHeader("Content-Type", "image/jpeg");
      res.setHeader("Content-Length", image.length);
      return res.end(image);
    } catch (error) { onError(res, error); }
  }
}
