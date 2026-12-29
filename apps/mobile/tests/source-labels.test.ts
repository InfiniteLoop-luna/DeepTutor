import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { Detail, Practice } from "../src/Practice";
import { displayTags, fallbackGroup, readQuestion } from "../src/questions";
import { start } from "../src/study";

const source = "来源 · image00010.jpg";
const noop = () => {};

test("an existing image source is hidden on the question without losing its chapter, photo or saved round", () => {
  const q = readQuestion({
    type: "简答题", question: "计算", answer: "3", textbook_section_id: "b1-2",
    tags: [source, "套题 · 周练", "题型 · 填空题", "待补答案"],
  }, "q1", { photo: "a".repeat(64) });
  const common = { q, back: noop, saveNote: async () => true };
  const round = start(source, [q]);
  const detail = renderToStaticMarkup(createElement(Detail, { ...common, practice: noop }));
  const practice = renderToStaticMarkup(createElement(Practice, {
    ...common, round, user: "zmx", select: noop, advance: noop, assess: noop, busy: false,
  }));
  for (const html of [detail, practice]) {
    assert.doesNotMatch(html, /image00010\.jpg/);
    assert.match(html, /数学 · 必修第一册 · 第2章/);
    assert.match(html, /套题 · 周练/);
    assert.match(html, /填空题/);
    assert.match(html, /待补答案/);
    assert.match(html, /正在读取题图/);
  }
  assert.doesNotMatch(detail, /图片导入/);
  assert.match(practice, /<h1>来源 · 图片导入<\/h1>/);
  assert.equal(round.title, source);
  assert.ok(q.tags.includes(source));
});

test("image sources share one filter per question and retain descriptive source titles", () => {
  const tags = [source, "来源 · IMG_0240.HEIC", "来源 · 微信图片_20260801_2_3.jpg", "来源.IMAGE004.png",
    "来源 · 函数零点问题.jpeg", "来源 · 月考.pdf", "来源 · 习题册", "image00010.jpg"];
  assert.deepEqual(displayTags({ tags }), ["来源 · 图片导入", ...tags.slice(4)]);
  assert.equal(tags[0], source);
});

test("unfiled questions never group by their source, question type, set or answer status", () => {
  const tags = [source, "套题 · 周练", "题型 · 单选题", "待补答案", "解析 · 待补解析"];
  assert.equal(fallbackGroup({ tags }), "未分类");
  assert.equal(fallbackGroup({ tags: [...tags, "英语", "语法"] }), "英语");
});
