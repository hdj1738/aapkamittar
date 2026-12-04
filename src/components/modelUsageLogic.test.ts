import { describe, it } from "node:test";
import { strict as assert } from "node:assert";
import { totalTokens, totalCost, formatUsd } from "./modelUsageLogic.js";

describe("totalTokens", () => {
  it("sums over three fixtures", () => {
    const result = totalTokens([
      { model: "gpt-4", provider: "openai", task_complexity: "low", tokens_used: 100, cost_usd: 0.05 },
      { model: "sonnet", provider: "anthropic", task_complexity: "medium", tokens_used: 200, cost_usd: 0.10 },
      { model: "haiku", provider: "anthropic", task_complexity: "low", tokens_used: 50, cost_usd: 0.02 },
    ]);
    assert.strictEqual(result, 350);
  });
});

describe("totalCost", () => {
  it("sums over three fixtures", () => {
    const result = totalCost([
      { model: "gpt-4", provider: "openai", task_complexity: "low", tokens_used: 100, cost_usd: 0.05 },
      { model: "sonnet", provider: "anthropic", task_complexity: "medium", tokens_used: 200, cost_usd: 0.10 },
      { model: "haiku", provider: "anthropic", task_complexity: "low", tokens_used: 50, cost_usd: 0.02 },
    ]);
    assert.strictEqual(result, 0.17);
  });
});

describe("formatUsd", () => {
  it("formatUsd(1.5) => '$1.50'", () => {
    assert.strictEqual(formatUsd(1.5), "$1.50");
  });
  it("formatUsd(0) => '$0.00'", () => {
    assert.strictEqual(formatUsd(0), "$0.00");
  });
  it("formatUsd(0.01) => '$0.01'", () => {
    assert.strictEqual(formatUsd(0.01), "$0.01");
  });
});