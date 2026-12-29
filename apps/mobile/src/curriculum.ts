import type { Question } from "./questions";
import rows from "./textbooks.json";

export interface TextbookNode {
  id: string;
  title: string;
  edition?: string;
  path: string[];
  children: TextbookNode[];
}

export type CatalogRow = typeof rows[number];
export const textbookNodes = new Map<string, TextbookNode>();
export const subjects: TextbookNode[] = [];
export const unfiled = "unfiled";
const byTag = new Map<string, TextbookNode>();
// Validate the entire parent-first tree before replacing a working offline index.
export function catalogTree(catalog: CatalogRow[]) {
  if (!Array.isArray(catalog) || !catalog.length || catalog.length > 30000) throw new Error("课本目录无效");
  const nodes = new Map<string, TextbookNode>();
  for (const row of catalog) {
    const parent = nodes.get(row.parent);
    if (typeof row.parent !== "string" || (row.parent && !parent) || !row.id || row.id === unfiled ||
        typeof row.id !== "string" || row.id.length > 100 || nodes.has(row.id) ||
        typeof row.title !== "string" || !row.title.trim() || row.title.length > 500 ||
        (row.edition !== undefined && typeof row.edition !== "string") || (parent?.path.length ?? 0) >= 16) {
      throw new Error("课本目录缺少章节或编号重复");
    }
    const node = { id: row.id, title: row.title, edition: row.edition,
      path: [...(parent?.path ?? []), row.id], children: [] };
    nodes.set(row.id, node);
    parent?.children.push(node);
  }
  return nodes;
}

export function installCatalog(catalog = rows) {
  const nodes = catalogTree(catalog);
  textbookNodes.clear();
  subjects.length = 0;
  byTag.clear();
  for (const [id, node] of nodes) {
    textbookNodes.set(id, node);
    if (node.path.length === 1) subjects.push(node);
    if (node.path.length >= 3) {
      const [, tag] = locationTags(id);
      if (tag) byTag.set(tag, node);
      byTag.set(id, node);
    }
  }
}
installCatalog();

// Preserve the human-readable tags understood by earlier iPhone releases.
export function locationTags(id: string) {
  const match = /^(?:(physics|chemistry)-)?([bx])([1-3])-(\d+(?:\.e?\d+)*)$/.exec(id);
  if (!match) return id ? [id] : [];
  const [, subject, book, volume, number] = match;
  const name = subject === "physics" ? "物理" : subject === "chemistry" ? "化学" : "数学";
  return [name, name + (book === "b" ? "必修" : "选择性必修") + "一二三"[Number(volume) - 1] + " " + number];
}

export function textbookSubject(node: TextbookNode) {
  return textbookNodes.get(node.path[0])!.title;
}

function legacyMath(tag: string) {
  const match = /^教材·(\S+)\s+(?:§(\d+(?:\.\d+)+)|第(\d+)章)(?:\s|$)/.exec(tag);
  if (!match) return;
  const volume = textbookNodes.get("math")?.children.find(v => v.title === match[1]);
  if (volume) return textbookNodes.get(volume.id + "-" + (match[2] || match[3]));
}

export function isLocationTag(tag: string) {
  return byTag.has(tag) || !!legacyMath(tag);
}

export function textbookFor(q: Pick<Question, "tags" | "textbook_section_id">) {
  if (q.textbook_section_id) return textbookNodes.get(q.textbook_section_id);
  for (const tag of q.tags) {
    const node = byTag.get(tag);
    if (node) return node;
  }
  // Very early exports could contain just the older server-side category.
  const candidates = new Set(q.tags.map(legacyMath).filter(Boolean));
  if (candidates.size === 1) return [...candidates][0];
}

export function textbookPath(node: TextbookNode) {
  return node.path.map(id => textbookNodes.get(id)!.title).join(" · ");
}

export function textbookLabel(id: string) {
  const node = textbookNodes.get(id);
  return node ? textbookPath(node) : id === unfiled ? "未归入教材" : "";
}

export function textbookGroups(list: Question[]) {
  const groups = new Map<string, Question[]>([["", list]]);
  for (const q of list) {
    for (const key of textbookFor(q)?.path ?? [unfiled]) {
      const items = groups.get(key);
      if (items) items.push(q);
      else groups.set(key, [q]);
    }
  }
  return groups;
}
