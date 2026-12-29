import assert from "node:assert/strict";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { test, type TestContext } from "node:test";
import { exportBank } from "../scripts/bank";
import { makeSnapshot } from "../scripts/snapshot";
import { previewRestore } from "../src/backup";
import { parsePhoto } from "../src/photos";
import { importLimit, missingAnswer, prepareImport, typeLabel } from "../src/questions";

function fixture(t: TestContext) {
  const root = mkdtempSync(join(tmpdir(), "deeptutor-bank-"));
  const database = join(root, "history.db");
  const db = new DatabaseSync(database);
  t.after(() => {
    if (db.isOpen) db.close();
    rmSync(root, { recursive: true });
  });
  db.exec(
    "CREATE TABLE notebook_entries (" +
    "id INTEGER PRIMARY KEY, question TEXT, question_type TEXT DEFAULT 'true_false', " +
    "correct_answer TEXT DEFAULT 'T', options_json TEXT DEFAULT '{}', explanation TEXT, " +
    "parts_json TEXT DEFAULT '[]', session_id TEXT, user_answer TEXT DEFAULT 'private');" +
    "CREATE TABLE sessions (id TEXT, deleted_at REAL);" +
    "CREATE TABLE notebook_entry_categories (entry_id INTEGER, category_id INTEGER);" +
    "CREATE TABLE notebook_categories (id INTEGER, name TEXT);"
  );
  return { db, database, out: join(root, "new") };
}

function richFixture(t: TestContext) {
  const { db, database } = fixture(t);
  db.exec(
    "ALTER TABLE notebook_entries ADD COLUMN material_title TEXT;" +
    "ALTER TABLE notebook_entries ADD COLUMN textbook_section_id TEXT;" +
    "CREATE TABLE practice_sets (id INTEGER, name TEXT);" +
    "CREATE TABLE practice_set_items (entry_id INTEGER, set_id INTEGER);"
  );
  return { db, database };
}

