import type { Question } from "./questions";
import type { Attempt } from "./study";

// Match deeptutor/services/practice/scheduler.py (FSRS-5, default 90% retention).
// JS events and due times are in milliseconds. Memory intervals are in days.
const day = 86_400_000;
const retention = 0.9;
const factor = 0.9 ** -2 - 1;
const w = [
  0.40255, 1.18385, 3.173, 15.69105, 7.1949, 0.5345, 1.4604, 0.0046, 1.54575,
  0.1192, 1.01925, 1.9395, 0.11, 0.29605, 2.2698, 0.2315, 2.9898, 0.51655, 0.6621,
];
const grades = { incorrect: 1, partial: 2, correct: 3 } as const;
const initialDifficulty = (grade: number) => w[4] + 1 - Math.exp(w[5] * (grade - 1));

export interface Memory {
  stability: number;
  difficulty: number;
  last: number;
  due: number;
}

function transition(state: Memory, grade: number, at: number) {
  const { stability, difficulty, last } = state;
  const days = Math.max(0, Math.floor((at - last) / day));
  if (!days) return stability * Math.exp(w[17] * (grade - 3 + w[18]));
  const forgotten = 1 - (1 + factor * days / stability) ** -0.5;
  if (grade === 1) {
    return Math.min(
      stability * Math.exp(-w[17] * w[18]),
      w[11] * difficulty ** -w[12] * ((stability + 1) ** w[13] - 1) * Math.exp(w[14] * forgotten),
    );
  }
  const growth = Math.exp(w[8]) * (11 - difficulty) * stability ** -w[9]
    * Math.expm1(w[10] * forgotten) * (grade === 2 ? w[15] : 1);
  return stability * (1 + growth);
}

export function schedule(state: Memory | undefined, result: Attempt["result"], at: number): Memory {
  const grade = grades[result];
  let stability = w[grade - 1];
  let difficulty = initialDifficulty(grade);
  if (state) {
    stability = Math.max(0.001, transition(state, grade, at));
    const adjusted = state.difficulty - w[6] * (grade - 3) * (10 - state.difficulty) / 9;
    difficulty = Math.min(10, Math.max(1, adjusted + w[7] * (initialDifficulty(4) - adjusted)));
  }
  // Match round() in Python for halfway cases.
  const rawDays = stability * (retention ** -2 - 1) / factor;
  const floor = Math.floor(rawDays);
  const rounded = rawDays - floor === 0.5 && floor % 2 === 0 ? floor : Math.round(rawDays);
  const interval = grade === 1 ? 600_000 : Math.max(1, Math.min(365, rounded)) * day;
  return { stability, difficulty, last: at, due: at + interval };
}

export function reviewStates(attempts: Attempt[]) {
  const states = new Map<string, Memory>();
  for (const a of attempts) states.set(a.questionId, schedule(states.get(a.questionId), a.result, a.at));
  return states;
}

export function reviewQueue(visible: Question[], states: Map<string, Memory>) {
  const queue: { q: Question; due: number }[] = [];
  for (const q of visible) {
    const state = states.get(q.id);
    if (state) queue.push({ q, due: state.due });
  }
  return queue.sort((a, b) => a.due - b.due);
}

// Count local calendar dates independently of daylight saving transitions.
function localDay(date: Date) {
  return Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) / day;
}

export function dayOffset(at: number, from: Date) {
  return localDay(new Date(at)) - localDay(from);
}

export function dateAt(from: Date, offset: number) {
  return new Date(from.getFullYear(), from.getMonth(), from.getDate() + offset);
}

export function weeklyStats(attempts: Attempt[], today: Date) {
  const days = Array.from({ length: 7 }, (_, i) => ({ date: dateAt(today, i - 6), total: 0, right: 0 }));
  for (const attempt of attempts) {
    const index = dayOffset(attempt.at, today) + 6;
    if (days[index]) {
      days[index].total++;
      if (attempt.result === "correct") days[index].right++;
    }
  }
  return days;
}
