// Run with: node --test datavault/tests/js/*.test.mjs
import assert from "node:assert/strict";
import test from "node:test";

import {
  artifactLine,
  controlsFor,
  failureReasons,
  failureRows,
  formatClock,
  formatCount,
  formatDuration,
  formatPercent,
  formatRate,
  failuresCsv,
  failuresFileName,
  formError,
  isActive,
  isTerminal,
  liveElapsed,
  capacityLine,
  capacityReasons,
  laneSetting,
  laneSummary,
  laneViews,
  parseLanes,
  pacingValue,
  parsePacing,
  progressPercent,
  progressView,
  shortenReason,
  shouldPoll,
  skippedReasons,
  budgetLine,
  staleNotice,
  stateLabel,
  stateTone,
  stateWithRequest,
} from "../../public/js/datavault_import/progress_model.js";

const job = (overrides = {}) => ({
  state: "running",
  processed: 0,
  total: 0,
  elapsed_seconds: 0,
  created: 0,
  updated: 0,
  failed: 0,
  retryable_failures: 0,
  failures: [],
  ...overrides,
});

test("counts and percentages read like a report", () => {
  assert.equal(formatCount(0), "0");
  assert.equal(formatCount(1234567), "1,234,567");
  assert.equal(formatCount(null), "0");
  assert.equal(formatPercent(0), "0%");
  assert.equal(formatPercent(50), "50%");
  assert.equal(formatPercent(42.5), "42.5%");
  assert.equal(formatPercent(120), "100%");
});

test("durations stay readable from seconds to hours", () => {
  assert.equal(formatDuration(0), "0s");
  assert.equal(formatDuration(9.4), "9s");
  assert.equal(formatDuration(59), "59s");
  assert.equal(formatDuration(60), "1m 00s");
  assert.equal(formatDuration(3599), "59m 59s");
  assert.equal(formatDuration(3600), "1h 00m");
  assert.equal(formatDuration(7385), "2h 03m");
  assert.equal(formatDuration(null), "—");
});

test("the ticking clock is minutes and seconds under an hour", () => {
  assert.equal(formatClock(0), "0:00");
  assert.equal(formatClock(9.9), "0:09");
  assert.equal(formatClock(65), "1:05");
  assert.equal(formatClock(3600), "1:00:00");
  assert.equal(formatClock(3725), "1:02:05");
  assert.equal(formatClock(undefined), "—");
});

test("speed is rounded, and a crawl is not reported as zero", () => {
  assert.equal(formatRate(0), "0 rows/s");
  assert.equal(formatRate(0.01), "< 0.1 rows/s");
  assert.equal(formatRate(12.34), "12.3 rows/s");
  assert.equal(formatRate(1), "1 rows/s");
  assert.equal(formatRate(250.4), "250 rows/s");
});

test("states are labelled and toned for the chip", () => {
  assert.equal(stateLabel("queued"), "Queued");
  assert.equal(stateLabel("running"), "Running");
  assert.equal(stateLabel("completed_with_errors"), "Completed with errors");
  assert.equal(stateTone("running"), "accent");
  assert.equal(stateTone("completed"), "success");
  assert.equal(stateTone("completed_with_errors"), "warning");
  assert.equal(stateTone("failed"), "danger");
  assert.equal(stateTone("nonsense"), "muted");
  assert.equal(isActive(job()), true);
  assert.equal(isActive(job({ state: "paused" })), false);
  assert.equal(isTerminal(job({ state: "cancelled" })), true);
  assert.equal(isTerminal(job()), false);
});

test("a pending request is shown before the worker carries it out", () => {
  assert.equal(stateWithRequest(job({ pause_requested: true })), "paused");
  assert.equal(stateWithRequest(job({ cancel_requested: true })), "cancelled");
  assert.equal(stateWithRequest(job()), "running");
  assert.equal(
    stateWithRequest(job({ state: "paused", pause_requested: true })),
    "paused"
  );
});

test("elapsed time keeps counting while running and holds while paused", () => {
  const running = job({ elapsed_seconds: 10 });
  assert.equal(liveElapsed(running, 1000, 4000), 13);
  assert.equal(
    liveElapsed(job({ state: "paused", elapsed_seconds: 10 }), 1000, 4000),
    10
  );
  assert.equal(
    liveElapsed(job({ state: "completed", elapsed_seconds: 10 }), 1000, 4000),
    10
  );
  // A clock that is a moment behind never subtracts time.
  assert.equal(liveElapsed(running, 5000, 4000), 10);
});

test("percent falls back to the finished state when no total is known", () => {
  assert.equal(progressPercent(job({ processed: 5, total: 10 }), 5), 50);
  assert.equal(progressPercent(job({ processed: 5, total: 10 }), 20), 100);
  assert.equal(progressPercent(job({ state: "completed" }), 0), 100);
  assert.equal(progressPercent(job({ state: "running" }), 0), 0);
});

