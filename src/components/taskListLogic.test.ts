import { describe, it } from "node:test";
import { strict as assert } from "node:assert";
import { nextStatuses, formatTaskStatus } from "./taskListLogic.js";

describe("nextStatuses", () => {
  it("from pending => [in_progress, blocked]", () => {
    assert.deepStrictEqual(nextStatuses("pending"), ["in_progress", "blocked"]);
  });
  it("from in_progress => [completed, blocked]", () => {
    assert.deepStrictEqual(nextStatuses("in_progress"), ["completed", "blocked"]);
  });
  it("from blocked => [in_progress]", () => {
    assert.deepStrictEqual(nextStatuses("blocked"), ["in_progress"]);
  });
  it("from completed => []", () => {
    assert.deepStrictEqual(nextStatuses("completed"), []);
  });
});

describe("formatTaskStatus", () => {
  it("in_progress => 'In progress'", () => {
    assert.strictEqual(formatTaskStatus("in_progress"), "In progress");
  });
  it("pending => 'Pending'", () => {
    assert.strictEqual(formatTaskStatus("pending"), "Pending");
  });
  it("blocked => 'Blocked'", () => {
    assert.strictEqual(formatTaskStatus("blocked"), "Blocked");
  });
  it("completed => 'Completed'", () => {
    assert.strictEqual(formatTaskStatus("completed"), "Completed");
  });
});