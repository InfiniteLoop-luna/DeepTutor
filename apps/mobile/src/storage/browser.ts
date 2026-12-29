import { openDB, type DBSchema } from "idb";
import type { Question } from "../questions";
import { orderHistory, writesSecondary, withUsers, type Attempt, type Round, type Selection, type StudyNote, type StudyStore } from "../study";
import { parsePhoto } from "../photos";
import type { BankData } from "../sync/protocol";

interface PreviewDB extends DBSchema {
  questions: { key: number; value: Question; indexes: { id: string } };
  attempts: { key: number; value: Attempt; indexes: { id: string } };
  otherAttempts: PreviewDB["attempts"];
  round: { key: string; value: Round | null };
  preferences: { key: string; value: boolean | string[] | string | BankData | Selection };
  images: { key: string; value: string };
  notes: { key: string; value: { id: string; note: StudyNote } };
  otherNotes: PreviewDB["notes"];
}

function selection(value: PreviewDB["preferences"]["value"] | undefined) {
  return value && typeof value === "object" && "legacyOwner" in value ? value : undefined;
}

export async function browserStore(name = "deeptutor-study"): Promise<StudyStore> {
  const db = await openDB<PreviewDB>(name, 4, {
    upgrade(database, oldVersion) {
      database.createObjectStore("otherAttempts", { autoIncrement: true }).createIndex("id", "id", { unique: true });
      database.createObjectStore("otherNotes");
      if (oldVersion < 3) database.createObjectStore("notes");
      if (oldVersion < 2) database.createObjectStore("images");
      if (oldVersion >= 1) return;
      for (const table of ["questions", "attempts"] as const) {
        const store = database.createObjectStore(table, { autoIncrement: true });
        store.createIndex("id", "id", { unique: true });
      }
      database.createObjectStore("round");
      database.createObjectStore("preferences");
    },
    blocking() { db.close(); },
  });

  const tables = ["questions", "attempts", "round", "preferences", "images", "notes", "otherAttempts", "otherNotes"] as const;
  return {
    async readPhoto(hash) {
      const data = await db.get("images", hash);
      if (!data) throw new Error("找不到本机图片");
      return data;
    },
    async load() {
      const tx = db.transaction(tables);
      async function progress(other: boolean) {
        const [attempts, round, order, notes] = await Promise.all([
          tx.objectStore(other ? "otherAttempts" : "attempts").getAll(),
          tx.objectStore("round").get(other ? "other" : "active"),
          tx.objectStore("preferences").get(other ? "otherOrder" : "historyOrder"),
          tx.objectStore(other ? "otherNotes" : "notes").getAll(),
        ]);
        return {
          round: round ?? null, attempts: orderHistory(attempts, Array.isArray(order) ? order : undefined),
          ...(notes.length > 0 && { notes: Object.fromEntries(notes.map(({ id, note }) => [id, note])) }),
        };
      }
      const [questions, showExamples, bankVersion, sync, users, first, second] = await Promise.all([
        tx.objectStore("questions").getAll(),
        tx.objectStore("preferences").get("showExamples"),
        tx.objectStore("preferences").get("bankVersion"),
        tx.objectStore("preferences").get("sync"),
        tx.objectStore("preferences").get("users"),
        progress(false), progress(true),
      ]);
      return withUsers({
        questions, ...first, showExamples: showExamples !== false,
        ...(typeof bankVersion === "string" && { bankVersion }),
        ...(sync && typeof sync === "object" && "bank" in sync && { sync }),
      }, second, selection(users));
    },
    async commit(change) {
      for (const photo of change.photos ?? []) parsePhoto(photo.data, photo.hash);
      const tx = db.transaction(tables, "readwrite");
      const other = writesSecondary(selection(await tx.objectStore("preferences").get("users")), change);
      const writes: Promise<unknown>[] = [tx.done];
      if (change.select) writes.push(tx.objectStore("preferences").put(change.select, "users"));
      for (const [id, note] of Object.entries(change.notes ?? {})) {
        writes.push(tx.objectStore(other ? "otherNotes" : "notes").put({ id, note }, id));
      }
      const questions = tx.objectStore("questions");
      for (const q of change.updates ?? []) {
        writes.push(questions.index("id").getKey(q.id).then(async key => {
          if (key === undefined) return tx.abort();
          await questions.put(q, key);
        }));
      }
      for (const photo of change.photos ?? []) writes.push(tx.objectStore("images").put(photo.data, photo.hash));
      for (const q of change.questions ?? []) writes.push(tx.objectStore("questions").add(q));
      if (change.round !== undefined) writes.push(tx.objectStore("round").put(change.round, other ? "other" : "active"));
      if (change.showExamples !== undefined) {
        writes.push(tx.objectStore("preferences").put(change.showExamples, "showExamples"));
      }
      if (change.bankVersion) writes.push(tx.objectStore("preferences").put(change.bankVersion, "bankVersion"));
      if (change.sync) writes.push(tx.objectStore("preferences").put(change.sync, "sync"));
      if (change.history) {
        writes.push(tx.objectStore("preferences").put(change.history.order, other ? "otherOrder" : "historyOrder"));
      }
      for (const attempt of [...(change.history?.added ?? []), ...(change.attempt ? [change.attempt] : [])]) {
        writes.push(tx.objectStore(other ? "otherAttempts" : "attempts").add(attempt));
      }
      await Promise.all(writes);
    },
  };
}
