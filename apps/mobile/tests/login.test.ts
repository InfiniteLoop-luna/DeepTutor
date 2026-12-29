import assert from "node:assert/strict";
import { test } from "node:test";
import "fake-indexeddb/auto";
import { signIn } from "../src/login";
import { localId } from "../src/questions";
import { browserStore } from "../src/storage/browser";
import { currentUser, selectUser, type Change } from "../src/study";

test("legacy admin progress requires the exact password even before the first user switch", async () => {
  const store = await browserStore(localId());
  await store.commit({ notes: { q1: { hint: "original" } } });
  const before = await store.load();
  assert.equal(currentUser(before), "admin");
  assert.equal(await signIn(store, before, "admin"), null);
  assert.equal(await signIn(store, before, "admin", "Admin"), null);
  assert.equal(await signIn(store, before, "admin", "admin "), null);
  assert.deepEqual(await store.load(), before);
  assert.deepEqual(await signIn(store, before, "admin", "admin"), before);
});

test("zmx logs in without a password and failed admin logins never switch or modify progress", async () => {
  const name = localId();
  const store = await browserStore(name);
  await store.commit({ notes: { q1: { hint: "original" } } });
  const student = await signIn(store, await store.load(), "zmx");
  assert.ok(student);
  assert.equal(currentUser(student), "zmx");
  assert.equal(student.notes, undefined);
  await store.commit({ notes: { q1: { hint: "student" } } });
  const before = await store.load();
  assert.equal(await signIn(store, before, "admin", "wrong"), null);
  assert.deepEqual(await store.load(), before);

  const changes: Change[] = [];
  const admin = await signIn({ ...store, commit(change) {
    changes.push(change);
    return store.commit(change);
  } }, before, "admin", "admin");
  assert.ok(admin);
  assert.equal(currentUser(admin), "admin");
  assert.equal(admin.notes?.q1.hint, "original");
  assert.deepEqual(changes, [selectUser(before, "admin")]);

  const reopened = await browserStore(name);
  const saved = await reopened.load();
  assert.equal(currentUser(saved), "admin");
  assert.equal(await signIn(reopened, saved, "admin"), null);
  assert.equal((await signIn(reopened, saved, "zmx"))?.notes?.q1.hint, "student");
});

test("password verification works offline without Web Crypto", async t => {
  const store = await browserStore(localId());
  const before = await store.load();
  t.mock.getter(globalThis, "crypto", () => undefined);
  assert.equal(await signIn(store, before, "admin", "wrong"), null);
  assert.ok(await signIn(store, before, "admin", "admin"));
});
