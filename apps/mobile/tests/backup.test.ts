import assert from "node:assert/strict";
import { test } from "node:test";
import { backupLimit, createBackup, previewRestore } from "../src/backup";
import { parsePhoto } from "../src/photos";
import { localId, readQuestion } from "../src/questions";
import { examples } from "../src/samples";
import { applyChange, choose, latestAnswers, next, selfAssess, start, submit, type StudyData } from "../src/study";

const empty: StudyData = { questions: [], attempts: [], round: null, showExamples: true };
const photo = parsePhoto(btoa("\xff\xd8\xfftest\xff\xd9"));
const read = async () => photo.data;
const item = readQuestion({ question_type: "short_answer" }, undefined, {
  photo: photo.hash, solutionPhoto: photo.hash,
});
const [single, multi] = examples;
const grade = (key: string, at: number) =>
  submit(choose(start("练习", [single]), single, key), single, at).attempt!;

test("merge missing AI and reference explanations by question identity, retaining phone notes, tags and scores", async () => {
  const local = readQuestion({ type: "简答题", question: "计算", answer: "3", tags: ["本机"] });
  const other = { ...local, tags: ["电脑"], id: localId(), explanation: "原题解析" };
  const before = { ...empty, questions: [local], attempts: [grade("B", 123)],
    notes: { [local.id]: { solution: "手机解析" } } };
  const notes = { [other.id]: { solution: "旧解析", hint: "提示", diagnosis: "错因", method: "公式" },
    [single.id]: { hint: "示例题提示" } };
  const json = await createBackup({ ...empty, questions: [other], notes, showExamples: false }, read);
  assert.throws(() => previewRestore(json, empty, JSON.parse(json).checksum), /内置题库/);
  const plan = previewRestore(json, before);
  assert.deepEqual([plan.questionCount, plan.noteCount, plan.updatedCount], [0, 2, 1]);
  const after = applyChange(before, plan.change);
  assert.deepEqual(after.questions, [{ ...local, explanation: "原题解析" }]);
  assert.deepEqual(after.attempts, before.attempts);
  assert.deepEqual(after.notes, {
    [local.id]: { ...notes[other.id], solution: "手机解析" }, [single.id]: notes[single.id],
  });
  assert.equal(previewRestore(json, after).noteCount, 0);
  assert.deepEqual(applyChange(empty, previewRestore(await createBackup(after, read), empty).change), after);
});

test("unknown fields, orphan notes and invalid note text stop restore before writes", async () => {
  for (const notes of [{ [localId()]: { hint: "孤立" } }, { [single.id]: { key: "secret" } },
    { [single.id]: { hint: null } }, { [single.id]: { solution: " " } }]) {
    const json = await createBackup({ ...empty, notes: notes as StudyData["notes"] }, read);
    assert.throws(() => previewRestore(json, empty), /解析/);
  }
});

test("a short answer needs a reference and can only be assessed after revealing it", () => {
  assert.throws(() => readQuestion({ question_type: "short_answer", question: "推导" }), /参考答案/);
  assert.throws(() => readQuestion({ type: "简答题", question: "求解", answer: "3", options: ["a"] }), /选项/);
  const text = readQuestion({ type: "简答题", question: "求解", answer: "x = 3" });
  assert.deepEqual(text.correct_answer, ["x = 3"]);
  assert.deepEqual(item.correct_answer, []);
  const round = start("练习", [item, single]);
  assert.throws(() => selfAssess(round, item, true), /参考答案/);
  const shown = { ...round, revealed: true };
  assert.throws(() => submit(shown, item));
  assert.equal(selfAssess(shown, item, false).attempt?.result, "incorrect");
  assert.equal(selfAssess(shown, item, true).attempt?.result, "correct");
  assert.equal(next(shown)?.revealed, undefined);
});

test("a clean device recovers photo-only questions, settings, results and the current selection", async () => {
  const shown = { ...start("练习", [item, multi]), revealed: true };
  const saved = { ...empty, questions: [item], round: shown, showExamples: false };
  const ungraded = previewRestore(await createBackup(saved, read), empty);
  assert.deepEqual(applyChange(empty, ungraded.change), saved);
  const after = applyChange(saved, selfAssess(shown, item, false, 50));
  after.round = choose(next(shown)!, multi, "A");
  const json = await createBackup(after, read);
  const plan = previewRestore("\uFEFF" + json, empty);
  assert.deepEqual(plan.change.photos, [photo]);
  assert.equal(plan.photoCount, 1);
  assert.equal(plan.attemptCount, 1);
  assert.equal(plan.questionCount, 1);
  const restored = applyChange(empty, plan.change);
  assert.deepEqual(restored, after);
  assert.deepEqual(applyChange(restored, previewRestore(json, restored).change), restored);
});

