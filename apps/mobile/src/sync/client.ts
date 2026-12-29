import { readSavedQuestion } from "../backup";
import { catalogTree, type CatalogRow } from "../curriculum";
import { checkHash, parsePhoto, photoIds } from "../photos";
import { localId, type Question } from "../questions";
import { currentUser, noteText, type Change, type StudyData, type StudyStore } from "../study";
import builtIn from "../textbooks.json";
import { batchLimit, describe, hashText, matchFor, scopeFor, versionFor,
  type Entry, type Link, type Manifest, type Scope, type SyncState } from "./protocol";

export interface Remote {
  bank: string;
  scope: Scope;
  // null is reserved for a conditional 304. JPEG responses are base64 bytes.
  request(path: string, body?: unknown, etag?: string): Promise<unknown>;
}
export type Progress = { signal?: AbortSignal; report?: (message: string) => void };

function progress(p: Progress, message?: string) {
  if (p.signal?.aborted) throw new Error("已取消同步");
  if (message) p.report?.(message);
}

function verify(condition: unknown): asserts condition {
  if (!condition) throw new Error("电脑返回的题库不完整或版本不一致，请重新检查更新。");
}

function manifest(raw: unknown, remote: Remote) {
  const m = raw as Manifest;
  verify(m && m.bank_id === remote.bank && m.scope_id === scopeFor(remote.scope));
  checkHash(m.snapshot_id);
  checkHash(m.catalog_rev);
  verify(Array.isArray(m.entries) && m.entries.length === m.count && m.count <= 100000 &&
    m.images && typeof m.images === "object" && !Array.isArray(m.images) && versionFor(m) === m.etag);
  const ids = new Set<string>();
  for (const r of m.entries) {
    verify(typeof r.id === "string" && /^[1-9]\d{0,15}$/.test(r.id) && !ids.has(r.id));
    ids.add(r.id);
    checkHash(r.match);
    checkHash(r.rev);
  }
  for (const [hash, size] of Object.entries(m.images)) {
    checkHash(hash);
    verify(Number.isSafeInteger(size) && size >= 5 && size <= 2097152);
  }
  return m;
}

function select(rows: CatalogRow[], subject: string, include = true) {
  const tree = catalogTree(rows);
  return subject ? rows.filter(row => (tree.get(row.id)!.path[0] === subject) === include) : rows;
}

function catalogValid(state: SyncState, subject: string) {
  try { return hashText(JSON.stringify(select(state.catalog, subject))) === state.catalogRev; }
  catch { return false; }
}

async function readCatalog(old: StudyData["sync"], remote: Remote, m: Manifest, path: string) {
  const { subject } = remote.scope;
  if (old?.bank && old.catalogRev === m.catalog_rev && catalogValid(old, subject)) return old.catalog;
  const rows = await remote.request(path + "/catalog") as CatalogRow[];
  verify(hashText(JSON.stringify(rows)) === m.catalog_rev && select(rows, subject).length === rows.length);
  if (!subject) return rows;
  let remaining;
  try { remaining = select(old?.catalog ?? builtIn, subject, false); }
  catch { remaining = select(builtIn, subject, false); }
  const merged = [...remaining, ...rows];
  catalogTree(merged);
  return merged;
}

function validCache(data: StudyData, remote: Remote) {
  const s = data.sync;
  if (!s || s.bank !== remote.bank || s.scope !== scopeFor(remote.scope) ||
      !catalogValid(s, remote.scope.subject) || s.active.length !== s.count) return;
  const questions = new Map(data.questions.map(q => [q.id, q]));
  const entries = [];
  for (const id of s.active) {
    const link = s.links[id];
    const q = link && questions.get(link.local);
    if (!q || link.removed || matchFor(q) !== link.match) return;
    entries.push({ id, match: link.match, rev: link.rev });
  }
  if (versionFor({ bank_id: s.bank, scope_id: s.scope, entries,
    catalog_rev: s.catalogRev, images: s.images }) === s.etag) return s;
}

async function missingPhotos(images: Record<string, number>, store: StudyStore, p: Progress) {
  const missing: string[] = [];
  const keys = Object.keys(images);
  for (const [i, hash] of keys.entries()) {
    progress(p, i % 10 ? "" : `核对本机图片 ${i + 1} / ${keys.length}`);
    try { parsePhoto(await store.readPhoto(hash), hash); }
    catch { missing.push(hash); }
  }
  return missing;
}

// Only used for the opt-in foreground notification. Never writes to the bank.
export async function hasChanges(data: StudyData, remote: Remote) {
  const cached = validCache(data, remote);
  const raw = await remote.request("/manifest", undefined, cached?.etag);
  return raw !== null && manifest(raw, remote).etag !== cached?.etag;
}

