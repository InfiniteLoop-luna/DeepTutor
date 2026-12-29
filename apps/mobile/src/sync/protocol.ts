import type { CatalogRow } from "../curriculum";
import { digest } from "../photos";
import { fingerprint, type Question } from "../questions";
import type { StudyNote } from "../study";

export const apiRoot = "/mobile-sync/v1";
export const batchLimit = 50;
export type Scope = { subject: string; personal: boolean };
export interface Entry {
  id: string;
  question: Question;
  note?: StudyNote;
}
export interface Revision {
  id: string;
  match: string;
  rev: string;
}
export interface Index {
  bank_id: string;
  scope_id: string;
  catalog_rev: string;
  entries: Revision[];
  images: Record<string, number>;
}
export interface Manifest extends Index {
  count: number;
  snapshot_id: string;
  expires_at: number;
  etag: string;
}
export interface Link {
  local: string;
  rev: string;
  match: string;
  tags: string[];
  section?: string;
  explanation: string;
  removed?: boolean;
}
// These are the only parts of a synced library that travel with a study backup.
export interface OfflineContent {
  catalog: CatalogRow[];
  archived: string[];
  notes: Record<string, StudyNote>;
}
export type BankData = SyncState | (OfflineContent & {
  bank?: undefined;
  autoCheck?: undefined;
  links: Record<string, never>;
});
export interface SyncState extends OfflineContent {
  bank: string;
  scope: string;
  etag: string;
  saved: number;
  count: number;
  active: string[];
  catalogRev: string;
  links: Record<string, Link>;
  images: Record<string, number>;
  autoCheck?: boolean;
}
export function hashText(value: string) {
  return digest(new TextEncoder().encode(value));
}
export function matchFor(q: Question) {
  return hashText(fingerprint(q));
}
export function describe(entry: Entry): Revision {
  return { id: entry.id, match: matchFor(entry.question), rev: hashText(JSON.stringify(entry)) };
}
export function versionFor(index: Index) {
  return hashText(JSON.stringify([apiRoot, index.bank_id, index.scope_id, index.catalog_rev, index.entries, index.images]));
}
export function scopeFor(scope: Scope) {
  return hashText(JSON.stringify([scope.subject, scope.personal]));
}
export function privateIPv4(host: string) {
  const parts = host.split(".");
  if (parts.length !== 4 || !parts.every(p => /^(0|[1-9]\d{0,2})$/.test(p) && Number(p) < 256)) return false;
  const [a, b] = parts.map(Number);
  return a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168);
}
