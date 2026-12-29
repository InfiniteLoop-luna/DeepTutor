import assert from "node:assert/strict";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";
import "fake-indexeddb/auto";
import { browserStore } from "../src/storage/browser";
import { sqliteStore } from "../src/storage/sqlite";
import { localId, readQuestion } from "../src/questions";
import { applyChange, canAssignToZmx, choose, currentId, currentUser, latestAnswers, next, progressOf,
  selectUser, start, submit, type Change } from "../src/study";
import { createBackup, previewRestore } from "../src/backup";
import { installBundledBank } from "../src/bundledBank";
import { parsePhoto } from "../src/photos";
import { openDB } from "idb";
import samples from "../src/examples.json";

async function onDisk(db: DatabaseSync, directory: string) {
  return sqliteStore({
    async execute(sql) { db.exec(sql); },
    async query(sql) {
      return { values: db.prepare(sql).all() as { payload: string }[] };
    },
    async executeSet(batch, transaction) {
      assert.equal(transaction, true);
      db.exec("BEGIN");
      try {
        for (const { statement, values } of batch) db.prepare(statement).run(...values);
        db.exec("COMMIT");
      } catch (error) {
        db.exec("ROLLBACK");
        throw error;
      }
    },
  }, {
    async read(hash) { return readFile(join(directory, hash), "utf8"); },
    async write(photo) { await writeFile(join(directory, photo.hash), photo.data, { flag: "wx" }); },
  });
}

