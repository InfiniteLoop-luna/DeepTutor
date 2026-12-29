import { localId, toggleChoice, type Question } from "./questions";
import type { Photo } from "./photos";
import type { BankData } from "./sync/protocol";

export interface Round {
  id: string;
  title: string;
  ids: string[];
  index: number;
  selected: string[];
  revealed?: boolean;
}

export interface Attempt {
  id: string;
  questionId: string;
  selected: string[];
  result: "correct" | "partial" | "incorrect";
  at: number;
}

// The AI never edits an answer key or a grade. Notes follow the local question ID.
export interface StudyNote {
  solution?: string;
  hint?: string;
  diagnosis?: string;
  method?: string;
}

export function noteText(value: unknown) {
  if (typeof value !== "string" || !value.trim() || value.length > 20_000) {
    throw new Error("解析内容为空或超过 20000 字");
  }
  return value.trim();
}

export type Learner = "admin" | "zmx";
export interface Selection {
  active: Learner;
  legacyOwner: Learner;
  version: number;
}

export interface Progress {
  notes?: Record<string, StudyNote>;
  attempts: Attempt[];
  round: Round | null;
}

export interface StudyData extends Progress {
  users?: Selection & { other: Progress };
  sync?: BankData;
  questions: Question[];
  showExamples: boolean;
  bankVersion?: string;
}

export interface Change {
  userVersion?: number;
  select?: Selection;
  sync?: BankData;
  questions?: Question[];
  updates?: Question[];
  notes?: Record<string, StudyNote>;
  attempt?: Attempt;
  history?: { added: Attempt[]; order: string[] };
  photos?: Photo[];
  round?: Round | null;
  showExamples?: boolean;
  bankVersion?: string;
}

// Computer notes may be withdrawn or replaced independently of the student's notes.
export function effectiveNotes(data: StudyData) {
  if (!data.sync) return data.notes;
  const notes = { ...data.sync.notes };
  for (const [id, local] of Object.entries(data.notes ?? {})) notes[id] = { ...notes[id], ...local };
  return Object.keys(notes).length ? notes : undefined;
}

export interface StudyStore {
  load(): Promise<StudyData>;
  readPhoto(hash: string): Promise<string>;
  commit(change: Change): Promise<void>;
}

export function currentUser(data: StudyData): Learner {
  return data.users?.active ?? "admin";
}

// Older installations keep their original rows. Assigning them to zmx
// changes only the owner and never copies or deletes answers or notes.
export function progressOf(data: StudyData, learner: Learner): Progress {
  if (learner !== currentUser(data)) return data.users?.other ?? { attempts: [], round: null };
  const { attempts, round, notes } = data;
  return { attempts, round, ...(notes && { notes }) };
}

function hasProgress(progress: Progress) {
  return !!(progress.round || progress.attempts.length || Object.keys(progress.notes ?? {}).length);
}

export function canAssignToZmx(data: StudyData) {
  return currentUser(data) === "admin" && data.users?.legacyOwner !== "zmx" &&
    hasProgress(data) && !hasProgress(progressOf(data, "zmx"));
}

export function selectUser(data: StudyData, active: Learner, transfer = false): Change {
  if (transfer && (active !== "zmx" || !canAssignToZmx(data))) throw new Error("无法转交学习记录");
  const userVersion = data.users?.version ?? 0;
  const legacyOwner = transfer ? "zmx" : data.users?.legacyOwner ?? "admin";
  return { userVersion, select: { active, legacyOwner, version: userVersion + 1 } };
}

export function withUsers(primary: StudyData, secondary: Progress, select?: Selection): StudyData {
  if (!select) return primary;
  const { attempts, round, notes, users: _users, ...shared } = primary;
  const original = { attempts, round, ...(notes && { notes }) };
  const first = select.active === select.legacyOwner;
  return { ...shared, ...(first ? original : secondary), users: { ...select, other: first ? secondary : original } };
}

export class UserChangedError extends Error {}

// An older tab may still show admin even after a transfer and switch back.
export function writesSecondary(selection: Selection | undefined, change: Change) {
  if (change.userVersion !== undefined && change.userVersion !== (selection?.version ?? 0)) {
    throw new UserChangedError("用户已切换，请重新打开应用后再试。");
  }
  return selection?.active !== selection?.legacyOwner;
}

