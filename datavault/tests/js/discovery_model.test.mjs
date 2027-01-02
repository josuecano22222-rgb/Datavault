// Run with: node --test datavault/tests/js/*.test.mjs
import assert from "node:assert/strict";
import test from "node:test";

import {
  actionFor,
  busyRows,
  hasBusyRows,
  artifactCaption,
  artifactReason,
  canForget,
  canImport,
  folderLine,
  folderNotice,
  formatBytes,
  formatRows,
  importAllLabel,
  importableRows,
  isBusy,
  isInFlight,
  isMissing,
  isQueued,
  isReady,
  lockConflictHint,
  missingNote,
  outdatedServerHint,
  queueRetryDelay,
  scanNote,
  timeoutHint,
  sectionViews,
  stateLabel,
  stateTone,
  summaryText,
} from "../../public/js/datavault_import/discovery_model.js";

const row = (overrides = {}) => ({
  name: "ARTIFACT-000001",
  file_name: "jan.sqlite",
  state: "Discovered",
  rows: 1204,
  size: 4096,
  ...overrides,
});

const queue = (sections = {}, overrides = {}) => ({
  folder: "/home/frappe/artifacts",
  exists: true,
  scanned: 3,
  sections: {
    ready: [],
    imported: [],
    missing: [],
    unsupported: [],
    ...sections,
  },
  counts: { discovered: 0, imported: 0, missing: 0, unsupported: 0 },
  ...overrides,
});

test("states map to badges and actions", () => {
  assert.equal(stateTone(row()), "accent");
  assert.equal(stateLabel(row()), "Ready");
  assert.equal(
    stateLabel(row({ state: "Changed" })),
    "Changed since the import"
  );
  assert.equal(stateTone(row({ state: "Failed" })), "danger");
  assert.equal(stateTone(row({ state: "Imported" })), "success");
  assert.equal(stateTone(row({ state: "Unsupported" })), "muted");
});

test("only a waiting row can be imported, and only a known one can be forgotten", () => {
  assert.equal(canImport(row()), true);
  assert.equal(canImport(row({ state: "Changed" })), true);
  assert.equal(canImport(row({ state: "Failed" })), true);
  assert.equal(canImport(row({ state: "Imported" })), false);
  assert.equal(canImport(row({ state: "Importing" })), false);
  assert.equal(canForget(row({ state: "Imported" })), true);
  assert.equal(canForget(row({ state: "Missing" })), true);
  assert.equal(canForget(row()), false);
  assert.equal(isBusy(row({ state: "Importing" })), true);
  assert.equal(isMissing(row({ state: "Missing" })), true);
  assert.equal(isReady(row({ state: "Unsupported" })), false);
});

test("rows being imported make the panel poll faster", () => {
  assert.equal(hasBusyRows(queue()), false);
  assert.equal(
    hasBusyRows(
      queue({ ready: [row()], imported: [row({ state: "Importing" })] })
    ),
    true
  );
  assert.deepEqual(
    busyRows(
      queue({
        imported: [row({ state: "Importing", name: "ARTIFACT-000009" })],
      })
    ).map((r) => r.name),
    ["ARTIFACT-000009"]
  );
});

test("a page newer than its server says what to run", () => {
  const hint = outdatedServerHint(
    "Failed to get method for command datavault.api.import_queue.artifact_queue with cannot import name 'require_import_permission' from 'datavault.db_import'"
  );
  assert.match(hint, /bench update/);
  assert.match(hint, /bench restart/);
  assert.match(
    outdatedServerHint("No module named 'datavault.artifact_scan'"),
    /bench update/
  );
  assert.equal(outdatedServerHint("The import folder is not there"), "");
  assert.equal(outdatedServerHint(""), "");
  assert.equal(outdatedServerHint(undefined), "");
});

test("a partial scan says what it did not read", () => {
  assert.equal(
    scanNote(
      queue({}, { truncated: true, truncated_reason: "seconds", seconds: 20.4 })
    ),
    "The scan stopped after 20 s, so the folder is only partly listed. The rest appears on the next scan."
  );
  assert.match(
    scanNote(
      queue(
        {},
        {
          truncated: true,
          truncated_reason: "files",
          counts: { files_in_folder: 2000 },
        }
      )
    ),
    /first 2,000 files/
  );
  assert.equal(scanNote(queue()), "");
  assert.equal(scanNote(null), "");
});

test("a gateway timeout points at the scan, not at the folder", () => {
  assert.match(timeoutHint("", 504), /gave up waiting for the folder scan/);
  assert.match(timeoutHint("Request Timed Out"), /gave up waiting/);
  assert.match(timeoutHint("", 408), /gave up waiting/);
  assert.equal(timeoutHint("The import folder /x is not there", 500), "");
  assert.equal(timeoutHint("", 0), "");
});

test("a ledger lock conflict points at the running import", () => {
  assert.match(
    lockConflictHint(
      "(1205, 'Lock wait timeout exceeded; try restarting transaction')"
    ),
    /busy with a running import/
  );
  assert.match(
    lockConflictHint("Deadlock found when trying to get lock"),
    /busy with a running import/
  );
  assert.equal(lockConflictHint("The import folder /x is not there"), "");
});

test("failed scans back off instead of hammering the server", () => {
  assert.equal(queueRetryDelay(0), 0);
  assert.equal(queueRetryDelay(1), 5000);
  assert.equal(queueRetryDelay(2), 10000);
  assert.equal(queueRetryDelay(3), 20000);
  assert.equal(queueRetryDelay(9), 60000);
});