test("progress view reports how far, how long, how fast, how long left", () => {
  const view = progressView(
    job({ processed: 500, total: 1000, elapsed_seconds: 50 }),
    {
      since: 1000,
      now: 1000,
    }
  );
  assert.equal(view.percent, 50);
  assert.equal(view.percentText, "50%");
  assert.equal(view.countsText, "500 / 1,000");
  assert.equal(view.rate, 10);
  assert.equal(view.rateText, "10 rows/s");
  assert.equal(view.eta, 50);
  assert.equal(view.etaText, "0:50");
  assert.equal(view.elapsedText, "0:50");
  assert.equal(view.remaining, 500);
  assert.equal(view.tone, "accent");
});

test("progress view without a known total shows the clock but no estimate", () => {
  const view = progressView(
    job({ processed: 7, total: 0, elapsed_seconds: 2 }),
    {
      since: 0,
      now: 0,
    }
  );
  assert.equal(view.percent, 0);
  assert.equal(view.remaining, 0);
  assert.equal(view.eta, 0);
  assert.equal(view.etaText, "0:00");
  const unknown = progressView(
    job({ processed: 7, total: 100, elapsed_seconds: 0 }),
    {
      since: 0,
      now: 0,
    }
  );
  assert.equal(unknown.eta, null);
  assert.equal(unknown.etaText, "—");
});

test("the finished view counts what happened, including failures", () => {
  const view = progressView(
    job({
      state: "completed_with_errors",
      processed: 250,
      total: 250,
      created: 240,
      updated: 4,
      failed: 6,
      elapsed_seconds: 65.4,
      retryable_failures: 6,
      dry_run: true,
      import_type: "upsert",
    }),
    { since: 0, now: 0 }
  );
  assert.equal(view.percent, 100);
  assert.equal(view.eta, 0);
  assert.equal(view.elapsedLongText, "1m 05s");
  assert.equal(view.failedText, "6");
  assert.equal(view.updatedText, "4");
  assert.equal(view.tone, "warning");
  assert.equal(view.dryRun, true);
  assert.equal(view.importType, "upsert");
  assert.equal(view.retryableFailures, 6);
  assert.equal(view.error, "");
});

test("buttons follow the state and the outstanding failures", () => {
  assert.deepEqual(controlsFor(job()), {
    pause: true,
    resume: false,
    cancel: true,
    retry: false,
    pacing: true,
    lanes: false,
  });
  const paused = controlsFor(job({ state: "paused", retryable_failures: 2 }));
  assert.equal(paused.pause, false);
  assert.equal(paused.resume, true);
  assert.equal(paused.cancel, true);
  assert.equal(paused.retry, true);
  assert.equal(controlsFor(job({ pause_requested: true })).pause, false);
  assert.equal(controlsFor(job({ cancel_requested: true })).pause, false);
  const failed = controlsFor(job({ state: "failed" }));
  assert.equal(failed.resume, true);
  assert.equal(failed.cancel, true);
  // Lanes can be chosen on a job that is not running, and never on a finished one.
  assert.equal(paused.lanes, true);
  assert.equal(failed.lanes, true);
  assert.equal(controlsFor(job({ state: "completed" })).lanes, false);
  const done = controlsFor(job({ state: "completed" }));
  assert.equal(done.resume, false);
  assert.equal(done.cancel, false);
  assert.equal(done.pacing, false);
  assert.equal(
    controlsFor(job({ state: "cancelled", retryable_failures: 1 })).retry,
    true
  );
});

test("polling continues while the job is watched", () => {
  assert.equal(shouldPoll(job()), true);
  assert.equal(shouldPoll(job({ state: "marked" })), false);
  assert.equal(shouldPoll(job({ state: "paused" })), false);
  assert.equal(shouldPoll(null), false);
});

test("a silent worker is called out", () => {
  assert.equal(staleNotice(job()), "");
  assert.match(staleNotice(job({ is_stale: true })), /last known progress/);
});

test("a job that stopped early says how many rows it left", () => {
  const notice = staleNotice(
    job({ state: "failed", unfinished_rows: 1200000, unfinished_slices: 2 })
  );
  assert.match(notice, /1,200,000 rows were not reached/);
  assert.match(notice, /Resuming continues from them/);
});

test("a job that handed over says so, and how often", () => {
  assert.equal(staleNotice(job({ handovers: 0 })), "");
  const notice = staleNotice(job({ handovers: 2 }));
  assert.match(notice, /handed over to a fresh worker 2 time/);
});

