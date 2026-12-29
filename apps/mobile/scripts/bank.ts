import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { importCount, importLimit, readQuestion } from "../src/questions";

// Keep session content, IDs, learner answers and app settings on the computer.
// Match the question bank's exclusion of conversations in the recycle bin.
export function bankQuery(withSources = false, withSection = withSources) {
  return `
  SELECT n.id, n.question, n.question_type, n.correct_answer, n.explanation,
         n.options_json, n.parts_json,
         ${withSources ? "n.material_title," : ""}
         ${withSection ? "n.textbook_section_id," : ""}
         (SELECT json_group_array(c.name ORDER BY c.id)
          FROM notebook_entry_categories ec JOIN notebook_categories c ON c.id = ec.category_id
          WHERE ec.entry_id = n.id) AS tags
    FROM notebook_entries n
   WHERE NOT EXISTS (SELECT 1 FROM sessions s WHERE s.id = n.session_id AND s.deleted_at IS NOT NULL)
     AND (? IS NULL OR EXISTS (
       SELECT 1 FROM notebook_entry_categories ec JOIN notebook_categories c ON c.id = ec.category_id
        WHERE ec.entry_id = n.id AND c.name = ?
     ))
   ORDER BY n.id
  `;
}

export function exportBank(database: string, directory: string, tag?: string) {
  const db = new DatabaseSync(database, { readOnly: true });
  const skipped: { id: number; reason: string }[] = [];
  let count = 0;
  let files = 0;
  let items: string[] = [];
  let bytes = 2; // Outer brackets. Count UTF-8 bytes, including separators.

  function flush() {
    if (!items.length) return;
    if (!files) mkdirSync(directory, { mode: 0o700 });
    const path = join(directory, "questions-" + String(files + 1).padStart(3, "0") + ".json");
    writeFileSync(path, "[" + items.join(",") + "]", { flag: "wx", mode: 0o600 });
    files++;
    items = [];
    bytes = 2;
  }

  try {
    const hasSection = db.prepare("PRAGMA table_info(notebook_entries)").all()
      .some(column => column.name === "textbook_section_id");
    for (const row of db.prepare(bankQuery(false, hasSection)).iterate(tag ?? null, tag ?? null)) {
      let text: string;
      try {
        const q = readQuestion({
          ...row,
          options: JSON.parse(String(row.options_json || "{}")),
          parts: JSON.parse(String(row.parts_json || "[]")),
          tags: JSON.parse(String(row.tags)),
        });
        text = JSON.stringify({
          question: q.question, question_type: q.question_type,
          options: q.question_type === "true_false" || q.question_type === "short_answer" ? undefined : q.options,
          correct_answer: q.correct_answer.join(","), explanation: q.explanation, tags: q.tags,
          textbook_section_id: q.textbook_section_id,
        });
        if (Buffer.byteLength(text) + 2 > importLimit) throw new Error("单题超过文件大小限制");
      } catch (error) {
        const reason = error instanceof SyntaxError ? "选项或小问格式错误" : (error as Error).message;
        skipped.push({ id: Number(row.id), reason });
        continue;
      }
      const size = Buffer.byteLength(text);
      if (items.length === importCount || bytes + 1 + size > importLimit) flush();
      bytes += size + (items.length ? 1 : 0);
      items.push(text);
      count++;
    }
    flush();
    return { count, files, skipped };
  } finally {
    db.close();
  }
}
