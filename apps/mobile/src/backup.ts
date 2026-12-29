import { fingerprint, readQuestion, tagsWithSection, type Question } from "./questions";
import { catalogTree, textbookFor, type CatalogRow } from "./curriculum";
import { checkHash, digest, parsePhoto, photoIds, type Photo } from "./photos";
import { examples } from "./samples";
import { currentId, currentUser, noteText, submit, type Attempt, type Change, type Round, type StudyData, type StudyNote, type StudyStore } from "./study";

const format = "deeptutor-study";
const version = 1;
export const backupLimit = 32 * 1024 * 1024;
const tooLarge = "备份超过 32 MiB，当前版本无法处理整份文件";
const encoder = new TextEncoder();
const localIdPattern = /^[0-9a-f]{32}$/;
const attemptIdPattern = /^[0-9a-f]{32}\/(?:0|[1-9]\d{0,8})$/;

function requireValid(condition: unknown, message = "备份内容不完整或格式错误"): asserts condition {
  if (!condition) throw new Error(message);
}

function record(value: unknown): asserts value is Record<string, unknown> {
  requireValid(value && typeof value === "object" && !Array.isArray(value));
}

function timestamp(value: unknown): asserts value is number {
  requireValid(typeof value === "number" && Number.isSafeInteger(value) && value >= 0 && value <= 8.64e15);
}

function checksum(payload: unknown) {
  return digest(encoder.encode(JSON.stringify(payload)));
}

export async function createBackup(data: StudyData, readPhoto: StudyStore["readPhoto"], libraryOnly = false) {
  const photos: Photo[] = [];
  const { questions, attempts, round, showExamples, notes, sync } = data;
  const payload = { createdAt: Date.now(), questions, attempts, round, showExamples, photos,
    ...(!libraryOnly && { learner: currentUser(data) }),
    ...(sync && { offline: { catalog: sync.catalog, archived: sync.archived, notes: sync.notes } }),
    ...(notes && { notes }) };
  let bytes = encoder.encode(JSON.stringify(payload)).length;
  requireValid(bytes < backupLimit, tooLarge);
  for (const hash of photoIds(data.questions)) {
    const photo = await parseStoredPhoto(hash, readPhoto);
    bytes += photo.data.length;
    requireValid(bytes < backupLimit, tooLarge);
    photos.push(photo);
  }
  const json = JSON.stringify({ format, version, payload, checksum: checksum(payload) });
  requireValid(encoder.encode(json).length <= backupLimit, tooLarge);
  return json;
}

async function parseStoredPhoto(hash: string, readPhoto: StudyStore["readPhoto"]) {
  try {
    return parsePhoto(await readPhoto(hash), hash);
  } catch {
    throw new Error("本机有图片缺失或损坏，未生成不完整的备份");
  }
}

function readPhotos(rows: unknown[], needed: Set<string>) {
  const photos: Photo[] = [];
  for (const row of rows) {
    record(row);
    checkHash(row.hash);
    requireValid(needed.delete(row.hash) && typeof row.data === "string", "备份图片重复或未被引用");
    photos.push(parsePhoto(row.data, row.hash));
  }
  requireValid(!needed.size, "备份缺少图片");
  return photos;
}

export function readSavedQuestion(raw: unknown) {
  record(raw);
  const { id, photo, solutionPhoto, correct_answer: answer, ...row } = raw;
  requireValid(typeof id === "string" && localIdPattern.test(id) && Array.isArray(answer));
  const media: Pick<Question, "photo" | "solutionPhoto"> = {};
  if (photo !== undefined) {
    checkHash(photo);
    media.photo = photo;
  }
  if (solutionPhoto !== undefined) {
    checkHash(solutionPhoto);
    media.solutionPhoto = solutionPhoto;
  }
  const scalar = row.question_type === "true_false" || row.question_type === "short_answer";
  const q = readQuestion({ ...row, correct_answer: scalar ? answer[0] : answer }, id, media);
  requireValid(JSON.stringify(q.correct_answer) === JSON.stringify(answer));
  return q;
}

function selection(value: unknown, q: Question): asserts value is string[] {
  requireValid(Array.isArray(value) && value.length <= (q.question_type === "multi_choice" ? 10 : 1));
  requireValid(value.every(k => typeof k === "string" && Object.keys(q.options).includes(k)));
  requireValid(new Set(value).size === value.length);
}

function readAttempt(value: unknown, questions: Map<string, Question>): Attempt {
  record(value);
  const { id, questionId, selected, result, at } = value;
  requireValid(typeof id === "string" && attemptIdPattern.test(id) && typeof questionId === "string");
  const q = questions.get(questionId);
  requireValid(q, "作答引用了不存在的题目");
  timestamp(at);
  selection(selected, q);
  requireValid(result === "correct" || result === "incorrect" || result === "partial");
  if (q.question_type === "short_answer") {
    requireValid(result !== "partial");
  } else {
    const round = { id: "", title: "", ids: [questionId], index: 0, selected };
    requireValid(submit(round, q, at).attempt?.result === result, "备份中的判题结果不匹配");
  }
  return { id, questionId, selected, result, at };
}

