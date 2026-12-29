import { spawnSync } from "node:child_process";
import { createHash, randomBytes } from "node:crypto";
import { readFileSync, realpathSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { DatabaseSync } from "node:sqlite";
import { catalogTree, type CatalogRow } from "../src/curriculum";
import { photoIds, type Photo } from "../src/photos";
import type { StudyNote } from "../src/study";
import { describe, hashText, scopeFor, versionFor, type Entry, type Manifest, type Scope } from "../src/sync/protocol";
import { compileBank, render, type Renderer } from "./snapshot";

export const secret = () => randomBytes(32).toString("hex");

export function readCatalog(database: string, home: string): CatalogRow[] {
  const script = fileURLToPath(new URL("./export-curriculum.py", import.meta.url));
  const result = spawnSync(process.env.DEEPTUTOR_BANK_PYTHON || "python",
    ["-E", "-P", script, "--home", home, "--sync-db", database], {
      encoding: "utf8", windowsHide: true, maxBuffer: 8 * 1024 * 1024, timeout: 60000,
    });
  if (result.error || result.status !== 0) throw new Error("无法读取工作区课本目录。" + (result.error?.message || result.stderr));
  const rows = JSON.parse(result.stdout);
  catalogTree(rows);
  return rows;
}

// A content change at the same URL must invalidate the rendered crop. The cache
// belongs to one running workspace, never to an install or a cloud build.
function cachedRenderer(): Renderer {
  let cache = new Map<string, Photo>();
  return (database, groups) => {
    if (!groups.length) return [];
    const root = realpathSync(database + "-pdf-imports");
    const paths = [...new Set(groups.flatMap(group => group.links.map(link => {
      const id = /\/pdf-imports\/([a-f0-9]{32})\//.exec(link)?.[1];
      if (!id) throw new Error("无效的图片路径");
      return id;
    })))];
    function sources() {
      return new Map(paths.map(id => {
        const file = realpathSync(join(root, id + ".pdf"));
        if (dirname(file) !== root) throw new Error("题图不在当前工作区");
        return [id, createHash("sha256").update(readFileSync(file)).digest("hex")];
      }));
    }
    const hashes = sources();
    const keys = groups.map(g => JSON.stringify(g.links.map(link =>
      [link, hashes.get(link.split("/")[5])])));
    const missing = new Map(keys.flatMap((key, i) => cache.has(key) ? [] : [[key, groups[i]] as const]));
    const pending = [...missing.values()];
    if (pending.length) {
      const photos = render(database, pending);
      const after = sources();
      if (photos.length !== pending.length || paths.some(id => hashes.get(id) !== after.get(id))) {
        throw new Error("题图在同步时发生变化，请重试");
      }
      let index = 0;
      for (const key of missing.keys()) cache.set(key, photos[index++]);
    }
    cache = new Map(keys.map(key => [key, cache.get(key)!]));
    return keys.map(key => cache.get(key)!);
  };
}

export interface Snapshot {
  manifest: Manifest;
  entries: Map<string, Entry>;
  catalog: CatalogRow[];
  images: Map<string, Buffer>;
}

type Bank = Pick<ReturnType<typeof compileBank>, "questions" | "images"> & {
  items: { id: number }[];
  personalData?: { notes: Map<number, StudyNote> };
};

export function project(bank: Bank, rows: CatalogRow[], bankId: string, scope: Scope): Snapshot {
  const tree = catalogTree(rows);
  const { subject } = scope;
  if (subject && tree.get(subject)?.path.length !== 1) throw new Error("学科已变化，请重新选择");
  const catalog = subject ? rows.filter(row => tree.get(row.id)?.path[0] === subject) : rows;
  const entries = new Map<string, Entry>();
  const images = new Map<string, Buffer>();
  for (const [i, item] of bank.items.entries()) {
    const question = bank.questions[i];
    if (subject && tree.get(question.textbook_section_id ?? "")?.path[0] !== subject) continue;
    const id = String(item.id);
    if (!Number.isSafeInteger(item.id) || item.id < 1 || entries.has(id)) throw new Error("题库编号异常");
    const note = { ...bank.personalData?.notes.get(item.id) };
    if (!scope.personal) delete note.diagnosis;
    entries.set(id, { id, question, ...(Object.keys(note).length && { note }) });
    for (const hash of photoIds([question])) {
      if (!images.has(hash)) images.set(hash, Buffer.from(bank.images.get(hash)!, "base64"));
    }
  }
  const index = {
    bank_id: bankId, scope_id: scopeFor(scope), catalog_rev: hashText(JSON.stringify(catalog)),
    entries: [...entries.values()].map(describe),
    images: Object.fromEntries([...images].map(([hash, bytes]) => [hash, bytes.length])),
  };
  const manifest = { ...index, count: entries.size, etag: versionFor(index),
    snapshot_id: secret(), expires_at: Date.now() + 15 * 60_000 };
  return { manifest, entries, catalog, images };
}

export function workspaceSource(database: string, home: string, bankId: string) {
  const renderer = cachedRenderer();
  return (scope: Scope) => {
    const watch = new DatabaseSync(database, { readOnly: true });
    try {
      // The question reader owns a read transaction. Only the separate Python
      // catalog reader needs a consistency check. Chat writes share this DB.
      const version = () => watch.prepare(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='practice_custom_curricula'"
      ).get() ? JSON.stringify(watch.prepare("SELECT * FROM practice_custom_curricula ORDER BY subject_id").all()) : "";
      const before = version();
      const rows = readCatalog(database, home);
      const bank = compileBank(database, renderer, true, scope.personal);
      if (before !== version()) throw new Error("工作区正在更新，请稍后重试");
      return project(bank, rows, bankId, scope);
    } finally {
      watch.close();
    }
  };
}
