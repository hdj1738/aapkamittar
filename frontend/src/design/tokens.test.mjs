// Tests for the design token layer: schema, generation determinism and the
// accessibility floor. Run with: node --test frontend/src/design/

import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import {
  contrastRatio,
  evaluateContrast,
  flattenTokens,
  relativeLuminance,
  renderCss,
} from "./build-tokens.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const document = JSON.parse(readFileSync(join(here, "tokens.json"), "utf8"));

test("every token has a value and a description", () => {
  const pairs = flattenTokens(document);
  assert.ok(pairs.length >= 40, `expected the full token set, got ${pairs.length}`);
  for (const pair of pairs) {
    assert.ok(pair.value.trim(), `${pair.name} has a value`);
    assert.ok(pair.description, `${pair.name} declares a description`);
  }
});

test("token names are unique and valid CSS custom properties", () => {
  const pairs = flattenTokens(document);
  const names = pairs.map((pair) => pair.name);
  assert.equal(new Set(names).size, names.length);
  for (const name of names) {
    assert.match(name, /^[a-zA-Z][a-zA-Z0-9-]*$/, `${name} is a valid custom property`);
  }
});

test("the shipped palette keeps the CAT surface names", () => {
  const names = new Set(flattenTokens(document).map((pair) => pair.name));
  for (const name of [
    "bg",
    "bg-elevated",
    "bg-panel",
    "bg-hover",
    "border",
    "border-strong",
    "text",
    "text-muted",
    "accent",
    "accent-strong",
    "ok",
    "warn",
    "danger",
    "pending",
    "sans",
    "mono",
    "radius",
    "radius-sm",
  ]) {
    assert.ok(names.has(name), `token ${name} is present`);
  }
});

test("malformed token documents are refused", () => {
  assert.throws(() => flattenTokens(null), /must be an object/);
  assert.throws(() => flattenTokens({}), /'tokens' object/);
  assert.throws(
    () => flattenTokens({ tokens: { color: { bad: { value: "  " } } } }),
    /empty value/
  );
  assert.throws(
    () => flattenTokens({ tokens: { color: { bad: { description: "no value" } } } }),
    /string value/
  );
  assert.throws(
    () => flattenTokens({ tokens: { color: { "1bad": { value: "#fff" } } } }),
    /valid CSS custom property/
  );
});

test("generation is deterministic", () => {
  assert.equal(renderCss(document), renderCss(document));
});

test("the committed tokens.css matches the tokens", () => {
  const committed = readFileSync(join(here, "tokens.css"), "utf8");
  assert.equal(committed, renderCss(document), "run `node build-tokens.mjs` to regenerate");
});

test("the generated css defines every token as a custom property", () => {
  const css = renderCss(document);
  for (const pair of flattenTokens(document)) {
    assert.ok(css.includes(`--${pair.name}: ${pair.value};`), `${pair.name} is emitted`);
  }
});

test("contrast math follows WCAG 2.1", () => {
  assert.equal(contrastRatio("#ffffff", "#000000"), 21);
  assert.ok(Math.abs(relativeLuminance("#ffffff") - 1) < 1e-9);
  assert.ok(Math.abs(relativeLuminance("#000000")) < 1e-9);
  assert.throws(() => relativeLuminance("rgb(0,0,0)"), /#rrggbb/);
});

test("every declared pair meets its declared minimum", () => {
  const results = evaluateContrast(document);
  assert.ok(results.length >= 10);
  for (const entry of results) {
    assert.ok(
      entry.passes,
      `${entry.pair}: ${entry.ratio.toFixed(2)}:1 is below the declared ${entry.min}:1`
    );
  }
});

test("a failing contrast declaration is reported, not hidden", () => {
  const results = evaluateContrast({
    contrast: [{ pair: "synthetic", fg: "#000000", bg: "#000000", min: 4.5 }],
  });
  assert.equal(results[0].passes, false);
  assert.ok(results[0].ratio < 1.01);
});