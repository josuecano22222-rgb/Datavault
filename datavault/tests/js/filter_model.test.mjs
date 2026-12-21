// Run with: node --test datavault/tests/js/*.test.mjs
import assert from "node:assert/strict";
import test from "node:test";

import {
  createCondition,
  createFilterGroup,
  filterConditionCount,
  filterDepth,
  serializeFilterGroup,
  setConditionField,
  setConditionOperator,
  setMultiText,
} from "../../public/js/datavault_search/filter_model.js";

function groupWith(...conditions) {
  return { ...createFilterGroup(), conditions };
}

test("empty groups are dropped instead of being sent", () => {
  assert.equal(serializeFilterGroup(null), null);
  const root = createFilterGroup();
  root.groups.push(createFilterGroup());
  assert.equal(serializeFilterGroup(root), null);
});

test("an incomplete condition is an error, never silently dropped", () => {
  assert.throws(() => serializeFilterGroup(groupWith(createCondition())));
  assert.throws(() =>
    serializeFilterGroup(groupWith(createCondition("username")))
  );
  const range = createCondition("creation");
  setConditionOperator(range, "between");
  range.value.from = "2026-01-01";
  assert.throws(() => serializeFilterGroup(groupWith(range)));
});

test("nested groups keep their match and negation, without draft ids", () => {
  const child = groupWith({ ...createCondition("username"), value: "alice" });
  child.match = "any";
  child.negate = true;
  const root = createFilterGroup();
  root.groups.push(child);
  assert.deepEqual(serializeFilterGroup(root), {
    match: "all",
    negate: false,
    conditions: [],
    groups: [
      {
        match: "any",
        negate: true,
        conditions: [
          { field: "username", operator: "contains", value: "alice" },
        ],
        groups: [],
      },
    ],
  });
  assert.equal(filterConditionCount(root), 1);
  assert.equal(filterDepth(root), 2);
});

test("empty checks need no value", () => {
  const condition = createCondition("email_address");
  setConditionOperator(condition, "is_empty");
  assert.deepEqual(serializeFilterGroup(groupWith(condition)).conditions, [
    { field: "email_address", operator: "is_empty" },
  ]);
});

test("changing the field resets the operator and value", () => {
  const condition = { ...createCondition("username"), value: "alice" };
  setConditionField(condition, { fieldname: "creation", kind: "date" });
  assert.equal(condition.operator, "between");
  assert.deepEqual(condition.value, { from: "", to: "" });
});

test("multi-value text is split per line and capped at 200 values", () => {
  const condition = createCondition("username");
  setConditionOperator(condition, "in");
  setMultiText(condition, " alice \r\n\r\nbob, jr");
  assert.deepEqual(condition.value, ["alice", "bob, jr"]);
  setMultiText(
    condition,
    Array.from({ length: 201 }, (_, index) => `u${index}`).join("\n")
  );
  assert.throws(() => serializeFilterGroup(groupWith(condition)));
});
