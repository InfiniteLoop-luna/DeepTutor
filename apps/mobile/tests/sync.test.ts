import assert from "node:assert/strict";
import { createServer } from "node:http";
import { once } from "node:events";
import { test, type TestContext } from "node:test";
import "fake-indexeddb/auto";
import { openDB } from "idb";
import { project, secret } from "../scripts/sync-source";
import { SyncService, type Identity } from "../scripts/sync-service";
import { browserStore } from "../src/storage/browser";
import { localId, readQuestion } from "../src/questions";
import { parsePhoto } from "../src/photos";
import { choose, effectiveNotes, progressOf, selectUser, start, submit, type Change, type StudyNote } from "../src/study";
import { createBackup, previewRestore } from "../src/backup";
import { applySync, hasChanges, previewSync, type Remote } from "../src/sync/client";
import { apiRoot, matchFor, type Scope } from "../src/sync/protocol";
import { readInvitation } from "../src/sync/device";
import { learnerReport, sendReport } from "../src/learnerReport";
import rows from "../src/textbooks.json";

const all = { subject: "", personal: false };
const pictures = ["A", "B"].map(c => parsePhoto(btoa("\xff\xd8\xff" + c + "\xff\xd9")));

function question(text: string, answer = true, picture?: number) {
  const q = readQuestion({ question: text, question_type: "true_false", correct_answer: answer,
    textbook_section_id: "b1-1.1" }, "", { photo: picture === undefined ? undefined : pictures[picture].hash });
  q.id = matchFor(q).slice(0, 32);
  return q;
}

async function setup(t: TestContext) {
  const name = localId();
  const store = await browserStore(name);
  const catalog = structuredClone(rows.slice(0, 4));
  const bank = secret();
  const source = {
    questions: [question("判断一"), question("判断二")],
    items: [{ id: 1 }, { id: 2 }],
    images: new Map(pictures.map(p => [p.hash, p.data])),
    personalData: { notes: new Map<number, StudyNote>() },
  };
  let saved: Identity = { bank, devices: [] };
  const service = new SyncService(saved, next => { saved = next; }, scope => project(source, catalog, bank, scope));
  const server = createServer((req, res) => void service.handle(req, res));
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  t.after(() => { server.close(); server.closeAllConnections(); });
  const address = server.address();
  assert.ok(address && typeof address === "object");
  const url = "http://127.0.0.1:" + address.port + apiRoot;
  function post(path: string, data: object) {
    return fetch(url + path, { method: "POST", body: JSON.stringify(data), headers: { "Content-Type": "application/json" } });
  }
  const batches: string[][] = [];
  const requests: string[] = [];
  const remote: Remote = { bank, scope: all, async request() { throw Error(); } };
  async function pair(scope: Scope = all) {
    const { ticket } = service.createInvite(scope);
    const res = await post("/pair", { ticket });
    assert.equal(res.status, 202);
    const { proof, code } = await res.json();
    assert.equal((await post("/pair", { ticket })).status, 403);
    assert.equal((await post("/pair/confirm", { proof })).status, 202);
    assert.throws(() => service.approve("000000"));
    assert.equal(service.status().pending?.code, code);
    service.approve(code);
    const { id, token } = await (await post("/pair/confirm", { proof })).json();
    assert.equal((await post("/pair/confirm", { proof })).status, 410);
    assert.equal(JSON.stringify(saved).includes(token), false);
    assert.equal(JSON.stringify(service.status()).includes(saved.devices.at(-1)!.proof), false);
    remote.scope = scope;
    remote.request = async (path, body, etag) => {
      requests.push(path);
      if (path.endsWith("/entries")) batches.push((body as { ids: string[] }).ids);
      const r = await fetch(url + path, { method: body ? "POST" : "GET", body: JSON.stringify(body), headers: {
        Authorization: "Bearer " + token, "Content-Type": "application/json", ...(etag && { "If-None-Match": '"' + etag + '"' }),
      } });
      if (r.status === 304) return null;
      if (!r.ok) throw Error("HTTP " + r.status);
      return path.includes("/images/") ? Buffer.from(await r.arrayBuffer()).toString("base64") : r.json();
    };
    return id;
  }
  assert.equal((await fetch(url + "/manifest")).status, 401);
  const id = await pair();
  const preview = async () => {
    const plan = await previewSync(await store.load(), store, remote);
    assert.ok(plan);
    return plan;
  };
  const save = async (change: Change) => { await store.commit(change); return true; };
  const apply = (plan: Awaited<ReturnType<typeof preview>>, choices = {}) => applySync(plan, choices, store, remote, save);
  return { id, name, store, source, service, remote, catalog, batches, requests, apply, preview, pair,
    post, saved: () => saved };
}