function readRound(value: unknown, questions: Map<string, Question>, attempts: Map<string, Attempt>): Round | null {
  if (value === null) return null;
  record(value);
  const { id, title, ids, index, selected, revealed } = value;
  requireValid(typeof id === "string" && localIdPattern.test(id));
  requireValid(typeof title === "string" && title.length > 0 && title.length <= 200);
  requireValid(Array.isArray(ids) && ids.every(key => typeof key === "string" && questions.has(key)));
  requireValid(new Set(ids).size === ids.length);
  requireValid(typeof index === "number" && Number.isInteger(index) && index >= 0 && index < ids.length);
  const q = questions.get(ids[index])!;
  selection(selected, q);
  requireValid(revealed === undefined || (revealed === true && q.question_type === "short_answer"));
  const round: Round = { id, title, ids, index, selected };
  if (revealed) round.revealed = true;
  for (let i = 0; i < index; i++) {
    requireValid(attempts.get(id + "/" + i)?.questionId === ids[i], "练习进度与作答记录不一致");
  }
  const graded = attempts.get(currentId(round));
  if (graded) {
    requireValid(graded.questionId === q.id && JSON.stringify(graded.selected) === JSON.stringify(selected));
    requireValid(q.question_type !== "short_answer" || revealed);
  }
  for (const key of attempts.keys()) {
    if (key.startsWith(id + "/")) requireValid(Number(key.split("/")[1]) <= index);
  }
  return round;
}

// Shared attempts anchor the two timelines, even after a clock adjustment.
// Between anchors use timestamps, putting local attempts last on equal times.
function mergeOrder(local: Attempt[], saved: Map<string, Attempt>) {
  const positions = new Map(local.map((a, index) => [a.id, index]));
  const order: string[] = [];
  const pending: Attempt[] = [];
  let cursor = 0;
  function mergeUntil(end: number) {
    for (const a of pending) {
      while (cursor < end && local[cursor].at < a.at) order.push(local[cursor++].id);
      order.push(a.id);
    }
    while (cursor < end) order.push(local[cursor++].id);
    pending.length = 0;
  }
  for (const a of saved.values()) {
    const position = positions.get(a.id);
    if (position === undefined) {
      pending.push(a);
    } else if (position >= cursor) {
      mergeUntil(position);
      order.push(local[cursor++].id);
    }
  }
  mergeUntil(local.length);
  return order;
}

function mergeNotes(raw: unknown, mapped: Map<string, string>, local: StudyData["notes"]) {
  const notes: Record<string, StudyNote> = {};
  if (raw === undefined) return notes;
  record(raw);
  for (const [source, value] of Object.entries(raw)) {
    const id = mapped.get(source);
    requireValid(id, "AI 解析引用了不存在的题目");
    record(value);
    const previous = notes[id] ?? local?.[id] ?? {};
    const next = { ...previous };
    for (const [field, text] of Object.entries(value)) {
      requireValid(field === "solution" || field === "hint" || field === "diagnosis" || field === "method",
        "备份中含有无法识别的 AI 解析字段");
      const body = noteText(text);
      if (!previous[field]) next[field] = body;
    }
    if (Object.keys(next).length > Object.keys(previous).length) notes[id] = next;
  }
  return notes;
}

