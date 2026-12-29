import { dayOffset, reviewQueue, reviewStates } from "./scheduler";
import type { Question } from "./questions";
import { latestAnswers, type Attempt, type Learner } from "./study";
import type { Remote } from "./sync/client";

// Explicit wire format: neither questions nor the raw activity log are sent.
export interface LearnerReport {
  learner: Learner;
  generatedAt: number;
  lastAt: number | null;
  total: number;
  due: number;
  overdue: number;
  pending: number;
  week: { answers: number; reviews: number; correct: number }[];
}

export function learnerReport(learner: Learner, attempts: Attempt[], questions: Question[], now: Date) {
  const queue = reviewQueue(questions, reviewStates(attempts));
  const due = queue.filter(item => item.due <= now.getTime());
  const latest = latestAnswers(attempts);
  const pending = questions.filter(q => latest.has(q.id) && latest.get(q.id)!.result !== "correct");
  const week = Array.from({ length: 7 }, () => ({ answers: 0, reviews: 0, correct: 0 }));
  const seen = new Set<string>();
  const reviews = [];
  for (const a of attempts) {
    const day = week[dayOffset(a.at, now) + 6];
    if (day) day.answers++;
    // Use the entire ordered history, including questions first seen before this week.
    if (seen.has(a.questionId)) {
      reviews.push(a);
      if (day) {
        day.reviews++;
        if (a.result === "correct") day.correct++;
      }
    }
    seen.add(a.questionId);
  }
  const report: LearnerReport = {
    learner, generatedAt: now.getTime(), lastAt: attempts.at(-1)?.at ?? null, total: attempts.length,
    due: due.length, overdue: due.filter(item => dayOffset(item.due, now) < 0).length,
    pending: pending.length, week,
  };
  return { report, due, reviews, latest, next: queue[due.length] };
}

export async function sendReport(remote: Remote, report: LearnerReport) {
  const reply = await remote.request("/progress", report) as { saved?: boolean } | null;
  if (!reply?.saved) throw new Error("电脑未确认收到汇总，请重试。");
}
