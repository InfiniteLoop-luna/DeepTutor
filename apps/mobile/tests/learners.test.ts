import assert from "node:assert/strict";
import { test } from "node:test";
import { learnerReport } from "../src/learnerReport";
import { readQuestion } from "../src/questions";
import type { Attempt } from "../src/study";
import samples from "../src/examples.json";

test("reports count repeat answers across week boundaries and use only active questions for pending work", () => {
  const now = new Date(2026, 9, 10, 12);
  const [a, b, c, archived] = [0, 1, 2, 0].map(i => readQuestion(samples[i]));
  let seq = 0;
  function entry(questionId: string, day: number, result: Attempt["result"]): Attempt {
    return { id: "event-" + seq++, questionId, at: new Date(2026, 9, 10 + day, 10).getTime(),
      selected: ["举例选项"], result };
  }
  const attempts = [
    entry(a.id, -8, "incorrect"), entry(b.id, -6, "incorrect"), entry(archived.id, -5, "incorrect"),
    entry(a.id, -1, "partial"), entry(a.id, 0, "correct"), entry(c.id, 0, "incorrect"),
  ];
  const { report, due, reviews, next } = learnerReport("zmx", attempts, [a, b, c], now);
  assert.deepEqual(reviews, attempts.slice(3, 5));
  assert.deepEqual(due.map(d => d.q.id), [b.id, c.id]);
  assert.equal(next.q.id, a.id);
  assert.deepEqual(report, {
    learner: "zmx", generatedAt: now.getTime(), lastAt: attempts[5].at,
    total: 6, pending: 2, due: 2, overdue: 1,
    week: [
      { answers: 1, reviews: 0, correct: 0 }, { answers: 1, reviews: 0, correct: 0 },
      ...Array.from({ length: 3 }, () => ({ answers: 0, reviews: 0, correct: 0 })),
      { answers: 1, reviews: 1, correct: 0 }, { answers: 2, reviews: 1, correct: 1 },
    ],
  });
  const wire = JSON.stringify(report);
  for (const privateText of ["举例选项", "event-", a.id, a.question]) assert.ok(!wire.includes(privateText));
});