test("the budget is shown with the time the job will hand over", () => {
  assert.equal(budgetLine(job()), "");
  const text = budgetLine(
    job({ budget_seconds: 14 * 3600, deadline_at: 1767225000 })
  );
  assert.match(text, /This worker may run for/);
  assert.match(text, /14h 00m/);
  assert.match(text, /hands over at \d\d:\d\d/);
});

test("failed rows are shown with the reference a person can act on", () => {
  const status = job({
    failures: [
      {
        row_id: 7,
        entry_name: "DER-0007",
        source_record_id: "rec-7",
        error: "Password is required",
      },
      { row_id: 9, error: "Duplicate" },
    ],
  });
  assert.deepEqual(failureRows(status, 1), [
    {
      rowId: "7",
      entryName: "DER-0007",
      sourceRecord: "rec-7",
      error: "Password is required",
    },
  ]);
  assert.equal(failureRows(status).length, 2);
  assert.equal(failureRows(status)[1].rowId, "9");
  assert.deepEqual(failureRows(job()), []);
});

test("the artifact is described before an import starts", () => {
  assert.equal(artifactLine(null), "");
  assert.equal(artifactLine({ rows: 0 }), "0 rows");
  assert.equal(
    artifactLine({
      rows: 12500,
      format: "frappe_import/1",
      skipped: { total: 0, reasons: {} },
    }),
    "12,500 rows · frappe_import/1"
  );
  assert.equal(
    artifactLine({
      rows: 74,
      format: "frappe_import/1",
      skipped: { total: 3, reasons: {} },
    }),
    "74 rows · 3 skipped · frappe_import/1"
  );
  // An artifact trimmed of its audit tables still describes its rows.
  assert.equal(artifactLine({ rows: 5 }), "5 rows");
});

test("skipped records are explained by the organizer's own reasons", () => {
  assert.deepEqual(skippedReasons(null), []);
  assert.deepEqual(
    skippedReasons({ skipped: { reasons: { missing_password: 0 } } }),
    []
  );
  const summary = {
    skipped: {
      total: 6,
      reasons: { missing_password: 4, missing_identifier: 2, other: 0 },
    },
  };
  assert.deepEqual(skippedReasons(summary), [
    "4 missing_password",
    "2 missing_identifier",
  ]);
  assert.deepEqual(skippedReasons(summary, 1), ["4 missing_password"]);
});

test("failure reasons collapse thousands of identical messages into one line", () => {
  const status = {
    failure_reasons: [
      {
        reason:
          "A URL that differs only in letter case, accents, or trailing spaces already exists.",
        count: 62,
      },
      {
        reason: "A Password that differs only in letter case already exists.",
        count: 7,
      },
      { reason: "never seen", count: 0 },
    ],
  };
  const reasons = failureReasons(status);
  assert.equal(reasons.length, 3);
  assert.equal(reasons[0].count, 62);
  assert.match(reasons[0].label, /^62 × A URL that differs/);
  assert.equal(reasons[2].label, "0 × never seen");
  // A long message is shortened for the chip but kept whole in the value.
  assert.ok(reasons[0].short.endsWith("…"));
  assert.ok(reasons[0].reason.endsWith("exists."));
  assert.deepEqual(failureReasons(null), []);
  assert.equal(failureReasons(status, 1).length, 1);
});

test("short reasons keep messages that fit untouched", () => {
  assert.equal(shortenReason("Password is required"), "Password is required");
  assert.equal(shortenReason("  spaced  "), "spaced");
  assert.equal(shortenReason("x".repeat(100)).length, 64);
});

test("the failed rows download as CSV an operator can open", () => {
  const status = {
    job_id: "0141e00811112222",
    failures: [
      {
        row_id: 256,
        entry_name: "",
        source_record_id: "299",
        source_path: "/vault/a.txt",
        source_line: "12",
        error: 'A URL that differs only in "case", or spaces',
      },
      { row_id: 7, source_record_id: "8", error: "Password is required" },
    ],
  };
  const lines = failuresCsv(status).split("\r\n");
  assert.equal(
    lines[0],
    "row_id,entry,source_record_id,source_path,source_line,reason"
  );
  assert.equal(
    lines[1],
    '256,,299,/vault/a.txt,12,"A URL that differs only in ""case"", or spaces"'
  );
  assert.equal(lines[2], "7,,8,,,Password is required");
  assert.equal(
    failuresCsv({ failures: [] }),
    "row_id,entry,source_record_id,source_path,source_line,reason"
  );
  assert.equal(
    failuresFileName(status),
    "datavault-import-0141e008-failures.csv"
  );
  assert.equal(failuresFileName(null), "datavault-import-job-failures.csv");
});