function groupByMatch<T>(rows: T[], match: (row: T) => string) {
  const groups = new Map<string, T[]>();
  for (const row of rows) {
    const key = match(row);
    const group = groups.get(key) ?? [];
    group.push(row);
    groups.set(key, group);
  }
  return groups;
}

function mergeFields(incoming: Question, current: Question, base?: Link): Question {
  const ownTags = current.tags.filter(t => !base?.tags.includes(t));
  const tags = [...new Set([...ownTags, ...incoming.tags])].slice(0, 20);
  const keepSection = current.textbook_section_id && current.textbook_section_id !== base?.section;
  const keepExplanation = current.explanation && hashText(current.explanation) !== base?.explanation;
  return { ...incoming, id: current.id, tags,
    ...(keepSection && { textbook_section_id: current.textbook_section_id }),
    ...(keepExplanation && { explanation: current.explanation }) };
}

export async function previewSync(data: StudyData, store: StudyStore, remote: Remote, p: Progress = {}) {
  progress(p, "正在检查电脑题库…");
  const old = data.sync?.bank === remote.bank ? data.sync : undefined;
  const cached = validCache(data, remote);
  let raw = await remote.request("/manifest", undefined, cached?.etag);
  let repair: string[] | undefined;
  if (raw === null) {
    verify(cached);
    repair = await missingPhotos(cached.images, store, p);
    progress(p);
    if (!repair.length) return null;
    raw = await remote.request("/manifest");
  }
  const m = manifest(raw, remote);
  const path = "/snapshots/" + m.snapshot_id;
  progress(p, "核对课本章节…");
  const catalog = await readCatalog(data.sync, remote, m, path);
  const existing = new Map(data.questions.map(q => [q.id, q]));
  const previous = old?.links ?? {};
  const changed = m.entries.filter(r => {
    const link = previous[r.id];
    const q = link && existing.get(link.local);
    return !q || r.rev !== link.rev || r.match !== link.match || matchFor(q) !== r.match;
  });
  const fetched = new Map<string, Entry>();
  for (let i = 0; i < changed.length; i += batchLimit) {
    const batch = changed.slice(i, i + batchLimit);
    progress(p, `读取变化的题目 ${i + batch.length} / ${changed.length}`);
    const rows = await remote.request(path + "/entries", { ids: batch.map(r => r.id) });
    verify(Array.isArray(rows) && rows.length === batch.length);
    for (const [k, r] of batch.entries()) {
      const e: Entry = rows[k];
      verify(e && e.id === r.id && describe(e).rev === r.rev);
      const question = readSavedQuestion(e.question);
      verify(matchFor(question) === r.match && question.id === r.match.slice(0, 32));
      if (e.note !== undefined) {
        verify(e.note && typeof e.note === "object" && !Array.isArray(e.note));
        for (const [key, value] of Object.entries(e.note)) {
          verify(["method", "hint", "solution", "diagnosis"].includes(key) &&
            (key !== "diagnosis" || remote.scope.personal) && noteText(value) === value);
        }
      }
      fetched.set(r.id, { ...e, question });
    }
  }
  const refs = photoIds(m.entries.map(r => fetched.get(r.id)?.question ?? existing.get(previous[r.id].local)!));
  verify(refs.size === Object.keys(m.images).length && [...refs].every(hash => m.images[hash] > 0));
  const missing = repair && m.etag === cached?.etag ? repair : await missingPhotos(m.images, store, p);
  progress(p);

  const active = m.entries.map(r => r.id);
  const seen = new Set(active);
  const removed = old?.scope === m.scope_id ? old.active.filter(id => !seen.has(id)) : [];
  const taken = new Set([...Object.values(data.sync?.links ?? {}).map(l => l.local), ...(data.sync?.archived ?? [])]);
  const candidates = groupByMatch(data.questions.filter(q => !taken.has(q.id)), matchFor);
  const byMatch = groupByMatch(m.entries, r => r.match);
  const reuse = new Map<string, Question>();
  const choices: { id: string; question: Question; options: Question[] }[] = [];
  for (const r of changed) {
    if (previous[r.id]) continue;
    const options = candidates.get(r.match);
    if (!options?.length) continue;
    const question = fetched.get(r.id)!.question;
    if (byMatch.get(r.match)!.length === 1 && options.length === 1 && options[0].id === question.id) {
      reuse.set(r.id, options[0]);
    } else choices.push({ id: r.id, question, options });
  }

  function prepare(selected: Record<string, string> = {}) {
    const links = { ...previous };
    const notes = { ...data.sync?.notes };
    const archived = new Set(data.sync?.archived);
    const questions: Question[] = [], updates: Question[] = [];
    const used = new Set<string>();
    let revised = 0, reused = 0, updated = 0, restored = 0, ongoing = 0;
    for (const id of removed) links[id] = { ...links[id], removed: true };
    for (const r of m.entries) {
      const link = previous[r.id];
      if (link?.removed) {
        restored++;
        links[r.id] = { ...link, removed: false };
      }
      const e = fetched.get(r.id);
      if (!e) continue;
      const q = e.question;
      const candidate = choices.find(c => c.id === r.id)?.options.find(option => option.id === selected[r.id]);
      let current = link ? existing.get(link.local) : reuse.get(r.id) ?? candidate;
      if (current && matchFor(current) !== r.match) {
        // A grading change always gets a new ID. Sessions and history stay pinned to the original.
        archived.add(current.id);
        if (data.round?.ids.includes(current.id) || data.users?.other.round?.ids.includes(current.id)) ongoing++;
        revised++;
        current = undefined;
      }
      if (current && used.has(current.id)) throw new Error("同一条本机题目只能关联一次");
      // An unambiguous legacy export has the exact same content-derived ID.
      // Refresh its old catalog and explanation on first sync. Manually linked
      // local questions and later edits still use the field-level merge.
      const saved = reuse.has(r.id) ? q : current ? mergeFields(q, current, link) :
        { ...q, id: existing.has(q.id) || used.has(q.id) ? localId() : q.id };
      used.add(saved.id);
      if (current) {
        if (link) updated++; else reused++;
        updates.push(saved);
      } else questions.push(saved);
      if (e.note) notes[saved.id] = e.note;
      else delete notes[saved.id];
      links[r.id] = { local: saved.id, rev: r.rev, match: r.match, tags: q.tags,
        section: q.textbook_section_id, explanation: hashText(q.explanation) };
    }
    const sync: SyncState = { bank: remote.bank, scope: m.scope_id, saved: Date.now(), count: m.count,
      active, links, notes, archived: [...archived], images: m.images, etag: m.etag,
      catalogRev: m.catalog_rev, catalog, autoCheck: old?.autoCheck ?? false };
    const change: Change = { questions, updates, sync,
      ...(!data.questions.length && questions.length && !data.round && !data.users?.other.round && { showExamples: false }) };
    return { change, added: questions.length - revised, reused, updated, revised, restored, ongoing };
  }
  return { prepare, choices, count: m.count, removed: removed.length, missing, path,
    bytes: missing.reduce((n, hash) => n + m.images[hash], 0),
    catalogChanged: m.catalog_rev !== old?.catalogRev, switching: !!data.sync?.bank && !old,
    base: localVersion(data), etag: m.etag };
}