test("only manual reports reach the paired PC, scoped by device and learner, until revoked", async t => {
  const { service, source, remote, id, post, pair, preview, apply, saved, requests } = await setup(t);
  await apply(await preview());
  assert.ok(!requests.includes("/progress"));
  assert.equal(service.status().devices[0].reports, undefined);
  const q = source.questions[0];
  const attempt = submit(choose(start("练习", [q]), q, Object.keys(q.options)[0]), q).attempt!;
  const student = learnerReport("zmx", [attempt], [q], new Date()).report;
  const empty = learnerReport("admin", [], [q], new Date()).report;
  assert.equal((await post("/progress", student)).status, 401);
  await assert.rejects(remote.request("/progress"), /404/);
  for (const invalid of [
    { ...student, learner: "third" }, { ...student, selected: ["A"] }, { ...student, overdue: 9 },
    { ...student, week: [] }, { ...student, pending: -1 },
    { ...student, week: [...student.week.slice(1), { answers: 1, reviews: 0, correct: 1 }] },
  ]) await assert.rejects(remote.request("/progress", invalid), /400/);
  assert.equal(service.status().devices[0].reports, undefined);
  await sendReport(remote, empty);
  await sendReport(remote, { ...empty, learner: "zmx" });
  await sendReport(remote, student);
  const reports = service.status().devices[0].reports!;
  assert.deepEqual(reports.zmx, { ...student, receivedAt: reports.zmx!.receivedAt });
  assert.ok(reports.zmx!.receivedAt > 0);
  assert.equal(reports.admin?.total, 0);
  const restarted = new SyncService(saved(), () => assert.fail(), () => assert.fail());
  assert.deepEqual(restarted.status().devices[0].reports, reports);
  const first = { ...remote };
  const second = await pair();
  await sendReport(remote, { ...empty, learner: "zmx" });
  assert.equal(service.status().devices.find(d => d.id === second)?.reports?.zmx?.total, 0);
  assert.deepEqual(service.status().devices.find(d => d.id === id)?.reports, reports);
  service.revoke(id);
  await assert.rejects(sendReport(first, student), /401/);
  assert.deepEqual(saved().devices.map(d => d.id), [second]);
});

test("a phone does not claim success without a receipt", async () => {
  const report = learnerReport("admin", [], [], new Date()).report;
  await assert.rejects(sendReport({ bank: secret(), scope: all, request: async () => ({}) }, report), /未确认/);
});

test("entry batches are bounded, cancellation publishes nothing, and a single edit transfers only one entry", async t => {
  const { store, source, remote, batches, preview, apply } = await setup(t);
  for (let id = 3; id <= 101; id++) {
    source.items.push({ id });
    source.questions.push(question("判断题 " + id));
  }
  const plan = await preview();
  assert.deepEqual(batches.map(batch => batch.length), [50, 50, 1]);
  const stop = new AbortController();
  stop.abort();
  await assert.rejects(applySync(plan, {}, store, remote, async () => {
    throw new Error("should never commit");
  }, { signal: stop.signal }), /已取消/);
  const empty = await store.load();
  assert.equal(empty.questions.length, 0);
  assert.equal(empty.sync, undefined);
  assert.equal((await apply(plan)).added, 101);
  source.questions[1] = { ...source.questions[1], explanation: "补充解析" };
  const result = await apply(await preview());
  assert.deepEqual(batches.slice(3), [["2"]]);
  assert.equal(result.updated, 1);
  assert.equal((await store.load()).questions.length, 101);
});

test("first sync refreshes legacy textbook metadata and respects manually linked local edits", async t => {
  const { store, source, preview, apply } = await setup(t);
  const oldFields = { textbook_section_id: "b1-1.2", tags: ["数学", "数学必修一 1.2"], explanation: "原解析" };
  const legacy = { ...source.questions[0], ...oldFields };
  const local = { ...source.questions[1], ...oldFields, id: localId() };
  await store.commit({ questions: [legacy, local] });
  for (const q of source.questions) q.explanation = "新解析";
  const plan = await preview();
  assert.deepEqual(plan.choices.map(c => c.id), ["2"]);
  const result = await apply(plan, { "2": local.id });
  assert.equal(result.reused, 2);
  const [a, b] = (await store.load()).questions;
  assert.equal(a.id, legacy.id);
  assert.equal(a.textbook_section_id, "b1-1.1");
  assert.deepEqual(a.tags, source.questions[0].tags);
  assert.equal(a.explanation, "新解析");
  assert.equal(b.id, local.id);
  assert.equal(b.textbook_section_id, "b1-1.2");
  assert.equal(b.explanation, "原解析");
});