for (const backend of ["SQLite", "IndexedDB"]) {
  test(backend + " shares a bank but isolates attempts, notes, open rounds and backup histories", async t => {
    const db = new DatabaseSync(":memory:");
    t.after(() => db.close());
    const name = localId();
    const open = () => backend === "SQLite" ? onDisk(db, tmpdir()) : browserStore(name);
    const store = await open();
    let data = await store.load();
    async function commit(change: Change) {
      await store.commit({ userVersion: data.users?.version ?? 0, ...change });
      const reopened = await (await open()).load();
      assert.deepEqual(reopened, applyChange(data, change));
      data = reopened;
    }
    const q = readQuestion(samples[0]);
    const other = readQuestion(samples[1]);
    const round = start("独立练习", [q]);
    const old = submit(choose(round, q, "B"), q, 20);
    await commit({ questions: [q], ...old, notes: { [q.id]: { hint: "admin 专属" } } });
    const previous = progressOf(data, "admin");
    assert.equal(currentUser(data), "admin");
    const backup = await createBackup(data, store.readPhoto);
    await commit(selectUser(data, "zmx"));
    assert.deepEqual(progressOf(data, "zmx"), { attempts: [], round: null });
    assert.deepEqual(progressOf(data, "admin"), previous);
    await assert.rejects(store.commit({ userVersion: 0, ...old }), /用户已切换/);
    assert.throws(() => previewRestore(backup, data), /admin/);
    // The two users may even have matching event IDs in independent backups.
    const newer = submit(choose(round, q, "C"), q, 30);
    await commit({ ...newer, questions: [other], notes: { [q.id]: { hint: "zmx 专属" } } });
    const first = submit(choose(start("更早", [q]), q, "A"), q, 1).attempt!;
    await commit({ history: { added: [first], order: [first.id, newer.attempt!.id] } });
    const personal = await createBackup(data, store.readPhoto);
    assert.ok(personal.includes("zmx 专属") && !personal.includes("admin 专属"));
    assert.equal(data.attempts.at(-1)?.result, "correct");
    const student = progressOf(data, "zmx");
    await commit(selectUser(data, "admin"));
    assert.equal(data.questions.length, 2);
    assert.deepEqual(progressOf(data, "admin"), previous);
    assert.deepEqual(progressOf(data, "zmx"), student);
    assert.throws(() => previewRestore(personal, data), /zmx/);
    assert.throws(() => selectUser(data, "zmx", true), /转交/);
    await commit({ round: null });
    await commit(selectUser(data, "zmx"));
    assert.deepEqual(progressOf(data, "zmx"), student);
    assert.equal(progressOf(data, "admin").round, null);
  });

  test(backend + " reassigns old records once without copying or deleting them", async t => {
    const db = new DatabaseSync(":memory:");
    t.after(() => db.close());
    const name = localId();
    const open = () => backend === "SQLite" ? onDisk(db, tmpdir()) : browserStore(name);
    const store = await open();
    const q = readQuestion(samples[0]);
    const old = submit(choose(start("旧练习", [q]), q, "B"), q, 42);
    await store.commit({ ...old, questions: [q], notes: { [q.id]: { solution: "旧笔记" } } });
    const legacy = await store.load();
    assert.equal(canAssignToZmx(legacy), true);
    const transfer = selectUser(legacy, "zmx", true);
    await store.commit(transfer);
    const student = await (await open()).load();
    assert.deepEqual(student, applyChange(legacy, transfer));
    assert.deepEqual(progressOf(student, "zmx"), progressOf(legacy, "admin"));
    assert.deepEqual(progressOf(student, "admin"), { attempts: [], round: null });
    await store.commit(selectUser(student, "admin"));
    await assert.rejects(store.commit(transfer), /用户已切换/);
    await assert.rejects(store.commit({ userVersion: 0, ...old }), /用户已切换/);
    await store.commit(submit(choose(start("新练习", [q]), q, "C"), q, 43));
    const admin = await (await open()).load();
    assert.equal(canAssignToZmx(admin), false);
    assert.equal(admin.attempts[0].result, "correct");
    assert.deepEqual(progressOf(admin, "zmx"), progressOf(legacy, "admin"));
    await store.commit(selectUser(admin, "zmx"));
    assert.deepEqual(progressOf(await store.load(), "zmx"), progressOf(legacy, "admin"));
  });

  test(backend + " restores the last choice, submission and next question on reopen", async t => {
    const directory = await mkdtemp(join(tmpdir(), "deeptutor-study-"));
    let db: DatabaseSync | undefined;
    t.after(async () => {
      db?.close();
      await rm(directory, { recursive: true });
    });

    const name = localId();
    async function reopen() {
      if (backend === "IndexedDB") return browserStore(name);
      db?.close();
      db = new DatabaseSync(join(directory, name));
      return onDisk(db, directory);
    }

    let store = await reopen();
    assert.deepEqual(await store.load(), { questions: [], attempts: [], round: null, showExamples: true });
    const questions = samples.map(row => readQuestion(row));
    const [first, second] = questions;
    const round = start("重启测试", questions);
    const chosen = choose(round, first, "B");
    await store.commit({ questions, round: chosen, showExamples: false });
    store = await reopen();
    const initial = await store.load();
    assert.deepEqual(initial, { questions, attempts: [], round: chosen, showExamples: false });

    const change = submit(chosen, first, 123);
    await store.commit(change);
    store = await reopen();
    const after = await store.load();
    assert.deepEqual(after, applyChange(initial, change));
    assert.equal(after.attempts[0].id, currentId(chosen));
    assert.equal(after.attempts[0].result, "incorrect");

    // The duplicate attempt fails after a settings change in the same
    // transaction. None of the other writes should leak through.
    await assert.rejects(store.commit({ ...change, round: null, showExamples: true, bankVersion: "a".repeat(64) }));
    await assert.rejects(store.commit({ questions: [readQuestion(samples[0]), second] }));
    assert.deepEqual(await (await reopen()).load(), after);

    store = await reopen();
    const advanced = next(chosen)!;
    await store.commit({ round: advanced });
    assert.equal(advanced.index, 1);
    assert.deepEqual(advanced.selected, []);
    const retry = choose(start("错题", [first]), first, "C");
    await store.commit(submit(retry, first, 100));
    await store.commit({ round: next(retry) });
    const finished = await (await reopen()).load();
    assert.equal(finished.round, null);
    assert.equal(finished.attempts.length, 2);
    assert.equal(latestAnswers(finished.attempts).get(first.id)?.result, "correct");

    const photo = parsePhoto(btoa("\xff\xd8\xfftest-image\xff\xd9"));
    const item = readQuestion(samples[0], localId(), { photo: photo.hash });
    const old = submit(choose(start("旧练习", [first]), first, "B"), first, 10).attempt!;
    const saved = { questions: [first, item], attempts: [old], round: null, showExamples: true };
    const json = await createBackup(saved, async () => photo.data);
    const plan = previewRestore(json, finished);
    store = await reopen();
    await assert.rejects(store.commit({ ...plan.change, attempt: finished.attempts[0] }));
    assert.deepEqual(await store.load(), finished);
    if (backend === "IndexedDB") await assert.rejects(store.readPhoto(photo.hash));
    await store.commit(plan.change);
    const merged = applyChange(finished, plan.change);
    store = await reopen();
    assert.deepEqual(await store.load(), merged);
    assert.equal(await store.readPhoto(photo.hash), photo.data);
    assert.deepEqual(merged.attempts.map(a => a.at), [10, 123, 100]);
    assert.equal(merged.showExamples, false);
    assert.equal(latestAnswers(merged.attempts).get(first.id)?.result, "correct");
    await store.commit(previewRestore(json, merged).change);
    const another = submit(choose(start("继续", [first]), first, "A"), first, 1);
    await store.commit(another);
    const continued = applyChange(merged, another);
    store = await reopen();
    assert.deepEqual(await store.load(), continued);
    const additions = {
      notes: { [first.id]: { hint: "先看单位", solution: "分步计算" } },
      updates: [{ ...second, explanation: "补全原题解析" }],
    };
    await assert.rejects(store.commit({ ...additions, attempt: another.attempt }));
    assert.deepEqual(await store.load(), continued);
    await store.commit(additions);
    const savedNotes = applyChange(continued, additions);
    store = await reopen();
    assert.deepEqual(await store.load(), savedNotes);
    const replacement = { notes: { [first.id]: { ...additions.notes[first.id], solution: "新解法" } } };
    await store.commit(replacement);
    assert.deepEqual(await (await reopen()).load(), applyChange(savedNotes, replacement));
  });

  test(backend + " seeds once, then merges added questions while keeping the active round and history", async t => {
    const dir = await mkdtemp(join(tmpdir(), "deeptutor-seed-"));
    const name = localId();
    const db = new DatabaseSync(join(dir, name));
    t.after(async () => {
      db.close();
      await rm(dir, { recursive: true });
    });
    const open = () => backend === "SQLite" ? onDisk(db, dir) : browserStore(name);
    const store = await open();
    const empty = await store.load();
    const [q1, q2] = samples.map(row => readQuestion(row));
    const data = { ...empty, questions: [q1], showExamples: false };
    const first = await createBackup(data, store.readPhoto);
    const version = JSON.parse(first).checksum;
    await assert.rejects(installBundledBank(store, empty, "b".repeat(64), async () => first), /安装包/);
    await assert.rejects(installBundledBank(store, empty, version, async () => "invalid"));
    assert.deepEqual(await store.load(), empty);
    const seeded = await installBundledBank(store, empty, version, async () => first);
    assert.deepEqual(seeded, { ...data, bankVersion: version });
    assert.deepEqual(await (await open()).load(), seeded);
    const progress = submit(choose(start("当前练习", [q1]), q1, "B"), q1, 100);
    await store.commit({ ...progress, showExamples: true });
    const active = await store.load();
    assert.equal(await installBundledBank(store, active, version, async () => assert.fail()), active);
    const personal = await createBackup(active, store.readPhoto);
    await assert.rejects(installBundledBank(store, active, JSON.parse(personal).checksum, async () => personal), /安装包/);
    const second = await createBackup({ ...data, questions: [{ ...q1, id: localId() }, q2] }, store.readPhoto);
    const nextVersion = JSON.parse(second).checksum;
    const upgraded = await installBundledBank(store, active, nextVersion, async () => second);
    assert.deepEqual(upgraded, { ...active, questions: [q1, q2], bankVersion: nextVersion });
    assert.deepEqual(await (await open()).load(), upgraded);
    assert.equal(applyChange(upgraded, { round: null }).bankVersion, nextVersion);
  });
}

