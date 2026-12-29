import assert from "node:assert/strict";
import { test } from "node:test";
import { prepareImport, readQuestion } from "../src/questions";
import { choose, dailySet, start, submit } from "../src/study";
import examples from "../src/examples.json";

const { added: questions } = prepareImport(examples, []);
const [single, multi, judgement] = questions;

test("bundled questions keep distinct IDs for history, imports use new local IDs", () => {
  const ids = examples.map(row => row.id);
  assert.equal(new Set(ids).size, ids.length);
  assert.ok(ids.every(id => /^sample-\d+$/.test(id)));
  assert.ok(questions.every(q => !ids.includes(q.id)));
});

test("accepts the question bank JSON format and ignores imported identity and previous answers", () => {
  const row = {
    id: "serverId", question: "哪些是质数？", question_type: "多选",
    A: "2", B: "3", C: "4", correct_answer: "B，a", user_answer: "C", tags: "数学;数论",
  };
  const item = readQuestion(row);
  assert.notEqual(item.id, row.id);
  assert.ok(!("user_answer" in item));
  assert.deepEqual(item.tags, ["数学", "数论"]);
  assert.deepEqual(item.correct_answer, ["A", "B"]);
  const same = { ...row, options: ["2", "3", "4"], correct_answer: ["A", "B"] };
  assert.equal(prepareImport([row, same], []).added.length, 1);
  assert.equal(prepareImport([row, same], [item]).duplicates, 2);
  assert.equal(prepareImport(examples, questions).added.length, 0);
});

test("recognizes desktop T/F storage, legacy type names, compact keys and Chinese import headings", () => {
  const { added } = prepareImport([
    { 题型: "判断题", 题干: "一是质数。", 正确答案: "F", 标签: "数学", 小问: [], 解析: "一只有一个正因数。" },
    { question_type: "true_false", question: "二是质数。", options: { T: "True", F: "False" }, correct_answer: "T" },
    { 题型: "多选", 题目: "哪些是偶数？", 选项A: 2, 选项B: 3, 选项C: 4, 答案: "CA" },
    { type: "multiple_choice", question: "几是奇数？", options: [2, 3], answer: "B" },
  ], []);
  assert.deepEqual(added.map(q => q.correct_answer), [["false"], ["true"], ["A", "C"], ["B"]]);
  assert.deepEqual(added[0].tags, ["数学"]);
  assert.equal(added[0].explanation, "一只有一个正因数。");
});

test("rejects invalid or incomplete offline content before making any writes", () => {
  for (const malformed of [
    { question_type: "short_answer" },
    { question: "题".repeat(20_001) },
    { tags: ["标".repeat(101)] },
    { images: ["attachment"] },
    { question_type: "true_false", correct_answer: ["T"] },
    { question: "![截图](/api/question-notebook/practice/pdf-imports/test)" },
    { options: ["A", "<img src='https://example.org/foo.png'>"] },
    { correct_answer: "J" },
    { correct_answer: "A,B" },
    { options: { X: "x", Y: "y" } },
    { explanation: "\\includegraphics{x}" },
    { question_type: "multi_choice", correct_answer: "A,A" },
  ]) {
    assert.throws(() => prepareImport([examples[0], { ...examples[0], ...malformed }], []), /第 2 题/);
  }
  assert.throws(() => prepareImport(new Array(501).fill(examples[0]), []), /500/);
});

test("grades single choice and true/false and rejects empty or mismatched choices", () => {
  const blank = start("单选", [single]);
  assert.throws(() => choose(blank, single, "Z"));
  assert.throws(() => submit(blank, single));
  assert.throws(() => choose(blank, multi, "A"));
  const round = choose(choose(blank, single, "A"), single, "C");
  assert.deepEqual(round.selected, ["C"]);
  assert.equal(submit(round, single).attempt?.result, "correct");
  assert.equal(submit(choose(start("判断", [judgement]), judgement, "false"), judgement).attempt?.result, "incorrect");
  assert.deepEqual(readQuestion({ ...examples[2], correct_answer: false }).correct_answer, ["false"]);
});

test("multi choice distinguishes omissions, extra answers and exact matches regardless of order", () => {
  const blank = start("多选", [multi]);
  const partial = choose(blank, multi, "C");
  const full = choose(partial, multi, "A");
  assert.equal(submit(partial, multi).attempt?.result, "partial");
  assert.equal(submit(full, multi).attempt?.result, "correct");
  assert.equal(submit(choose(full, multi, "D"), multi).attempt?.result, "incorrect");
  assert.deepEqual(choose(full, multi, "A"), partial);
});

test("daily practice prioritizes unresolved mistakes then unseen questions", () => {
  const correct = submit(choose(start("单选", [single]), single, "C"), single).attempt!;
  const mistake = submit(choose(start("多选", [multi]), multi, "C"), multi).attempt!;
  const ordered = dailySet(questions, [correct, mistake]);
  assert.equal(ordered.length, 5);
  assert.equal(ordered[0].id, multi.id);
  assert.equal(ordered[1].id, judgement.id);
  assert.ok(!ordered.includes(single));
});