test("switching learners invalidates a preview and revisions keep the other learner's unfinished round", async t => {
  const { store, preview, apply, source } = await setup(t);
  await apply(await preview());
  const data = await store.load();
  const q = data.questions.find(item => item.id === data.sync!.links["1"].local)!;
  await store.commit(submit(choose(start("练习", [q]), q, "true"), q, 123));
  source.questions[0] = question(q.question, false);
  const stale = await preview();
  await store.commit(selectUser(await store.load(), "zmx"));
  await assert.rejects(apply(stale), /本机题库已变化/);
  assert.equal((await apply(await preview())).ongoing, 1);
  const student = await store.load();
  assert.equal(student.attempts.length, 0);
  assert.equal(student.round, null);
  assert.notEqual(student.sync?.links["1"].local, q.id);
  const admin = progressOf(student, "admin");
  assert.equal(admin.attempts[0].questionId, q.id);
  assert.equal(admin.round?.ids[0], q.id);
  await store.commit(selectUser(student, "admin"));
  assert.deepEqual((await store.load()).round, admin.round);
});

test("legacy IDs link once; only changed entries or chapters transfer; local notes and grading history survive", async t => {
  const { store, name, source, remote, catalog, batches, requests, preview, apply } = await setup(t);
  const q = source.questions[0];
  const round = choose(start("练习", [q]), q, "true");
  await store.commit({ questions: [q], notes: { [q.id]: { solution: "手机解析" } }, round });
  await store.commit(submit(round, q, 123));
  source.personalData.notes.set(1, { solution: "电脑解析", diagnosis: "个人资料" });
  const first = await apply(await preview());
  assert.equal(first.reused, 1);
  assert.equal(first.added, 1);
  const data = await (await browserStore(name)).load();
  assert.deepEqual(data.sync?.notes[q.id], { solution: "电脑解析" });
  assert.equal(effectiveNotes(data)?.[q.id].solution, "手机解析");
  assert.equal(await hasChanges(data, remote), false);
  requests.length = 0;
  assert.equal(await previewSync(data, store, remote), null);
  assert.deepEqual(requests, ["/manifest"]);
  catalog[3].title = "新章名";
  assert.equal(await hasChanges(data, remote), true);
  const chapters = await preview();
  assert.ok(chapters.catalogChanged);
  assert.equal((await apply(chapters)).updated, 0);
  assert.equal((await store.load()).sync?.catalog[3].title, "新章名");
  assert.deepEqual(batches, [["1", "2"]]);
  source.personalData.notes.set(1, { hint: "新提示" });
  assert.equal((await apply(await preview())).updated, 1);
  assert.deepEqual(batches.at(-1), ["1"]);
  assert.deepEqual(effectiveNotes(await store.load())?.[q.id], { solution: "手机解析", hint: "新提示" });
  source.questions[0] = question(q.question, false);
  const revision = await apply(await preview());
  assert.equal(revision.revised, 1);
  assert.equal(revision.ongoing, 1);
  const revised = await store.load();
  assert.deepEqual(revised.sync?.archived, [q.id]);
  assert.equal(revised.round?.ids[0], q.id);
  assert.equal(revised.attempts[0].result, "correct");
  assert.equal(revised.attempts[0].questionId, q.id);
  assert.notEqual(revised.sync?.links["1"].local, q.id);
  source.questions[0] = q;
  source.personalData.notes.set(1, { solution: "电脑解析" });
  assert.equal((await apply(await preview())).revised, 1);
  const latest = await store.load();
  const text = await createBackup(latest, store.readPhoto);
  assert.ok(!text.includes(remote.bank));
  const other = await browserStore(localId());
  const restored = previewRestore(text, await other.load()).change;
  assert.equal(restored.history?.added[0].questionId, q.id);
  assert.equal(restored.round?.ids[0], q.id);
  assert.equal(restored.questions?.length, 4);
  assert.equal(restored.sync?.bank, undefined);
  assert.deepEqual(restored.sync?.archived, latest.sync?.archived);
  assert.equal(restored.sync?.catalog[3].title, "新章名");
  assert.deepEqual(restored.notes, latest.notes);
  assert.deepEqual(restored.sync?.notes, latest.sync?.notes);
  await other.commit(restored);
  assert.equal(previewRestore(text, await other.load()).questionCount, 0);
  assert.equal(previewRestore(text, latest).change.sync?.bank, remote.bank);
});

