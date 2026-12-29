import { spawnSync } from "node:child_process";
import { resolve } from "node:path";
import { DatabaseSync, type SQLOutputValue } from "node:sqlite";
import { fileURLToPath } from "node:url";
import { createBackup, previewRestore } from "../src/backup";
import { digest, parsePhoto, type Photo } from "../src/photos";
import { fingerprint, missingAnswer, readQuestion, type Question } from "../src/questions";
import { bankQuery } from "./bank";
import { readNotes } from "./bank-notes";

type Row = Record<string, SQLOutputValue>;
type Group = { id: number; links: string[] };
export type Renderer = (database: string, groups: Group[]) => Photo[];

export function render(database: string, groups: Group[]) {
  if (!groups.length) return [];
  const script = fileURLToPath(new URL("./render-bank-images.py", import.meta.url));
  const result = spawnSync(process.env.DEEPTUTOR_BANK_PYTHON || "python",
    ["-E", "-P", script, resolve(database) + "-pdf-imports"], {
      input: JSON.stringify(groups), encoding: "utf8", maxBuffer: 40 * 1024 * 1024, windowsHide: true,
    });
  if (result.error || result.status !== 0) {
    throw new Error("题图转换失败，请确认原 PDF 齐全，Python 已安装 PyMuPDF 和 Pillow。\n" +
      (result.error?.message || result.stderr.trim()));
  }
  return result.stdout.trim().split(/\r?\n/).map(line => parsePhoto(line));
}

// Keep the transaction short. Never copy the database or request image URLs.
function readBank(database: string, personal: boolean, diagnoses: boolean) {
  const db = new DatabaseSync(database, { readOnly: true });
  try {
    db.exec("BEGIN");
    const rows = db.prepare(bankQuery(true)).all(null, null);
    const sets = new Map<number, string[]>();
    if (db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='practice_sets'").get()) {
      for (const item of db.prepare(
        "SELECT i.entry_id, s.name FROM practice_set_items i JOIN practice_sets s ON i.set_id = s.id ORDER BY s.id"
      ).iterate()) {
        const id = Number(item.entry_id);
        sets.set(id, [...(sets.get(id) ?? []), "套题 · " + item.name]);
      }
    }
    return { rows, sets, personalData: personal ? readNotes(db, rows, diagnoses) : undefined };
  } finally {
    db.close();
  }
}

function collectImages(text: string, id: number, groups: Group[]) {
  const links: string[] = [];
  const clean = text.replace(/!\[[^\]]*\]\((\/api\/question-notebook\/practice\/pdf-imports\/[a-f0-9]{32}\/(?:excerpt|crop)\/[0-9/]+)\)/g,
    (_, url: string) => { links.push(url); return "\n"; }).trim();
  if (clean.includes("![") || clean.includes("/api/")) throw new Error("有无法离线保存的图像引用");
  const index = links.length ? groups.push({ id, links }) - 1 : -1;
  return { text: clean, index };
}

