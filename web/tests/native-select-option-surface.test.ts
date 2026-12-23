import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import assert from "node:assert/strict";

const css = fs.readFileSync(
  path.resolve(process.cwd(), "app/globals.css"),
  "utf8",
);

const PALETTES = [":root", ".dark", ".theme-snow", ".theme-glass"];

function themeBlock(selector: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return css.match(new RegExp(`${escaped}\\s*\\{([^}]+)\\}`))?.[1] ?? "";
}

// A native select's dropdown is painted by the platform, and each row takes its
// colours from the <option> itself — ancestors are not inherited into it. The
// question-bank filters shipped options that named no surface at all, so
// Chromium composited the control's own background (glass: 6% white) over the
// popup's white body and rendered the inherited white text on a white list.
test("native select popup rows paint an explicit surface and text colour", () => {
  const rule = css.match(/(?:^|\n)\s*option,\s*\n?\s*optgroup\s*\{([^}]+)\}/)?.[1] ?? "";
  assert.ok(
    rule,
    "globals.css must style option/optgroup so native dropdown rows are readable",
  );
  assert.match(rule, /background-color:\s*var\(--background\)/);
  assert.match(rule, /color:\s*var\(--foreground\)/);
});

// The rule above only stays readable while those two tokens are opaque: a
// translucent --background (the glass palette's --card shape) puts the popup
// back on the composited-over-white path that made the options disappear.
test("every palette keeps the dropdown surface token opaque", () => {
  for (const selector of PALETTES) {
    const block = themeBlock(selector);
    const value = block.match(/--background:\s*([^;\n]+)/)?.[1]?.trim() ?? "";
    assert.ok(value, `${selector} is missing --background`);
    assert.doesNotMatch(
      value,
      /^(?:rgba?|hsla?)\(|^transparent$/i,
      `${selector} --background must be opaque: native select popups composite a translucent surface over white`,
    );
    assert.doesNotMatch(
      value,
      /^#[0-9a-f]{4}$|^#[0-9a-f]{8}$/i,
      `${selector} --background must be opaque: a hex value with an alpha channel is not a dropdown surface`,
    );
  }
});