export function previewRestore(text: string, local: StudyData, bundledChecksum?: string) {
  requireValid(encoder.encode(text).length <= backupLimit, tooLarge);
  const file: unknown = JSON.parse(text.replace(/^\uFEFF/, ""));
  record(file);
  requireValid(file.format === format && file.version === version, "请选择受支持的 DeepTutor 学习备份");
  const payload = file.payload;
  record(payload);
  requireValid(file.checksum === checksum(payload), "备份校验失败，文件可能已损坏");
  if (payload.learner !== undefined && bundledChecksum === undefined) {
    requireValid(payload.learner === "admin" || payload.learner === "zmx");
    requireValid(payload.learner === currentUser(local), "这份备份属于 " + payload.learner + "，请先切换用户再恢复。");
  }
  const { questions, attempts, photos, createdAt, showExamples, offline } = payload;
  timestamp(createdAt);
  requireValid(Array.isArray(questions) && Array.isArray(attempts) && Array.isArray(photos) && typeof showExamples === "boolean");
  if (bundledChecksum !== undefined) {
    requireValid(file.checksum === bundledChecksum && questions.length > 0 && attempts.length === 0 &&
      payload.round === null && !showExamples && payload.notes === undefined && offline === undefined, "内置题库内容与安装包不符");
  }

  if (offline !== undefined) record(offline);
  const saved = questions.map(readSavedQuestion);
  const byId = new Map(examples.map(q => [q.id, q]));
  const existing = new Map(local.questions.map(q => [q.id, q]));
  const content = new Map(local.questions.map(q => [fingerprint(q), q.id]));
  const mapped = new Map(examples.map(q => [q.id, q.id]));
  const added: Question[] = [];
  const updates = new Map<string, Question>();
  for (const q of saved) {
    requireValid(!byId.has(q.id), "备份包含重复的题目编号");
    byId.set(q.id, q);
    const key = fingerprint(q);
    const previous = existing.get(q.id);
    requireValid(!previous || fingerprint(previous) === key, "同一编号的题目内容不同，已停止恢复");
    // A revision can return to an earlier answer. Both IDs must still be
    // available to historical rounds, even when their contents are identical.
    const target = previous || offline ? q.id : content.get(key) ?? q.id;
    if (!previous && (offline || !content.has(key))) {
      added.push(q);
      content.set(key, target);
    } else {
      const current = updates.get(target) ?? existing.get(target);
      if (current) {
        const section = !current.textbook_section_id && !textbookFor(current) && textbookFor(q);
        const explanation = !current.explanation && q.explanation;
        if (section || explanation) {
          updates.set(target, { ...current, ...(explanation && { explanation }),
            ...(section && { textbook_section_id: section.id, tags: tagsWithSection(current.tags, section.id) }) });
        }
      }
    }
    mapped.set(q.id, target);
  }
  const images = readPhotos(photos, photoIds(saved));
  const savedHistory = new Map<string, Attempt>();
  const localHistory = new Map(local.attempts.map(a => [a.id, a]));
  const incoming: Attempt[] = [];
  for (const row of attempts) {
    const a = readAttempt(row, byId);
    requireValid(!savedHistory.has(a.id), "备份包含重复的作答编号");
    savedHistory.set(a.id, a);
    const remapped = { ...a, questionId: mapped.get(a.questionId)! };
    const previous = localHistory.get(a.id);
    if (previous) {
      requireValid(previous.questionId === remapped.questionId && previous.at === a.at && previous.result === a.result &&
        JSON.stringify(previous.selected) === JSON.stringify(a.selected), "同一次作答有不同结果，已停止恢复");
    } else {
      incoming.push(remapped);
    }
  }

  const change: Change = { questions: added, photos: images };
  if (updates.size) change.updates = [...updates.values()];
  const notes = mergeNotes(payload.notes, mapped, local.notes);
  const updatedNotes = new Set(Object.keys(notes));
  if (updatedNotes.size) change.notes = notes;
  if (offline) {
    const catalog = offline.catalog as CatalogRow[];
    catalogTree(catalog);
    const { archived } = offline;
    requireValid(Array.isArray(archived) && new Set(archived).size === archived.length &&
      archived.every(id => typeof id === "string" && byId.has(id) && !examples.some(q => q.id === id)),
      "历史版本引用了不存在的题目");
    const computer = mergeNotes(offline.notes, mapped, local.sync?.notes);
    // Live records are updated only by the paired computer, never by an older backup.
    for (const link of Object.values(local.sync?.links ?? {})) delete computer[link.local];
    for (const id of Object.keys(computer)) updatedNotes.add(id);
    const base = local.sync ?? { links: {}, archived: [], catalog, notes: {} };
    change.sync = { ...base, notes: { ...base.notes, ...computer },
      archived: [...base.archived, ...archived.filter(id => !existing.has(id))] };
  }
  const noteCount = updatedNotes.size;
  const round = readRound(payload.round, byId, savedHistory);
  const isEmpty = !local.questions.length && !local.attempts.length && !local.round &&
    !local.users?.other.round && !local.users?.other.attempts.length;
  if (isEmpty) change.showExamples = showExamples;
  if (incoming.length) change.history = { added: incoming, order: mergeOrder(local.attempts, savedHistory) };
  if (local.round) {
    const active = local.round;
    requireValid(!incoming.some(a => a.id.startsWith(active.id + "/")),
      "备份中同一轮练习的进度更靠前，请先结束本机这轮练习");
  } else if (round && !local.attempts.some(a => a.id.startsWith(round.id + "/"))) {
    const ids = round.ids.map(id => mapped.get(id)!);
    requireValid(new Set(ids).size === ids.length, "练习中包含重复题目");
    change.round = { ...round, ids };
  }
  return {
    change, createdAt, questionCount: added.length, attemptCount: incoming.length,
    skippedQuestions: saved.length - added.length, skippedAttempts: attempts.length - incoming.length,
    photoCount: images.length, noteCount, updatedCount: updates.size,
    progress: local.round ? "保留本机正在进行的练习" : change.round ? "恢复备份中的练习进度" : "保留本机练习状态",
  };
}