// A restore may insert older answers. Only the imported prefix needs a saved
// order. New submissions continue to append, even after a clock adjustment.
export function orderHistory(attempts: Attempt[], order?: string[]) {
  if (!order) return attempts;
  const remaining = new Map(attempts.map(a => [a.id, a]));
  const sorted: Attempt[] = [];
  for (const id of order) {
    const a = remaining.get(id);
    if (a) sorted.push(a);
    remaining.delete(id);
  }
  return sorted.concat([...remaining.values()]);
}

export function applyChange(data: StudyData, patch: Change): StudyData {
  if (patch.select) {
    const other = data.users?.other ?? { attempts: [], round: null };
    return writesSecondary(data.users, patch)
      ? withUsers({ ...data, notes: undefined, ...other }, progressOf(data, currentUser(data)), patch.select)
      : withUsers(data, other, patch.select);
  }
  const attempts = patch.history ? orderHistory(data.attempts.concat(patch.history.added), patch.history.order) : data.attempts;
  const bankVersion = patch.bankVersion ?? data.bankVersion;
  const sync = patch.sync ?? data.sync;
  const updates = new Map(patch.updates?.map(q => [q.id, q]));
  const questions = updates.size ? data.questions.map(q => updates.get(q.id) ?? q) : data.questions;
  const notes = patch.notes ? { ...data.notes, ...patch.notes } : data.notes;
  return {
    ...(data.users && { users: data.users }),
    ...(bankVersion && { bankVersion }),
    ...(sync && { sync }),
    ...(notes && { notes }),
    questions: patch.questions ? [...questions, ...patch.questions] : questions,
    attempts: patch.attempt ? [...attempts, patch.attempt] : attempts,
    round: patch.round === undefined ? data.round : patch.round,
    showExamples: patch.showExamples ?? data.showExamples,
  };
}

export function start(title: string, questions: Question[]): Round {
  if (!questions.length) throw new Error("没有可练习的题目");
  return { id: localId(), title, ids: questions.map(q => q.id), index: 0, selected: [] };
}

// One logical submission per position. A reload after a successful transaction
// must render the existing feedback, even before the user taps “下一题”.
export function currentId(round: Round) {
  return round.id + "/" + round.index;
}

export function choose(round: Round, q: Question, key: string): Round {
  if (round.ids[round.index] !== q.id || !Object.keys(q.options).includes(key)) {
    throw new Error("该选项不属于当前题目");
  }
  return { ...round, selected: toggleChoice(q.question_type, round.selected, key) };
}

export function submit(round: Round, q: Question, at = Date.now()): Change {
  if (round.ids[round.index] !== q.id || q.question_type === "short_answer" || !round.selected.length) {
    throw new Error("请先作答");
  }
  const subset = round.selected.every(key => q.correct_answer.includes(key));
  return {
    round,
    attempt: {
      id: currentId(round),
      questionId: q.id,
      selected: round.selected,
      result: !subset ? "incorrect" : round.selected.length === q.correct_answer.length ? "correct" : "partial",
      at,
    },
  };
}

export function selfAssess(round: Round, q: Question, correct: boolean, at = Date.now()): Change {
  if (round.ids[round.index] !== q.id || q.question_type !== "short_answer" || !round.revealed) {
    throw new Error("请先查看本题的参考答案");
  }
  return {
    round,
    attempt: { id: currentId(round), questionId: q.id, selected: [], result: correct ? "correct" : "incorrect", at },
  };
}

export function next(round: Round): Round | null {
  const { id, title, ids, index } = round;
  return index + 1 < ids.length ? { id, title, ids, index: index + 1, selected: [] } : null;
}

// Insertion order is authoritative even when the user changes the device clock.
export function latestAnswers(attempts: Attempt[]) {
  return new Map(attempts.map(a => [a.questionId, a]));
}

export function dailySet(questions: Question[], attempts: Attempt[], count = 5) {
  const recent = latestAnswers(attempts);
  const priority = (q: Question) => {
    const last = recent.get(q.id);
    return !last ? 1 : last.result === "correct" ? 2 : 0;
  };
  return [...questions].sort((a, b) =>
    priority(a) - priority(b) || (recent.get(a.id)?.at ?? 0) - (recent.get(b.id)?.at ?? 0)
  ).slice(0, count);
}