test("a failed photo write leaves the SQLite question and progress untouched", async () => {
  let transactions = 0;
  const store = await sqliteStore({
    async execute() {},
    async query() { return {}; },
    async executeSet() { transactions++; },
  }, {
    async read() { throw new Error("missing"); },
    async write() { throw new Error("disk full"); },
  });
  const photo = parsePhoto(btoa("\xff\xd8\xfftest-image\xff\xd9"));
  const item = readQuestion(samples[0], undefined, { photo: photo.hash });
  await assert.rejects(store.commit({ photos: [photo], questions: [item], round: start("练习", [item]) }), /disk full/);
  assert.equal(transactions, 0);
});

for (const version of [1, 2, 3]) test("upgrading preview v" + version + " keeps attempts, images and AI notes", async () => {
  const name = localId();
  const old = await openDB(name, version, { upgrade(db) {
    if (version >= 2) db.createObjectStore("images");
    if (version >= 3) db.createObjectStore("notes");
    for (const table of ["questions", "attempts"]) {
      db.createObjectStore(table, { autoIncrement: true }).createIndex("id", "id", { unique: true });
    }
    db.createObjectStore("preferences");
    db.createObjectStore("round");
  } });
  const q = readQuestion(samples[0]);
  await old.add("questions", q);
  await old.put("preferences", false, "showExamples");
  const photo = parsePhoto(btoa("\xff\xd8\xfflegacy\xff\xd9"));
  if (version >= 2) await old.put("images", photo.data, photo.hash);
  const attempt = submit(choose(start("旧练习", [q]), q, "B"), q, 1).attempt!;
  await old.add("attempts", attempt);
  if (version >= 3) await old.put("notes", { id: q.id, note: { hint: "旧提示" } }, q.id);
  old.close();
  const upgraded = await browserStore(name);
  assert.deepEqual(await upgraded.load(), { questions: [q], attempts: [attempt], round: null, showExamples: false,
    ...(version >= 3 && { notes: { [q.id]: { hint: "旧提示" } } }) });
  if (version === 1) await upgraded.commit({ photos: [photo] });
  const notes = { [q.id]: { solution: "解析" } };
  await upgraded.commit({ notes });
  assert.deepEqual((await upgraded.load()).notes, notes);
  assert.equal(await upgraded.readPhoto(photo.hash), photo.data);
});