test("only verified pictures survive an interrupted download; a 304 with lost media repairs only missing files", async t => {
  const { store, name, source, remote, preview, apply } = await setup(t);
  source.questions = [question("图一", true, 0), question("图二", false, 1)];
  const plan = await preview();
  assert.equal(plan.missing.length, 2);
  const request = remote.request;
  remote.request = async (path, ...args) => path.endsWith(pictures[1].hash) ? pictures[0].data : request(path, ...args);
  await assert.rejects(apply(plan), /图片校验失败/);
  assert.equal((await store.load()).sync, undefined);
  assert.equal((await store.load()).questions.length, 0);
  remote.request = request;
  const retry = await preview();
  assert.deepEqual(retry.missing, [pictures[1].hash]);
  await apply(retry);
  const db = await openDB(name);
  await db.delete("images", pictures[0].hash);
  db.close();
  const repair = await preview();
  assert.deepEqual(repair.missing, [pictures[0].hash]);
  assert.equal((await apply(repair)).added, 0);
  assert.equal(await previewSync(await store.load(), store, remote), null);
});

test("server-side removal is soft, scoped and reversible; changing scope never deletes other subjects", async t => {
  const { store, source, preview, apply, pair } = await setup(t);
  source.questions[1].textbook_section_id = "elsewhere";
  await apply(await preview());
  await pair({ subject: "math", personal: true });
  source.personalData.notes.set(1, { diagnosis: "已授权" });
  const filtered = await preview();
  assert.equal(filtered.count, 1);
  assert.equal(filtered.removed, 0);
  await apply(filtered);
  const q = source.questions[0];
  assert.equal((await store.load()).sync?.notes[q.id].diagnosis, "已授权");
  source.questions[0] = { ...q, textbook_section_id: "elsewhere" };
  const removal = await preview();
  assert.equal(removal.removed, 1);
  await apply(removal);
  assert.equal((await store.load()).sync?.links["1"].removed, true);
  assert.equal((await store.load()).questions.length, 2);
  source.questions[0] = q;
  assert.equal((await apply(await preview())).restored, 1);
  assert.equal((await store.load()).questions.length, 2);
});

test("ambiguous matches need a choice; tampered batches, stale plans and revoked authorizations cannot publish", async t => {
  const { store, source, service, remote, id, preview, apply } = await setup(t);
  const copy = { ...source.questions[0], id: localId(), tags: ["自建"] };
  await store.commit({ questions: [copy] });
  const request = remote.request;
  remote.request = async (path, ...args) => path.endsWith("/entries") ? [] : request(path, ...args);
  await assert.rejects(preview(), /不完整/);
  remote.request = request;
  const plan = await preview();
  assert.equal(plan.choices.length, 1);
  assert.equal(plan.prepare().added, 2);
  assert.equal(plan.prepare({ "1": copy.id }).reused, 1);
  await store.commit({ questions: [question("本机新题")] });
  await assert.rejects(apply(plan), /本机题库已变化/);
  const latest = await preview();
  service.revoke(id);
  await assert.rejects(apply(latest), /401/);
  assert.equal((await store.load()).sync, undefined);
  assert.equal((await store.load()).questions.length, 2);
});

test("a snapshot is device-bound and an evicted preview cannot advance the saved version", async t => {
  const { store, source, remote, pair, preview, apply } = await setup(t);
  await apply(await preview());
  const before = await store.load();
  source.questions[0].explanation = "尚未保存的修改";
  const plan = await preview();
  const oldDevice = { ...remote };
  await pair();
  await assert.rejects(remote.request(plan.path + "/catalog"), /410/);
  await assert.rejects(apply(plan), /410/);
  assert.ok(await oldDevice.request(plan.path + "/catalog"));
  await oldDevice.request("/manifest");
  await oldDevice.request("/manifest");
  await assert.rejects(applySync(plan, {}, store, oldDevice, async () => {
    throw new Error("should never commit");
  }), /410/);
  assert.deepEqual(await store.load(), before);
  assert.equal((await apply(await preview())).updated, 1);
});

test("pairing accepts only a versioned QR with an exact private HTTPS origin", () => {
  const invite = { v: 1, origin: "https://192.168.1.10:45877", pin: secret(), ticket: secret() };
  assert.equal(readInvitation(JSON.stringify(invite)).origin, invite.origin);
  for (const origin of ["https://example.com:45877", "https://192.168.1.10:45877/a", "http://10.0.1.2:45877",
    "https://127.0.0.1:45877", "https://172.32.0.1:45877", "https://192.168.1.1@other.test:45877"]) {
    assert.throws(() => readInvitation(JSON.stringify({ ...invite, origin })));
  }
});
