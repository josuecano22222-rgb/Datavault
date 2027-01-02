// Shared rules for the "detected databases" panel.
//
// The folder endpoint answers with rows the ledger has already judged: a file is ready, imported,
// gone, or not a database. This module turns those rows into sections, badges, and button labels so
// the panel shows the same thing everywhere, and every rule is covered by node --test.

const __ = (text) => (typeof window !== "undefined" && window.__ ? window.__(text) : text);

// Translate the format, then fill it: window.__ cannot know the placeholders of every caller.
const t = (text, args = []) =>
	args.reduce(
		(message, value, index) => message.replaceAll(`{${index}}`, String(value)),
		__(text)
	);

export const READY_STATES = ["Discovered", "Changed", "Failed"];
export const IMPORTED_STATES = ["Imported"];
export const MISSING_STATES = ["Missing"];
// A file a queued job has taken but has not started yet. It is neither waiting nor importing, and
// saying so is the point: a folder import used to mark every file "Importing" at the click.
export const QUEUED_STATES = ["Queued"];
export const BUSY_STATES = ["Importing"];

const STATE_LABELS = {
	Discovered: "Ready",
	Changed: "Changed since the import",
	Failed: "Last import failed",
	Queued: "Queued for import",
	Importing: "Importing",
	Imported: "Imported",
	Missing: "Deleted from the folder",
	Unsupported: "Not a database",
};

const STATE_TONES = {
	Discovered: "accent",
	Changed: "warning",
	Failed: "danger",
	Queued: "muted",
	Importing: "accent",
	Imported: "success",
	Missing: "muted",
	Unsupported: "muted",
};

// A page can be newer than the server it talks to: an app updated by copying files over an older
// checkout, or a deploy that has not been restarted. The page then knows endpoints the server has
// never heard of, and the server says so in a way nobody can act on.
const OUTDATED_SERVER = /cannot import name|has no attribute|Failed to get method|No module named/;

export function outdatedServerHint(message) {
	const text = String(message || "");
	if (!text) return "";
	return OUTDATED_SERVER.test(text)
		? __(
				"The page is newer than the running server. Run bench update, then bench restart, and reload this page."
		  )
		: "";
}

export function stateOf(row) {
	return (row && row.state) || "Discovered";
}

export function stateLabel(row) {
	const state = stateOf(row);
	return __(STATE_LABELS[state] || state);
}

export function stateTone(row) {
	return STATE_TONES[stateOf(row)] || "muted";
}

export function isReady(row) {
	return READY_STATES.includes(stateOf(row));
}

export function isImported(row) {
	return IMPORTED_STATES.includes(stateOf(row));
}

export function isMissing(row) {
	return MISSING_STATES.includes(stateOf(row));
}

export function isBusy(row) {
	return BUSY_STATES.includes(stateOf(row));
}

export function isQueued(row) {
	return QUEUED_STATES.includes(stateOf(row));
}

// A queued row is part of a running job, so the page keeps its quick poll while one exists.
export function isInFlight(row) {
	return isBusy(row) || isQueued(row);
}

export function canImport(row) {
	return isReady(row);
}

// Any row the worker is holding right now: what the panel polls quickly for.
export function busyRows(queue) {
	const sections = (queue && queue.sections) || {};
	return [
		...(sections.ready || []),
		...(sections.queued || []),
		...(sections.imported || []),
	].filter(isInFlight);
}

export function hasBusyRows(queue) {
	return busyRows(queue).length > 0;
}

export function canForget(row) {
	return isImported(row) || isMissing(row);
}

export function actionFor(row) {
	if (canImport(row)) {
		return {
			kind: "import",
			label: stateOf(row) === "Changed" ? __("Import again") : __("Import"),
		};
	}
	if (canForget(row)) {
		return { kind: "forget", label: __("Forget") };
	}
	return { kind: "", label: "" };
}

export function formatBytes(bytes) {
	const size = Number(bytes || 0);
	if (!size) return "";
	if (size < 1024) return `${size} B`;
	const units = ["KB", "MB", "GB", "TB"];
	let value = size / 1024;
	let unit = 0;
	while (value >= 1024 && unit < units.length - 1) {
		value /= 1024;
		unit += 1;
	}
	return `${value >= 10 ? Math.round(value) : value.toFixed(1)} ${units[unit]}`;
}

export function formatRows(rows) {
	const count = Number(rows || 0);
	if (!count) return "";
	return `${count.toLocaleString("en-US")} row${count === 1 ? "" : "s"}`;
}

// One line under the file name: what is in it and when it last moved.
export function artifactCaption(row) {
	const parts = [formatRows(row.rows), formatBytes(row.size)];
	if (row.duplicate_of) parts.push(t("same content as {0}", [row.duplicate_of]));
	if (row.rows_failed)
		parts.push(t("{0} skipped entries", [row.rows_failed.toLocaleString("en-US")]));
	return parts.filter(Boolean).join(" · ");
}

