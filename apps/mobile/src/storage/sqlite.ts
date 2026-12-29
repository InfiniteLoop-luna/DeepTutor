import { orderHistory, writesSecondary, withUsers, type StudyStore } from "../study";
import { parsePhoto, type Photo } from "../photos";

interface Statement {
  statement: string;
  values: string[];
}

// Keep the small driver boundary testable with an on-disk SQLite database.
export interface Connection {
  execute(sql: string): Promise<unknown>;
  executeSet(statements: Statement[], transaction: boolean): Promise<unknown>;
  query(sql: string): Promise<{ values?: { payload: string }[] }>;
}

export interface PhotoFiles {
  read(hash: string): Promise<string>;
  write(file: Photo): Promise<void>;
}

export async function sqliteStore(db: Connection, files: PhotoFiles): Promise<StudyStore> {
  await db.execute(`
    CREATE TABLE IF NOT EXISTS questions (
      seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, payload TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS attempts (
      seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, payload TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS settings (
      name TEXT PRIMARY KEY NOT NULL, payload TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS study_notes (
      id TEXT PRIMARY KEY NOT NULL, payload TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS other_attempts (
      seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, payload TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS other_notes (
      id TEXT PRIMARY KEY NOT NULL, payload TEXT NOT NULL
    );
  `);

  async function read(sql: string) {
    const result = await db.query(sql);
    return (result.values ?? []).map(row => JSON.parse(row.payload));
  }

  async function setting(name: string) {
    const [value] = await read("SELECT payload FROM settings WHERE name = '" + name + "'");
    return value;
  }

  async function progress(other: boolean) {
    const attempts = await read(other ? "SELECT payload FROM other_attempts ORDER BY seq" : "SELECT payload FROM attempts ORDER BY seq");
    const notes = await read(other ? "SELECT payload FROM other_notes" : "SELECT payload FROM study_notes");
    const round = await setting(other ? "otherRound" : "round");
    const order = await setting(other ? "otherOrder" : "historyOrder");
    return {
      ...(notes.length > 0 && { notes: Object.fromEntries(notes.map(({ id, note }) => [id, note])) }),
      attempts: orderHistory(attempts, order), round: round ?? null,
    };
  }

  return {
    readPhoto: files.read,
    async load() {
      const questions = await read("SELECT payload FROM questions ORDER BY seq");
      const showExamples = await setting("showExamples");
      const bankVersion = await setting("bankVersion");
      const sync = await setting("sync");
      const users = await setting("users");
      return withUsers({
        questions, ...await progress(false), showExamples: showExamples ?? true,
        ...(bankVersion && { bankVersion }),
        ...(sync && { sync }),
      }, await progress(true), users);
    },
    async commit(change) {
      // Write immutable files first. A failed DB transaction can leave a
      // reusable file, never a new question referencing a failed write.
      for (const photo of change.photos ?? []) {
        parsePhoto(photo.data, photo.hash);
        const existing = await files.read(photo.hash).catch(() => null);
        if (existing !== photo.data) await files.write(photo);
      }
      const batch: Statement[] = [];
      const other = writesSecondary(await setting("users"), change);
      for (const [id, note] of Object.entries(change.notes ?? {})) {
        batch.push({
          statement: "INSERT OR REPLACE INTO " + (other ? "other_notes" : "study_notes") + " (id, payload) VALUES (?, ?)",
          values: [id, JSON.stringify({ id, note })],
        });
      }
      for (const q of change.updates ?? []) {
        batch.push({
          statement: "UPDATE questions SET payload = ? WHERE id = ?",
          values: [JSON.stringify(q), q.id],
        });
      }
      for (const q of change.questions ?? []) {
        batch.push({
          statement: "INSERT INTO questions (id, payload) VALUES (?, ?)",
          values: [q.id, JSON.stringify(q)],
        });
      }
      const settings = {
        users: change.select, showExamples: change.showExamples,
        [other ? "otherRound" : "round"]: change.round, [other ? "otherOrder" : "historyOrder"]: change.history?.order,
        bankVersion: change.bankVersion, sync: change.sync,
      };
      for (const [name, value] of Object.entries(settings)) {
        if (value !== undefined) {
          batch.push({
            statement: "INSERT OR REPLACE INTO settings (name, payload) VALUES (?, ?)",
            values: [name, JSON.stringify(value)],
          });
        }
      }
      for (const attempt of [...(change.history?.added ?? []), ...(change.attempt ? [change.attempt] : [])]) {
        batch.push({
          statement: "INSERT INTO " + (other ? "other_attempts" : "attempts") + " (id, payload) VALUES (?, ?)",
          values: [attempt.id, JSON.stringify(attempt)],
        });
      }
      if (batch.length) await db.executeSet(batch, true);
    },
  };
}
