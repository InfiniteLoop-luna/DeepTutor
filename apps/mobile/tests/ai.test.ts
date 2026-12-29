import assert from "node:assert/strict";
import { test } from "node:test";
import {
  clearProfile, configure, currentProfile, explain, preset, readReply, requestBody, validateProfile,
} from "../src/ai";
import { parsePhoto } from "../src/photos";
import { missingAnswer, readQuestion } from "../src/questions";

const q = readQuestion({
  question: "一加一是多少？", question_type: "single_choice", options: { A: "1", B: "2" },
  correct_answer: "B", explanation: "参考解析", tags: ["个人标签"],
});
const photo = parsePhoto(btoa("\xff\xd8\xfftest-image\xff\xd9"));

test("validate model settings before saving, normalize common endpoint forms", async () => {
  const expected = { model: "demo", endpoint: "https://example.test/v1/chat/completions" };
  assert.deepEqual(validateProfile({ endpoint: "https://example.test/v1/", model: " demo " }), expected);
  assert.deepEqual(validateProfile(expected), expected);
  for (const endpoint of ["http://example.test", "https://a:b@example.test/", "https://example.test?key=x",
    "https://example.test#x", "file:///local", "invalid"]) {
    assert.throws(() => validateProfile({ ...preset, endpoint }));
  }
  assert.throws(() => validateProfile({ ...preset, model: "bad\nmodel" }));
  await assert.rejects(configure(expected, "ab\ncd"), /密钥/);
  assert.equal(await currentProfile(), undefined);
});

test("hints omit the key to the question, photos require opt-in and must match the question", () => {
  const illustrated = { ...q, photo: photo.hash, solutionPhoto: photo.hash };
  const hint = JSON.parse(requestBody("demo", illustrated, "hint"));
  assert.deepEqual(JSON.parse(hint.messages[1].content), { 题干: q.question, 选项: q.options, 题图: "未附上" });
  const solution = JSON.parse(requestBody("demo", illustrated, "solution", photo.data));
  const content = solution.messages[1].content;
  assert.deepEqual(JSON.parse(content[0].text), { 题干: q.question, 选项: q.options, 参考答案: ["B"] });
  assert.equal(content[1].image_url.url, "data:image/jpeg;base64," + photo.data);
  assert.equal(content.length, 2);
  assert.throws(() => requestBody("m", { ...q, photo: "0".repeat(64) }, "hint", photo.data), /校验/);
  assert.throws(() => requestBody("m", { ...illustrated, question: "请根据图片作答" }, "hint"), /题图/);
  const text = requestBody("m", { ...q, correct_answer: [missingAnswer] }, "solution", photo.data);
  assert.ok(!text.includes(missingAnswer) && !text.includes(photo.data));
});

test("only an explicit generation sends one question to the configured host, never returns credentials", async t => {
  const fetchMock = t.mock.method(globalThis, "fetch", async (url: string, init: RequestInit) => {
    assert.equal(url, "https://example.test/v1/chat/completions");
    assert.equal(init.redirect, "error");
    assert.equal(init.credentials, "omit");
    assert.equal(init.method, "POST");
    assert.equal(new Headers(init.headers).get("Authorization"), "Bearer test-only");
    assert.doesNotMatch(String(init.body), /test-only|个人标签|参考解析|session_id/);
    assert.ok(!String(init.body).includes(q.id));
    const { model, stream, messages } = JSON.parse(String(init.body));
    assert.equal(model, "demo");
    assert.equal(stream, false);
    assert.deepEqual(JSON.parse(messages[1].content), { 题干: q.question, 选项: q.options, 参考答案: ["B"] });
    return Response.json({ choices: [{ message: { reasoning_content: "hidden", content: " 已解答 " } }] });
  });
  const selected = await configure({ endpoint: "https://example.test/v1", model: "demo" }, "test-only");
  assert.deepEqual(await currentProfile(), { endpoint: "https://example.test/v1/chat/completions", model: "demo" });
  assert.equal(fetchMock.mock.callCount(), 0);
  const signal = new AbortController().signal;
  assert.equal(await explain(selected, q, "solution", signal), "已解答");
  await assert.rejects(explain({ ...selected, endpoint: "https://other.test" }, q, "hint", signal), /连接失败/);
  await assert.rejects(explain(selected, q, "hint", AbortSignal.abort()), /取消/);
  await clearProfile();
  assert.equal(await currentProfile(), undefined);
  await assert.rejects(explain(selected, q, "hint", signal), /连接失败/);
  assert.equal(fetchMock.mock.callCount(), 1);
});

test("cancel an in-flight request and discard late results", async t => {
  const cancel = new AbortController();
  const profile = await configure(preset, "test-only");
  t.mock.method(globalThis, "fetch", async (_url: string, init: RequestInit) => {
    cancel.abort();
    assert.equal(init.signal?.aborted, true);
    return Response.json({ choices: [{ message: { content: "late" } }] });
  });
  await assert.rejects(explain(profile, q, "hint", cancel.signal), /取消/);
  await clearProfile();
});

test("errors never echo the service response or save incomplete or empty answers", () => {
  for (const status of [400, 401, 402, 403, 404, 422, 429, 500, 302]) {
    assert.throws(() => readReply({ status, body: "sensitive" }), (e: Error) => !e.message.includes("sensitive"));
  }
  for (const choice of [{ finish_reason: "length", message: { content: "incomplete" } },
    { message: { content: "", reasoning_content: "thought" } }, { message: { content: "长".repeat(20001) } },
    { message: { refusal: "no", content: "incomplete" } }]) {
    assert.throws(() => readReply({ status: 200, body: JSON.stringify({ choices: [choice] }) }));
  }
  assert.throws(() => readReply({ status: 200, body: "<html>" }), /有效/);
});