test("restoring a duplicate remaps its history to the local question and keeps local progress", async () => {
  const localItem = { ...item, id: localId(), tags: ["数学"], explanation: "本机解析" };
  const local = { ...empty, questions: [localItem], round: start("正在练习", [single]) };
  const round = { ...start("旧进度", [item]), revealed: true };
  const saved = applyChange({ ...empty, questions: [item], showExamples: false }, selfAssess(round, item, false));
  const json = await createBackup(saved, read);
  const plan = previewRestore(json, local);
  assert.equal(plan.skippedQuestions, 1);
  const merged = applyChange(local, plan.change);
  assert.deepEqual(merged.questions, [localItem]);
  assert.equal(merged.attempts[0].questionId, localItem.id);
  assert.equal(merged.showExamples, true);
  assert.deepEqual(merged.round, local.round);
  assert.equal(previewRestore(json, merged).skippedAttempts, 1);
  const noRound = previewRestore(json, { ...local, round: null });
  assert.deepEqual(noRound.change.round?.ids, [localItem.id]);
  assert.equal(previewRestore(json, { ...merged, round: null }).change.round, undefined);
  assert.throws(() => previewRestore(json, { ...local, round }), /同一轮/);
});

test("a shared answer anchors earlier and later answers across device clock changes", async () => {
  const earliest = grade("A", 300);
  const shared = grade("A", 200);
  const recent = grade("C", 100);
  const saved = { ...empty, attempts: [earliest, shared, recent] };
  const json = await createBackup(saved, read);
  for (const attempts of [[shared], [earliest, shared], [shared, recent], [earliest, recent]]) {
    const local = { ...empty, attempts };
    const merged = applyChange(local, previewRestore(json, local).change);
    assert.deepEqual(merged.attempts, saved.attempts);
    assert.equal(latestAnswers(merged.attempts).get(single.id)?.result, "correct");
  }
  const local = { ...empty, attempts: [grade("C", 100)] };
  const old = await createBackup({ ...empty, attempts: [grade("B", 100)] }, read);
  assert.deepEqual(applyChange(local, previewRestore(old, local).change).attempts.at(-1), local.attempts[0]);
});

test("broken, oversized or unsupported backups are rejected before writing", async () => {
  assert.throws(() => previewRestore("{", empty), SyntaxError);
  assert.throws(() => previewRestore('{"version":2}', empty), /受支持/);
  assert.throws(() => previewRestore(" ".repeat(backupLimit + 1), empty), /32 MiB/);
  const json = await createBackup(empty, read);
  assert.throws(() => previewRestore(json.replace("true", "false"), empty), /校验/);
  const withImage = { ...empty, questions: [item] };
  await assert.rejects(createBackup(withImage, async () => { throw new Error("missing"); }), /图片缺失/);
  await assert.rejects(createBackup(withImage, async () => btoa("\xff\xd8\xffother\xff\xd9")), /损坏/);
  assert.throws(() => parsePhoto(btoa("not an image")), /格式/);
  assert.throws(() => parsePhoto(photo.data, "0".repeat(64)), /校验/);
  assert.throws(() => parsePhoto("x".repeat(2_796_205)), /2 MiB/);
});

test("checksummed data must also have valid grades, references and consistent progress", async () => {
  const attempt = grade("A", 100);
  const history = (attempts: StudyData["attempts"]) => createBackup({ ...empty, attempts }, read);
  const wrongGrade = await history([{ ...attempt, result: "correct" }]);
  const missing = await history([{ ...attempt, questionId: localId() }]);
  const duplicate = await history([attempt, attempt]);
  const badRound = await createBackup({ ...empty, round: next(start("练习", [single, multi])) }, read);
  assert.throws(() => previewRestore(wrongGrade, empty), /判题/);
  assert.throws(() => previewRestore(missing, empty), /不存在/);
  assert.throws(() => previewRestore(duplicate, empty), /重复/);
  assert.throws(() => previewRestore(badRound, empty), /进度/);
  const valid = await history([attempt]);
  assert.throws(() => previewRestore(valid, { ...empty, attempts: [{ ...attempt, at: 101 }] }), /同一次作答/);
  const different = { ...item, question: "本机另一道题" };
  const conflicting = await createBackup({ ...empty, questions: [item] }, read);
  assert.throws(() => previewRestore(conflicting, { ...empty, questions: [different] }), /编号/);
});