test("offline snapshots preserve all active types, missing keys, images, sources and sets", async t => {
  const { db, database } = richFixture(t);
  const image = "![图](/api/question-notebook/practice/pdf-imports/" + "e".repeat(32) + "/excerpt/1/100/300)";
  db.exec(
    "INSERT INTO sessions VALUES ('trash', 1);" +
    "INSERT INTO notebook_entries (id,question,session_id) VALUES (1,'删除','trash');" +
    "INSERT INTO notebook_entries (id,question,question_type,options_json,correct_answer) VALUES " +
    "(2,'填空','fill_blank','{}','42'),(3,'论证','written','{}',NULL)," +
    "(4,'选哪个','single_choice','[\"选项甲\",\"选项乙\"]','')," +
    "(5,'看图" + image + image + "','single_choice','{\"A\":\"\",\"B\":\"乙\"}','B')," +
    "(6,'缺选项','single_choice','{}','简要说明');" +
    "UPDATE notebook_entries SET material_title = 'local/习题册', textbook_section_id='physics-b1-2.3'," +
    " explanation='步骤" + image + "' WHERE id=5;" +
    "INSERT INTO notebook_categories VALUES (1,'运动');INSERT INTO notebook_entry_categories VALUES (5,1);" +
    "INSERT INTO practice_sets VALUES (9,'周练'); INSERT INTO practice_set_items VALUES (5,9);"
  );
  db.close();
  const before = readFileSync(database);
  const pack = await makeSnapshot(database, (_, groups) => {
    assert.deepEqual(groups.map(g => [g.id, g.links.length]), [[5, 2], [5, 1]]);
    return groups.map((_, i) => parsePhoto(btoa("\xff\xd8\xff" + i + "\xff\xd9")));
  });
  assert.deepEqual(readFileSync(database), before);
  assert.deepEqual([pack.count, pack.missing, pack.regions, pack.photoCount], [5, 2, 3, 2]);
  assert.doesNotMatch(pack.text, /删除|private|user_answer|session_id|\/api\/|local\//);
  const empty = { questions: [], attempts: [], round: null, showExamples: true };
  const { questions, showExamples } = previewRestore(pack.text, empty).change;
  assert.equal(showExamples, false);
  assert.deepEqual(questions!.map(typeLabel), ["填空题", "书面题", "单选题", "单选题", "单选题"]);
  const [fill, written, missing, illustrated, free] = questions!;
  assert.deepEqual(fill.correct_answer, ["42"]);
  assert.deepEqual(written.correct_answer, [missingAnswer]);
  assert.equal(missing.question_type, "short_answer");
  assert.match(missing.question, /A\. 选项甲\nB\. 选项乙/);
  assert.ok(missing.tags.includes("待补答案"));
  assert.deepEqual(illustrated.tags, ["物理", "物理必修一 2.3", "套题 · 周练", "来源 · 习题册", "运动"]);
  assert.equal(illustrated.textbook_section_id, "physics-b1-2.3");
  assert.equal(illustrated.options.A, "见题图");
  assert.equal(illustrated.question_type, "single_choice");
  assert.ok(illustrated.photo && illustrated.solutionPhoto && illustrated.photo !== illustrated.solutionPhoto);
  assert.deepEqual(free.correct_answer, ["简要说明"]);
  assert.equal(previewRestore(pack.text, { ...empty, questions: questions! }).questionCount, 0);
});

test("a free-text key on a choice question preserves its answer and options for self-assessment", async t => {
  const { db, database } = richFixture(t);
  db.prepare("INSERT INTO notebook_entries (id,question,question_type,options_json,correct_answer) VALUES (1,?,?,?,?)")
    .run("两车是否相遇？", "multi_choice", JSON.stringify(["一次", "两次", "三次", "不相遇"]), "D：不相遇");
  db.close();
  const pack = await makeSnapshot(database);
  assert.equal(pack.missing, 0);
  const { questions } = previewRestore(pack.text, { questions: [], attempts: [], round: null, showExamples: true }).change;
  const [q] = questions!;
  assert.equal(q.question_type, "short_answer");
  assert.equal(q.question, "两车是否相遇？\nA. 一次\nB. 两次\nC. 三次\nD. 不相遇");
  assert.deepEqual(q.correct_answer, ["D：不相遇"]);
  assert.equal(typeLabel(q), "多选题");
});

test("only personal snapshots include matching server AI notes, never learner answers or stale lesson text", async t => {
  const { db, database } = richFixture(t);
  db.exec(
    "ALTER TABLE notebook_entries ADD COLUMN ai_judgment TEXT;" +
    "INSERT INTO notebook_entries (id,question,ai_judgment) VALUES (1,'测试','批改'),(2,'已修改',NULL);" +
    "CREATE TABLE question_variant_plans(entry_id,question_digest,core_method,analysis,method_table);" +
    "CREATE TABLE practice_question_hints(entry_id,question_digest,hint_level_1,hint_level_2);" +
    "CREATE TABLE question_lesson_plans(entry_id,digest,storyboard);"
  );
  // Digests produced by the server's sorted json.dumps with its two Unicode policies.
  const plan = "cf72265b3965ab9079dc4a6252b391f32598bcaff64a60ee467c472bae12c2d7";
  const hint = "a1e218dc94f53bbcaf8bfa0e35b94c1b98891fee104d8b3a822e61e725482ebc";
  const lesson = "977f17ad9a9c63b33219978c183c6b916ce7a4295798b83f3a86cd7fd2827b94";
  for (const id of [1, 2]) {
    db.prepare("INSERT INTO question_variant_plans VALUES (?,?,'公式','方法','')").run(id, plan);
    db.prepare("INSERT INTO practice_question_hints VALUES (?,?,'第一步','第二步')").run(id, hint);
    db.prepare("INSERT INTO question_lesson_plans VALUES (?,?,?)").run(id, lesson, JSON.stringify({
      source: "ai", pdf_sources: [], scenes: [
        { kind: "question", beats: [{ markdown: "private" }] },
        { kind: "step", title: "思路", beats: [{ markdown: "推导", narration: "private" }] },
      ],
    }));
  }
  const bundle = await makeSnapshot(database);
  assert.equal(bundle.noteCount, 0);
  assert.doesNotMatch(bundle.text, /notes|批改|第一步|公式|推导|private/);
  const local = await makeSnapshot(database, undefined, true);
  assert.equal(local.staleNotes, 3);
  assert.doesNotMatch(local.text, /private|ai_judgment|user_answer|entry_id/);
  const { questions, notes } = JSON.parse(local.text).payload;
  assert.deepEqual(notes, {
    [questions[0].id]: { diagnosis: "批改", hint: "第一步\n\n第二步", method: "公式\n\n方法", solution: "思路\n推导" },
  });
});

test("offline snapshot stops instead of silently omitting unsupported entries", async t => {
  const { db, database } = richFixture(t);
  await assert.rejects(makeSnapshot(database), /没有可用题目/);
  db.exec("INSERT INTO notebook_entries (id,question) VALUES (1,'普通题'),(2,'![图](https://example.org/file.jpg)')");
  await assert.rejects(makeSnapshot(database), /#2.*图像/);
  db.exec("UPDATE notebook_entries SET question='小问', parts_json='[{}]' WHERE id=2");
  await assert.rejects(makeSnapshot(database), /#2.*小问/);
});

test("exports only active standalone questions, excluding private data, and never overwrites", t => {
  const { db, database, out } = fixture(t);
  db.exec(
    "INSERT INTO sessions VALUES ('trash', 1);" +
    "INSERT INTO notebook_entries (id, question, session_id) VALUES " +
    "(1,'删除','trash'),(2,'一是自然数。',NULL),(3,'![图](external.png)',NULL),(4,'判断题',NULL);" +
    "INSERT INTO notebook_entries (id, question, question_type, options_json, correct_answer) VALUES " +
    "(5,'质数有哪些？','multi_choice','[\"2\",\"4\",\"7\"]','A,C')," +
    "(6,'主观题','short_answer','{}','x'),(7,'损坏的数据','single_choice','{','A');" +
    "INSERT INTO notebook_categories VALUES (1, '数学'),(2, '数论');" +
    "INSERT INTO notebook_entry_categories VALUES (2,1),(5,2),(5,1);"
  );
  db.close();
  const before = readFileSync(database);
  const report = exportBank(database, out);
  assert.equal(report.count, 4);
  assert.equal(report.files, 1);
  assert.deepEqual(report.skipped.map(s => s.id), [3, 7]);
  const file = join(out, "questions-001.json");
  const json = readFileSync(file, "utf8");
  assert.doesNotMatch(json, /private|删除|session_id|"id"|user_answer/);
  const { added } = prepareImport(JSON.parse(json), []);
  assert.deepEqual(added[2].tags, ["数学", "数论"]);
  assert.deepEqual(added[2].correct_answer, ["A", "C"]);
  assert.deepEqual(added[3].correct_answer, ["x"]);
  assert.throws(() => exportBank(database, out), { code: "EEXIST" });
  assert.equal(readFileSync(file, "utf8"), json);
  assert.equal(exportBank(database, out + "filtered", "数论").count, 1);
  assert.equal(exportBank(database, out + "empty", "未知").count, 0);
  assert.equal(existsSync(out + "empty"), false);
  assert.deepEqual(readFileSync(database), before);
});

test("lightweight exports retain the textbook ID when present in the source", t => {
  const { db, database, out } = fixture(t);
  db.exec("ALTER TABLE notebook_entries ADD COLUMN textbook_section_id TEXT;" +
    "INSERT INTO notebook_entries (id,question,textbook_section_id) VALUES (1,'判断','b1-4.2.1')");
  db.close();
  assert.equal(exportBank(database, out).count, 1);
  const [row] = JSON.parse(readFileSync(join(out, "questions-001.json"), "utf8"));
  assert.equal(row.textbook_section_id, "b1-4.2.1");
  assert.deepEqual(row.tags, ["数学", "数学必修一 4.2.1"]);
});

test("splits exports at both the question limit and the UTF-8 byte limit", t => {
  const { db, database, out } = fixture(t);
  db.exec("BEGIN");
  const insert = db.prepare("INSERT INTO notebook_entries (question) VALUES (?)");
  for (let i = 0; i < 500; i++) insert.run("题号 " + i);
  for (let i = 0; i < 100; i++) insert.run("题".repeat(19_000) + i);
  db.exec("COMMIT");
  db.close();
  assert.deepEqual(exportBank(database, out), { count: 600, files: 3, skipped: [] });
  let total = 0;
  for (let i = 0; i < 3; i++) {
    const raw = readFileSync(join(out, "questions-00" + (i + 1) + ".json"));
    assert.ok(raw.length <= importLimit);
    const { added } = prepareImport(JSON.parse(raw.toString()), []);
    if (i === 0) assert.equal(added.length, 500);
    total += added.length;
  }
  assert.equal(total, 600);
});
