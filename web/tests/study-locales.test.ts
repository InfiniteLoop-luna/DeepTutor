import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import { APP_LANGUAGES } from "../i18n/languages";

function catalog(code: string, name: string): Record<string, string> {
  return JSON.parse(readFileSync(path.join("locales", code, name), "utf8"));
}

function placeholders(text: string) {
  return (text.match(/\{\{[^}]+\}\}/g) ?? []).sort();
}

test("study translations preserve parameters and do not replace app keys", () => {
  const english = catalog("en", "study.json");
  const chinese = catalog("zh", "study.json");
  assert.deepEqual(Object.keys(chinese).sort(), Object.keys(english).sort());
  for (const { code } of APP_LANGUAGES) {
    if (!existsSync(path.join("locales", code, "study.json"))) continue;
    const base = catalog(code, "app.json");
    for (const [key, value] of Object.entries(catalog(code, "study.json"))) {
      const label = code + ": " + key;
      assert.ok(!Object.hasOwn(base, key), label);
      assert.ok(Object.hasOwn(english, key) && value.trim(), label);
      assert.deepEqual(placeholders(value), placeholders(english[key]), label);
    }
  }
});
