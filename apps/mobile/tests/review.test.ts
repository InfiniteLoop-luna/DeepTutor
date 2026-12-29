import assert from "node:assert/strict";
import { test } from "node:test";
import { createBackup, previewRestore } from "../src/backup";
import { examples } from "../src/samples";
import { dateAt, dayOffset, reviewQueue, reviewStates, schedule, weeklyStats, type Memory } from "../src/scheduler";
import { applyChange, choose, start, submit, type Attempt, type StudyData } from "../src/study";

test("the mobile review schedule matches the Python practice scheduler across grades and clock changes", () => {
  // Output of scheduler.py schedule() starting at 1700000000, default retention.
  const steps: [Attempt["result"], number, number, number, number][] = [
    ["incorrect", 0, 0.40255, 7.1949, 1700000600],
    ["partial", 600, 0.33807814525704416, 7.629716592535108, 1700087000],
    ["correct", 86400, 1.9580357936187913, 7.609452603520555, 1700259800],
    ["correct", 259200, 6.445780936562845, 7.589281828855469, 1700864600],
    ["incorrect", 3628800, 2.9253880604545435, 8.347963394905094, 1703975600],
    ["correct", 600, 4.118277103444792, 8.324395470599638, 1704321200],
    ["partial", 691200, 6.0451202288740635, 8.571580004479822, 1705185200],
    ["correct", -777600, 8.510146247836524, 8.546983443770323, 1704666800],
  ];
  let now = 1700000000;
  let state: Memory | undefined;
  for (const [grade, seconds, stability, difficulty, due] of steps) {
    now += seconds;
    state = schedule(state, grade, now * 1000);
    assert.equal(state.last, now * 1000);
    assert.equal(state.due, due * 1000);
    assert.ok(Math.abs(state.stability - stability) < 1e-10);
    assert.ok(Math.abs(state.difficulty - difficulty) < 1e-10);
  }
});

const [single, multi] = examples;
function answer(q: typeof single, key: string, at: number) {
  return submit(choose(start("练习", [q]), q, key), q, at).attempt!;
}

test("the calendar rebuilds after restore and only schedules seen, visible questions once", async () => {
  const empty: StudyData = { questions: [], attempts: [], round: null, showExamples: true };
  const at = Date.now();
  const attempts = [answer(single, "C", at), answer(multi, "A", at + 1), answer(single, "B", at - 1)];
  const states = reviewStates(attempts);
  const queue = reviewQueue(examples, states);
  assert.deepEqual(queue, [{ q: single, due: at - 1 + 600_000 }, { q: multi, due: at + 1 + 86_400_000 }]);
  assert.deepEqual(reviewQueue([], states), []);
  const json = await createBackup({ ...empty, attempts }, async () => assert.fail("no photos"));
  const data = applyChange(empty, previewRestore(json, empty).change);
  assert.deepEqual(reviewQueue(examples, reviewStates(data.attempts)), queue);
  const again = applyChange(data, previewRestore(json, data).change);
  assert.deepEqual(reviewStates(again.attempts), states);
});

test("the past seven local dates include today, exclude next midnight and count only full credit", () => {
  const today = new Date(2026, 0, 2, 18, 20);
  const midnight = (offset: number) => dateAt(today, offset).getTime();
  assert.equal(dayOffset(midnight(-6), today), -6);
  assert.equal(dayOffset(midnight(1) - 1, today), 0);
  const days = weeklyStats([
    answer(single, "A", midnight(-6) - 1),
    answer(single, "C", midnight(-6)),
    answer(multi, "A", midnight(0) - 1),
    answer(single, "A", midnight(0)),
    answer(single, "C", midnight(1) - 1),
    answer(single, "C", midnight(1)),
  ], today);
  assert.deepEqual(days.map(d => [d.date.getDate(), d.total, d.right]), [
    [27, 1, 1], [28, 0, 0], [29, 0, 0], [30, 0, 0], [31, 0, 0], [1, 1, 0], [2, 2, 1],
  ]);
});