// Why a row is not offered, in the operator's words rather than the scanner's.
export function artifactReason(row) {
	if (row.last_error) return row.last_error;
	if (isQueued(row)) return __("Waiting for its turn in the running import.");
	const reasons = {
		not_sqlite: __("This is not a SQLite database."),
		not_datavault: __("This database was not written by the real-estate organizer."),
		locked: __("The database is being written by another program right now."),
		unreadable: __("The file could not be opened."),
		empty: __("The file is empty."),
		outside_root: __("The file is outside the import folder."),
		unrecognized_format: __("The database has an unknown format marker."),
	};
	return reasons[row.reason] || "";
}

export function folderNotice(queue) {
	if (!queue) return "";
	if (!queue.exists) {
		return t(
			"The import folder {0} is not there. Create it, or point datavault_import_artifacts_path somewhere else in site_config.json.",
			[queue.folder || ""]
		);
	}
	if (queue.error) return queue.error;
	return "";
}

export function sectionViews(queue) {
	const sections = (queue && queue.sections) || {};
	const rows = (key) => (Array.isArray(sections[key]) ? sections[key] : []);
	return [
		{
			key: "ready",
			title: __("Waiting to be imported"),
			empty: __("Every database in the folder has been imported."),
			rows: rows("ready"),
		},
		{
			key: "queued",
			title: __("Queued for import"),
			empty: __("No file is waiting for a queued import."),
			rows: rows("queued"),
		},
		{
			key: "imported",
			title: __("Already imported"),
			empty: __("Nothing has been imported from this folder yet."),
			rows: rows("imported"),
		},
		{
			key: "missing",
			title: __("Deleted from the folder"),
			empty: __("No imported database has gone missing."),
			rows: rows("missing"),
		},
		{
			key: "unsupported",
			title: __("Not importable"),
			empty: "",
			rows: rows("unsupported"),
		},
	].filter((section) => section.rows.length || section.key === "ready");
}

export function summaryText(counts) {
	if (!counts) return "";
	const ready = Number(counts.discovered || 0);
	const queued = Number(counts.queued || 0);
	const imported = Number(counts.imported || 0);
	const missing = Number(counts.missing || 0);
	const parts = [ready ? t("{0} waiting", [ready]) : __("nothing waiting")];
	if (queued) parts.push(t("{0} queued", [queued]));
	if (imported) parts.push(t("{0} imported", [imported]));
	if (missing) parts.push(t("{0} deleted", [missing]));
	return parts.join(" · ");
}

export function importAllLabel(count) {
	const total = Number(count || 0);
	return total ? t("Import all waiting ({0})", [total]) : __("Import all waiting");
}

// What the "Import all" button would actually send: the rows whose turn it is.
export function importableRows(queue) {
	return ((queue && queue.sections && queue.sections.ready) || []).filter(isReady);
}

// A scan that ran out of time or of files says so, because the list it produced is partial.
export function scanNote(queue) {
	if (!queue || !queue.truncated) return "";
	if (queue.truncated_reason === "seconds") {
		return __(
			"The scan stopped after {0} s, so the folder is only partly listed. The rest appears on the next scan."
		).replace("{0}", String(Math.round(Number(queue.seconds) || 0)));
	}
	const read = Math.max(0, Number(queue.counts && queue.counts.files_in_folder) || 0);
	return __("Only the first {0} files in the folder were read.").replace(
		"{0}",
		read.toLocaleString("en-US")
	);
}

// A gateway timeout is not a folder problem the page can fix by retrying: the scan itself is too
// big for one request.
export function timeoutHint(message, status = 0) {
	const code = Number(status || 0);
	const text = String(message || "");
	if (code === 504 || code === 502 || code === 408 || /timed out|Gateway|504/i.test(text)) {
		return __(
			"The server gave up waiting for the folder scan. Import what is listed, then point datavault_import_artifacts_path at a smaller folder, or lower datavault_import_scan_seconds and let the remaining files arrive on later scans."
		);
	}
	return "";
}

// A lock wait timeout or deadlock on the ledger means a running import holds the row, not that
// the folder is broken. State the remedy instead of printing the database's traceback.
export function lockConflictHint(message) {
	const text = String(message || "");
	if (/lock wait timeout|deadlock found|try restarting transaction|\b1213\b/i.test(text)) {
		return __(
			"The import ledger is busy with a running import. Wait a moment, then refresh the list; the folder itself is unchanged."
		);
	}
	return "";
}

// How long the panel waits after a failed scan before asking again: 5 s, then 10, 20, 40, at most a
// minute. A page that keeps retrying a slow scan is what turns one slow request into an outage.
export function queueRetryDelay(failures) {
	const count = Math.max(0, Number(failures) || 0);
	if (!count) return 0;
	return Math.min(60, 5 * 2 ** (count - 1)) * 1000;
}

export function folderLine(queue) {
	if (!queue) return "";
	const scanned = Number(queue.scanned || 0);
	if (!scanned) return queue.folder || "";
	return t("{0} files in {1}", [scanned, queue.folder || ""]);
}

// A file imported and then deleted is a fact worth keeping, not an error.
export function missingNote(row) {
	if (!isMissing(row)) return "";
	return row.imported_on
		? t("Imported on {0}; the file has since been deleted.", [row.imported_on])
		: __("The file has been deleted.");
}
