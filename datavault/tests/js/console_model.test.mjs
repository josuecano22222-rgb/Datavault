// Run with: node --test datavault/tests/js/*.test.mjs
import assert from "node:assert/strict";
import test from "node:test";

import {
  defaultSortArgument,
  maximumTypeCount,
  resultLabel,
  typeCounts,
} from "../../public/js/datavault_console/console_model.js";

test("the chart counts each type once per row and sorts by count", () => {
  const rows = [
    { type: "URL" },
    { type: "URL" },
    { type: "EMAIL" },
    { type: "" },
    { type: null },
  ];
  // Equal counts are ordered by label, as `localeCompare` sees it: "un…" before "ur…".
  assert.deepEqual(typeCounts(rows), [
    { label: "Unspecified", count: 2 },
    { label: "URL", count: 2 },
    { label: "EMAIL", count: 1 },
  ]);
});

test("types are translated through the page translator", () => {
  const translate = (text) => `[${text}]`;
  assert.deepEqual(typeCounts([{ type: "URL" }], {}, translate), [
    { label: "[URL]", count: 1 },
  ]);
});

test("a missing type is labelled, never rendered as undefined", () => {
  const labels = typeCounts([{}, { type: "" }], {
    unspecified: "Unlabelled",
  }).map((item) => item.label);
  assert.deepEqual(labels, ["Unlabelled"]);
});

test("the tallest bar is at least one, so heights stay finite", () => {
  assert.equal(maximumTypeCount([]), 1);
  assert.equal(maximumTypeCount([{ count: 0 }]), 1);
  assert.equal(maximumTypeCount([{ count: 4 }, { count: 9 }]), 9);
});

test("the panel says what it is showing", () => {
  const labels = { search: "نتائج البحث", recent: "أحدث السجلات" };
  assert.equal(resultLabel({ query: "abc" }, labels), "نتائج البحث");
  assert.equal(resultLabel({ query: "" }, labels), "أحدث السجلات");
  assert.equal(resultLabel(null, labels), "أحدث السجلات");
});

test("the console always asks for newest first", () => {
  assert.deepEqual(JSON.parse(defaultSortArgument()), [
    { field: "modified", direction: "desc" },
  ]);
});
