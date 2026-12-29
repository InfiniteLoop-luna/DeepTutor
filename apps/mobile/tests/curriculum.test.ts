import assert from "node:assert/strict";
import { test } from "node:test";
import { createBackup, previewRestore } from "../src/backup";
import {
  locationTags, subjects, textbookFor, textbookGroups, textbookLabel, textbookNodes, unfiled,
} from "../src/curriculum";
import { fingerprint, readQuestion } from "../src/questions";
import { applyChange, type StudyData } from "../src/study";

const empty: StudyData = { questions: [], attempts: [], round: null, showExamples: false };
const noPhotos = async () => { throw new Error("Unexpected image"); };
const item = (question: string, section = "", tags: string[] = []) => readQuestion({
  type: "简答题", question, answer: "3", textbook_section_id: section, tags,
});

test("all bundled chapters and sections accept old iPhone labels and the server ID", () => {
  assert.deepEqual(subjects.map(s => s.id), ["math", "physics", "chemistry"]);
  assert.equal(subjects.flatMap(s => s.children).length, 16);
  const nodes = [...textbookNodes.values()];
  assert.equal(nodes.filter(n => n.path.length === 3).length, 65);
  assert.equal(nodes.filter(n => n.path.length > 3).length, 287);
  for (const { id, path } of nodes) {
    if (path.length < 3) continue;
    assert.equal(textbookFor({ tags: locationTags(id) })?.id, id);
    assert.equal(textbookFor({ tags: [id] })?.id, id);
    assert.equal(textbookFor({ tags: [], textbook_section_id: id })?.id, id);
  }
  assert.equal(textbookLabel("b1-4.2.2"),
    "数学 · 必修第一册 · 第4章 指数函数与对数函数 · 4.2 指数函数 · 4.2.2 指数函数的图象和性质");
  assert.match(textbookLabel("chemistry-b1-2.e1"), /化学 · 必修第一册 · 第2章 .* · 实验活动1 配制/);
});

test("chapter and subject totals include direct questions and descendants exactly once in list order", () => {
  const chapter = item("整章", "b1-4");
  const child = item("细分", "", ["数学", "数学必修一 4.2.2", "教材·必修第一册 §4.2.2 指数函数"]);
  const section = item("小节", "b1-4.2");
  const other = item("相邻", "b1-4.3.2");
  const volume = item("另一册", "x1-1.1");
  const physics = item("不同科目", "physics-b1-2.3");
  const chemistry = item("实验", "", ["化学", "化学必修一 2.e1"]);
  const missing = item("尚未归类", "", ["数学", "函数"]);
  const list = [chapter, child, physics, section, other, chemistry, volume, missing];
  const groups = textbookGroups(list);
  assert.deepEqual(groups.get(""), list);
  assert.deepEqual(groups.get("math"), [chapter, child, section, other, volume]);
  assert.deepEqual(groups.get("b1-4"), [chapter, child, section, other]);
  assert.deepEqual(groups.get("b1-4.2"), [child, section]);
  assert.deepEqual(groups.get("b1-4.2.2"), [child]);
  assert.deepEqual(groups.get("physics-b1"), [physics]);
  assert.deepEqual(groups.get("chemistry-b1-2"), [chemistry]);
  assert.deepEqual(groups.get(unfiled), [missing]);
  assert.deepEqual(textbookGroups([child, other]).get("b1-4.2"), [child]);
});

test("prefer a structured selection, keep unresolved labels unfiled, never guess from a topic", () => {
  const old = ["教材·必修第一册 §4.3.2 对数的运算"];
  assert.equal(textbookFor({ tags: old })?.id, "b1-4.3.2");
  assert.equal(textbookFor({ tags: ["教材·必修第一册 第3章 函数的概念与性质"] })?.id, "b1-3");
  assert.equal(textbookFor({ tags: [...old, "教材·必修第一册 第3章"] }), undefined);
  assert.equal(textbookFor({ tags: [...old, "物理必修一 2.3"] })?.id, "physics-b1-2.3");
  assert.equal(textbookFor({ tags: old, textbook_section_id: "x1-1" })?.id, "x1-1");
  assert.equal(textbookFor({ tags: old, textbook_section_id: "local-unrecognized" }), undefined);
  assert.equal(textbookFor({ tags: ["指数函数", "必修一", "4.2"] }), undefined);
});

test("restoring a classified question can fill a missing location without replacing a phone classification", async () => {
  const source = item("同一道题", "physics-b1-2.3", ["运动"]);
  const backup = await createBackup({ ...empty, questions: [source] }, noPhotos);
  assert.deepEqual(source.tags, ["物理", "物理必修一 2.3", "运动"]);
  for (const tags of [["本机"], Array.from({ length: 20 }, (_, i) => "标签" + i)]) {
    const local = item("同一道题", "", tags);
    assert.equal(fingerprint(source), fingerprint(local));
    const before = { ...empty, questions: [local] };
    const plan = previewRestore(backup, before);
    assert.deepEqual([plan.questionCount, plan.updatedCount], [0, 1]);
    const after = applyChange(before, plan.change);
    const [updated] = after.questions;
    assert.equal(updated.id, local.id);
    assert.equal(updated.textbook_section_id, "physics-b1-2.3");
    assert.ok(tags.every(t => updated.tags.includes(t)));
    assert.equal(previewRestore(backup, after).updatedCount, 0);
    const restored = previewRestore(await createBackup(after, noPhotos), empty);
    assert.deepEqual(restored.change.questions, [updated]);
  }
  for (const q of [item("同一道题", "b1-3"), item("同一道题", "", ["数学必修一 4.2.2"])]) {
    assert.equal(previewRestore(backup, { ...empty, questions: [q] }).updatedCount, 0);
  }
});
