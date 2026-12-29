import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import type { Question } from "./questions";

export interface Photo {
  hash: string;
  data: string; // JPEG bytes in base64, without a data URL prefix.
}

export function digest(bytes: Uint8Array) {
  return bytesToHex(sha256(bytes));
}

export function checkHash(value: unknown): asserts value is string {
  if (typeof value !== "string" || !/^[0-9a-f]{64}$/.test(value)) throw new Error("图片编号无效");
}

export function parsePhoto(data: string, expectedHash?: string): Photo {
  if (typeof data !== "string" || data.length > 2_796_204) throw new Error("单张图片不能超过 2 MiB");
  let binary: string;
  try {
    binary = atob(data);
  } catch {
    throw new Error("图片数据损坏");
  }
  if (!binary.startsWith("\xff\xd8\xff") || !binary.endsWith("\xff\xd9") || binary.length > 2 * 1024 * 1024) {
    throw new Error("图片格式或大小不符合要求");
  }
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < bytes.length; i++) bytes[i] = binary.charCodeAt(i);
  const hash = digest(bytes);
  if (expectedHash !== undefined && expectedHash !== hash) throw new Error("图片校验失败");
  return { hash, data };
}

export function photoIds(questions: Question[]) {
  const ids = new Set<string>();
  for (const q of questions) {
    for (const id of [q.photo, q.solutionPhoto]) {
      if (id === undefined) continue;
      checkHash(id);
      ids.add(id);
    }
  }
  return ids;
}