test("the failed rows can be filtered to one reason", () => {
  const status = {
    failures: [
      { row_id: 1, error: "A URL that differs" },
      { row_id: 2, error: "Password is required" },
      { row_id: 3, error: "A URL that differs" },
    ],
  };
  assert.equal(failureRows(status).length, 3);
  assert.deepEqual(
    failureRows(status, 200, "A URL that differs").map((row) => row.rowId),
    ["1", "3"]
  );
});

test("pacing is shown, parsed, and capped", () => {
  assert.equal(pacingValue(job()), "");
  assert.equal(pacingValue(job({ target_rows_per_second: 25 })), "25");
  assert.equal(parsePacing(""), 0);
  assert.equal(parsePacing("  "), 0);
  assert.equal(parsePacing("25"), 25);
  assert.equal(parsePacing("0.5"), 0.5);
  assert.equal(parsePacing("0"), 0);
  assert.throws(() => parsePacing("-1"), /negative/);
  assert.throws(() => parsePacing("fast"), /number/);
  assert.throws(() => parsePacing("20000"), /more than/);
  assert.throws(() => parsePacing("0.001"), /at least/);
});

test("the start form refuses an empty path and a bad pace", () => {
  assert.match(formError({}), /server path/);
  assert.equal(formError({ source_path: "/tmp/a.sqlite" }), "");
  assert.equal(
    formError({
      source_path: "/tmp/a.sqlite",
      batch_size: 500,
      rows_per_second: "25",
    }),
    ""
  );
  assert.match(
    formError({ source_path: "/tmp/a.sqlite", rows_per_second: "x" }),
    /number/
  );
  assert.match(
    formError({ source_path: "/tmp/a.sqlite", batch_size: 9000 }),
    /between 1 and 5000/
  );
});

test("lanes are shown one row each, measured against their own slice", () => {
  const status = {
    worker_lanes: 3,
    auto_lanes: true,
    lanes: [
      {
        index: 0,
        state: "done",
        rows: 50,
        processed: 50,
        failed: 2,
        last_row_id: 50,
      },
      { index: 1, state: "running", rows: 50, processed: 20, last_row_id: 70 },
      { index: 2, state: "pending", rows: 0, processed: 0 },
    ],
  };
  const lanes = laneViews(status);
  assert.deepEqual(
    lanes.map((lane) => lane.label),
    ["Lane 1", "Lane 2", "Lane 3"]
  );
  assert.equal(lanes[0].percent, 100);
  assert.equal(lanes[1].percent, 40);
  assert.equal(lanes[1].countsText, "20 / 50");
  assert.equal(lanes[2].percent, 0);
  assert.deepEqual(
    lanes.map((lane) => lane.tone),
    ["success", "accent", "muted"]
  );
  assert.equal(lanes[0].failed, 2);
  assert.equal(laneSummary(status), "3 lanes · 1 running · 1 done");
  // A single-lane job has no strip and nothing to summarise.
  assert.deepEqual(laneViews({ worker_lanes: 1, lanes: [] }), []);
  assert.equal(laneSummary({ worker_lanes: 1, lanes: [] }), "");
  assert.equal(
    laneSetting({ worker_lanes: 4, auto_lanes: true }).text,
    "4 lanes, measured"
  );
  assert.equal(
    laneSetting({ worker_lanes: 4, auto_lanes: false }).text,
    "4 lanes, chosen"
  );
  assert.equal(laneSetting({}).lanes, 1);
});

test("the capacity panel says what the server has and why", () => {
  const capacity = {
    cpu_cores: 8,
    memory_available_mb: 12288,
    database: { engine: "mariadb", limit: 151, in_use: 128, free: 23 },
    plan: {
      lanes: 8,
      reasons: ["8 lanes, capped by the 8-lane ceiling", "8 CPU cores"],
    },
  };
  assert.equal(
    capacityLine(capacity),
    "8 CPU cores · 12,288 MB free · 23 of 151 connections free"
  );
  assert.deepEqual(capacityReasons(capacity, 1), [
    "8 lanes, capped by the 8-lane ceiling",
  ]);
  assert.equal(capacityLine({}), "");
  assert.equal(capacityLine(null), "");
  assert.deepEqual(capacityReasons(null), []);
});

test("a lane count is a whole number within the ceiling, and 0 means measure it", () => {
  assert.equal(parseLanes(""), 0);
  assert.equal(parseLanes("0"), 0);
  assert.equal(parseLanes("6"), 6);
  assert.throws(() => parseLanes("2.5"), /whole number/);
  assert.throws(() => parseLanes("-1"), /negative/);
  assert.throws(() => parseLanes("17"), /more than 16/);
  assert.match(
    formError({ source_path: "/tmp/a.sqlite", worker_lanes: "99" }),
    /more than 16/
  );
  assert.equal(
    formError({ source_path: "/tmp/a.sqlite", worker_lanes: "4" }),
    ""
  );
});