export type Preview = NonNullable<Awaited<ReturnType<typeof previewSync>>>;

function localVersion(data: StudyData) {
  const { questions, notes, attempts, round, showExamples, sync } = data;
  return hashText(JSON.stringify([questions, Object.entries(notes ?? {}).sort(([a], [b]) => a.localeCompare(b)),
    attempts, round, showExamples, sync, currentUser(data), data.users?.legacyOwner, data.users?.version, data.users?.other.round]));
}

// Only verified, content-addressed images can survive interruption. All visible
// changes and the version used for the next conditional GET commit together.
export async function applySync(plan: Preview, selected: Record<string, string>, store: StudyStore,
  remote: Remote, save: (change: Change) => Promise<boolean>, p: Progress = {}) {
  const result = plan.prepare(selected);
  const state = result.change.sync!;
  verify(state.bank === remote.bank && state.scope === scopeFor(remote.scope));
  for (const [i, hash] of plan.missing.entries()) {
    progress(p, `保存图片 ${i + 1} / ${plan.missing.length}`);
    const bytes = await remote.request(plan.path + "/images/" + hash);
    verify(typeof bytes === "string" && atob(bytes).length === state.images[hash]);
    const photo = parsePhoto(bytes, hash);
    if (typeof Image !== "undefined") {
      const image = new Image();
      image.src = "data:image/jpeg;base64," + photo.data;
      await image.decode().catch(() => { throw new Error("电脑传来的图片无法打开，已停止同步。"); });
    }
    await store.commit({ photos: [photo] });
  }
  progress(p, "正在保存题库…");
  const checked = await remote.request(plan.path + "/check") as { etag?: string };
  verify(checked?.etag === state.etag);
  if (localVersion(await store.load()) !== plan.base) throw new Error("本机题库已变化，请重新检查更新。");
  progress(p);
  state.saved = Date.now();
  if (!await save(result.change)) throw new Error("保存失败，请检查本机剩余空间后重试。");
  return result;
}