test("a changed file is re-offered under its own label", () => {
  assert.deepEqual(actionFor(row()), { kind: "import", label: "Import" });
  assert.deepEqual(actionFor(row({ state: "Changed" })), {
    kind: "import",
    label: "Import again",
  });
  assert.deepEqual(actionFor(row({ state: "Imported" })), {
    kind: "forget",
    label: "Forget",
  });
  assert.deepEqual(actionFor(row({ state: "Unsupported" })), {
    kind: "",
    label: "",
  });
});

test("sizes and counts read like a person wrote them", () => {
  assert.equal(formatBytes(512), "512 B");
  assert.equal(formatBytes(4096), "4.0 KB");
  assert.equal(formatBytes(15 * 1024 * 1024), "15 MB");
  assert.equal(formatBytes(0), "");
  assert.equal(formatRows(1204), "1,204 rows");
  assert.equal(formatRows(1), "1 row");
  assert.equal(formatRows(0), "");
  assert.equal(artifactCaption(row()), "1,204 rows · 4.0 KB");
  assert.equal(
    artifactCaption(row({ duplicate_of: "ARTIFACT-000002", rows_failed: 3 })),
    "1,204 rows · 4.0 KB · same content as ARTIFACT-000002 · 3 skipped entries"
  );
});

test("a refusal is explained in the operator's words", () => {
  assert.equal(
    artifactReason(row({ reason: "not_datavault" })),
    "This database was not written by the real-estate organizer."
  );
  assert.equal(
    artifactReason(row({ reason: "locked" })),
    "The database is being written by another program right now."
  );
  assert.equal(
    artifactReason(row({ last_error: "the import crashed" })),
    "the import crashed"
  );
  assert.equal(artifactReason(row()), "");
});

test("a missing folder is reported with what to do about it", () => {
  assert.match(folderNotice(queue({}, { exists: false })), /is not there/);
  assert.equal(folderNotice(queue()), "");
  assert.equal(folderNotice(null), "");
  assert.equal(folderLine(queue()), "3 files in /home/frappe/artifacts");
  assert.equal(folderLine(queue({}, { scanned: 0 })), "/home/frappe/artifacts");
});

test("sections keep their order and drop the empty optional ones", () => {
  const views = sectionViews(
    queue({
      ready: [row()],
      imported: [row({ state: "Imported" })],
      unsupported: [row({ state: "Unsupported" })],
    })
  );
  assert.deepEqual(
    views.map((view) => view.key),
    ["ready", "imported", "unsupported"]
  );
  assert.equal(views[0].title, "Waiting to be imported");
  assert.equal(views[0].rows.length, 1);
  assert.equal(
    views[0].empty,
    "Every database in the folder has been imported."
  );
});

test("an empty queue still shows where imports would land", () => {
  const views = sectionViews(queue());
  assert.deepEqual(
    views.map((view) => view.key),
    ["ready"]
  );
  assert.deepEqual(views[0].rows, []);
  assert.deepEqual(
    sectionViews(null).map((view) => view.key),
    ["ready"]
  );
});

test("the summary and the button say how much work is waiting", () => {
  assert.equal(
    summaryText({ discovered: 2, imported: 3, missing: 1 }),
    "2 waiting · 3 imported · 1 deleted"
  );
  assert.equal(
    summaryText({ discovered: 0, imported: 0, missing: 0 }),
    "nothing waiting"
  );
  assert.equal(summaryText(null), "");
  assert.equal(importAllLabel(2), "Import all waiting (2)");
  assert.equal(importAllLabel(0), "Import all waiting");
});

test("import all sends only the waiting rows", () => {
  const rows = importableRows(
    queue({
      ready: [row(), row({ name: "ARTIFACT-000002", state: "Changed" })],
    })
  );
  assert.deepEqual(
    rows.map((item) => item.name),
    ["ARTIFACT-000001", "ARTIFACT-000002"]
  );
  assert.deepEqual(importableRows(null), []);
});

test("a deleted import says when it was imported", () => {
  assert.equal(
    missingNote(row({ state: "Missing", imported_on: "2026-12-01 09:00:00" })),
    "Imported on 2026-12-01 09:00:00; the file has since been deleted."
  );
  assert.equal(
    missingNote(row({ state: "Missing" })),
    "The file has been deleted."
  );
  assert.equal(missingNote(row()), "");
});

test("a queued file says it is queued, not importing", () => {
  const queued = row({ state: "Queued" });
  assert.equal(stateLabel(queued), "Queued for import");
  assert.equal(stateTone(queued), "muted");
  assert.ok(isQueued(queued));
  assert.ok(!isBusy(queued), "nothing is running for this file yet");
  assert.ok(
    isInFlight(queued),
    "but it belongs to a job, so the page keeps polling"
  );
  assert.ok(!canImport(queued), "a queued file cannot be queued twice");
  assert.equal(
    artifactReason(queued),
    "Waiting for its turn in the running import."
  );
});

test("the queued section lists what a job has taken", () => {
  const views = sectionViews(
    queue({ queued: [row({ state: "Queued" })], ready: [row()] })
  );
  const titles = views.map((section) => section.key);
  assert.deepEqual(titles, ["ready", "queued"]);
  assert.equal(views[1].title, "Queued for import");
  assert.equal(views[1].rows.length, 1);
});

test("the summary counts queued files apart from waiting ones", () => {
  assert.equal(
    summaryText({ discovered: 3, queued: 2, imported: 10 }),
    "3 waiting · 2 queued · 10 imported"
  );
  assert.equal(
    summaryText({ discovered: 0, queued: 0, imported: 4 }),
    "nothing waiting · 4 imported"
  );
});

test("a queued row keeps the fast poll alive", () => {
  assert.ok(hasBusyRows(queue({ queued: [row({ state: "Queued" })] })));
  assert.equal(
    busyRows(queue({ queued: [row({ state: "Queued" })] })).length,
    1
  );
});