function prepare(row: Row, sets: string[], groups: Group[]) {
  const id = Number(row.id);
  const source = String(row.material_title || "").split(/[\\/]/).pop();
  const tags = [...sets,
    ...(source ? ["来源 · " + source] : []), ...JSON.parse(String(row.tags))];
  const stem = collectImages(String(row.question || ""), id, groups);
  const solution = collectImages(String(row.explanation || ""), id, groups);
  const parts = JSON.parse(String(row.parts_json || "[]"));
  let question = stem.text;
  let options = JSON.parse(String(row.options_json || "{}")) ?? {};
  if (stem.index >= 0) {
    // Diagram-only alternatives have a letter but no OCR text.
    for (const key of Object.keys(options)) {
      if (!String(options[key] ?? "").trim()) options[key] = "见题图";
    }
  }
  let type = String(row.question_type);
  const answer = String(row.correct_answer ?? "").trim();

  // Build 2 can self-assess a free response. Keep all original alternatives,
  // even when a source has no answer key or stores a written answer to a choice.
  const labels: Record<string, string> = {
    fill_blank: "填空题", written: "书面题", single_choice: "单选题", multi_choice: "多选题",
    true_false: "判断题", short_answer: "简答题",
  };
  let manualChoice = false;
  if (answer && ["single_choice", "multi_choice"].includes(type)) {
    // Some imported keys contain prose or just one label for a multi-select.
    // Preserve the complete answer for self-assessment instead of guessing a grade.
    try {
      readQuestion({ question: "选项检查", question_type: type, options, correct_answer: answer }, "");
    } catch {
      manualChoice = true;
    }
  }
  if (!answer || type === "fill_blank" || type === "written" || manualChoice) {
    if (!Object.hasOwn(labels, type)) throw new Error("不支持的题型 " + type);
    if (type !== "short_answer") tags.push("题型 · " + labels[type]);
    if (!answer) tags.push("待补答案");
    for (const [key, value] of Object.entries(options)) {
      const label = Array.isArray(options) ? String.fromCharCode(65 + Number(key)) : key;
      question += "\n" + label + ". " + value;
    }
    options = {};
    type = "short_answer";
  }
  return {
    id, photo: stem.index, solution: solution.index, noAnswer: !answer,
    input: { question, question_type: type, correct_answer: answer || missingAnswer, options,
      explanation: solution.text, textbook_section_id: row.textbook_section_id, tags, parts },
  };
}

function forEntry<T>(id: number, run: () => T): T {
  try {
    return run();
  } catch (error) {
    const detail = error instanceof SyntaxError ? "无法解析选项、标签或小问" : (error as Error).message;
    throw new Error("题目 #" + id + "，" + detail);
  }
}

// Publishing a sync snapshot must not serialize a full v1 backup or inherit its file size limit.
export function compileBank(database: string, renderer: Renderer = render, personal = false, diagnoses = personal) {
  const { rows, sets, personalData } = readBank(database, personal, diagnoses);
  const groups: Group[] = [];
  const items = rows.map(row => forEntry(Number(row.id), () =>
    prepare(row, sets.get(Number(row.id)) ?? [], groups)));
  const photos = renderer(database, groups);
  if (photos.length !== groups.length) throw new Error("图片数量与引用不符");
  const images = new Map(photos.map(p => [p.hash, p.data]));
  const questions = items.map(item => forEntry(item.id, () => {
    const media: Pick<Question, "photo" | "solutionPhoto"> = {};
    if (item.photo >= 0) media.photo = photos[item.photo].hash;
    if (item.solution >= 0) media.solutionPhoto = photos[item.solution].hash;
    const q = readQuestion(item.input, "", media);
    q.id = digest(new TextEncoder().encode(fingerprint(q))).slice(0, 32);
    return q;
  }));
  return { items, questions, images, personalData, groups };
}

export async function makeSnapshot(database: string, renderer: Renderer = render, personal = false) {
  const { items, questions, images, personalData, groups } = compileBank(database, renderer, personal);
  if (!items.length) throw new Error("所选数据库没有可用题目，请检查服务使用的数据目录");
  const empty = { questions: [], attempts: [], round: null, showExamples: false };
  const notes = personalData?.notes.size ? Object.fromEntries(items.flatMap(({ id }, index) => {
    const note = personalData.notes.get(id);
    return note ? [[questions[index].id, note]] : [];
  })) : undefined;
  const text = await createBackup({ ...empty, questions, notes }, async hash => images.get(hash)!, true);
  // Use the same restore validation as the phone before publishing any file.
  const check = previewRestore(text, empty, personal ? undefined : JSON.parse(text).checksum);
  if (check.questionCount !== items.length || check.photoCount !== images.size ||
      check.noteCount !== (personalData?.notes.size ?? 0)) {
    throw new Error("题目、图片或 AI 资料数量不一致，已停止导出");
  }
  return {
    text, count: check.questionCount, photoCount: check.photoCount,
    noteCount: check.noteCount, staleNotes: personalData?.staleNotes ?? 0,
    regions: groups.reduce((n, group) => n + group.links.length, 0),
    missing: items.filter(item => item.noAnswer).length,
  };
}
