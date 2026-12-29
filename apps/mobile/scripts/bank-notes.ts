import type { DatabaseSync, SQLOutputValue } from "node:sqlite";
import { digest } from "../src/photos";
import { noteText, type StudyNote } from "../src/study";

type Row = Record<string, SQLOutputValue>;

// Match json.dumps(sort_keys=True) in practice/{variants,hints}.py and
// video_lesson/question_storyboard.py, including Python's separator spacing.
function sortedJSON(value: unknown): string {
  if (Array.isArray(value)) return "[" + value.map(sortedJSON).join(", ") + "]";
  if (value && typeof value === "object") {
    const fields = Object.entries(value).sort(([a], [b]) => a === b ? 0 : a < b ? -1 : 1);
    return "{" + fields.map(([k, v]) => JSON.stringify(k) + ": " + sortedJSON(v)).join(", ") + "}";
  }
  return JSON.stringify(value);
}

function sourceHash(value: unknown, ascii = false) {
  let json = sortedJSON(value);
  if (ascii) json = json.replace(/[\u007f-\uffff]/g, c => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"));
  return digest(new TextEncoder().encode(json));
}

function valueOfText(value: unknown) {
  return typeof value === "string" ? value.trim() : "";
}

function lessonText(scenes: { kind: string; title?: string; beats: { markdown: string }[] }[]) {
  return scenes.filter(s => s.kind === "step" || s.kind === "answer").map(s => {
    const title = s.kind === "answer" ? "结论" : valueOfText(s.title);
    return [title, ...s.beats.map(b => valueOfText(b.markdown))].filter(Boolean).join("\n");
  }).join("\n\n");
}

export function readNotes(db: DatabaseSync, rows: Row[], diagnoses = true) {
  const notes = new Map<number, StudyNote>();
  let staleNotes = 0;
  const columns = new Set(db.prepare("PRAGMA table_info(notebook_entries)").all().map(r => r.name));
  const fields = ["section_title", ...(diagnoses ? ["ai_judgment"] : [])].filter(name => columns.has(name));
  const extra = fields.length ? db.prepare("SELECT " + fields.join(", ") + " FROM notebook_entries WHERE id=?") : null;
  const tables = new Set(db.prepare("SELECT name FROM sqlite_master WHERE type='table'").all().map(r => r.name));
  const plans = tables.has("question_variant_plans") ? db.prepare(
    "SELECT question_digest, core_method, analysis, method_table FROM question_variant_plans WHERE entry_id=?") : null;
  const hints = tables.has("practice_question_hints") ? db.prepare(
    "SELECT question_digest, hint_level_1, hint_level_2 FROM practice_question_hints WHERE entry_id=?") : null;
  const lessons = tables.has("question_lesson_plans") ? db.prepare(
    "SELECT digest, storyboard FROM question_lesson_plans WHERE entry_id=?") : null;

  for (const row of rows) {
    const id = Number(row.id);
    const note: StudyNote = {};
    const meta = extra?.get(id);
    const diagnosis = valueOfText(meta?.ai_judgment);
    if (diagnosis) note.diagnosis = noteText(diagnosis);
    const plan = plans?.get(id);
    const hint = hints?.get(id);
    const lesson = lessons?.get(id);
    if (plan || hint || lesson) {
      const options = JSON.parse(String(row.options_json || "{}"));
      if (plan || hint) {
        const target = sourceHash({
          question: String(row.question || "").replace(/!\[[^\]]*\]\([^)]*\)/g, "").trim(),
          question_type: row.question_type || "", options: options || {},
          correct_answer: row.correct_answer || "", explanation: row.explanation || "",
          topic: meta?.section_title || row.material_title || "",
        });
        const context: Record<string, string> = {};
        if (plan?.question_digest === target) {
          const core = valueOfText(plan.core_method);
          const analysis = valueOfText(plan.analysis);
          if (core) context.core_method = [...core].slice(0, 800).join("");
          if (analysis) context.mother_analysis = [...analysis].slice(0, 1200).join("");
          const table = valueOfText(plan.method_table).split("\n").filter(line => !/^[\s|:-]+$/.test(line))
            .map(line => line.replace(/^\||\|$/g, "").replace(/\s*\|\s*/g, " · ")).join("\n");
          const method = [core, analysis, table].filter(Boolean).join("\n\n");
          if (method) note.method = noteText(method);
        } else if (plan) staleNotes++;
        if (hint && hint.question_digest === sourceHash([target, context], true)) {
          const text = [hint.hint_level_1, hint.hint_level_2].map(valueOfText).filter(Boolean).join("\n\n");
          if (text) note.hint = noteText(text);
        } else if (hint) staleNotes++;
      }
      if (lesson) {
        const board = JSON.parse(String(lesson.storyboard));
        // Check the question against the sources captured when the lesson was generated.
        // Never export source paths, audio, recordings, drawings or rendering jobs.
        if (board.source === "ai") {
          const hash = sourceHash({ question: row.question, options, explanation: row.explanation,
            correct_answer: row.correct_answer, textbook_section_id: row.textbook_section_id,
            pdf_sources: board.pdf_sources ?? [] });
          if (hash === lesson.digest) note.solution = noteText(lessonText(board.scenes));
          else staleNotes++;
        }
      }
    }
    if (Object.keys(note).length) notes.set(id, note);
  }
  return { notes, staleNotes };
}
