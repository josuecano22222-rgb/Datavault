// Shared rules for the Datavault import progress panel.
//
// The server publishes counters, a clock, and a heartbeat; this module turns them
// into what a person watches (percent, elapsed, speed, time left) without a build
// step, so every rule below is covered by node --test.

const __ = (text) => (typeof window !== "undefined" && window.__ ? window.__(text) : text);

export const ACTIVE_STATES = ["queued", "running"];
export const TERMINAL_STATES = ["completed", "completed_with_errors", "cancelled"];

const STATE_LABELS = {
	queued: "Queued",
	running: "Running",
	paused: "Paused",
	cancelled: "Cancelled",
	completed: "Completed",
	completed_with_errors: "Completed with errors",
	failed: "Failed",
};

const STATE_TONES = {
	queued: "muted",
	running: "accent",
	paused: "warning",
	cancelled: "muted",
	completed: "success",
	completed_with_errors: "warning",
	failed: "danger",
};

export function isActive(status) {
	return ACTIVE_STATES.includes(stateOf(status));
}

export function isTerminal(status) {
	return TERMINAL_STATES.includes(stateOf(status));
}

export function stateOf(status) {
	return (status && status.state) || "queued";
}

export function stateLabel(state) {
	const key = typeof state === "string" ? state : stateOf(state);
	return STATE_LABELS[key] ? __(STATE_LABELS[key]) : key;
}

export function stateTone(state) {
	const key = typeof state === "string" ? state : stateOf(state);
	return STATE_TONES[key] || "muted";
}

/** A request that has been made but not yet carried out by the worker. */
export function stateWithRequest(status) {
	const state = stateOf(status);
	if (status && status.cancel_requested) return "cancelled";
	if (status && status.pause_requested && state === "running") return "paused";
	return state;
}

export function formatCount(value) {
	const number = Math.round(Number(value) || 0);
	return String(number).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

export function formatPercent(value) {
	const number = Math.max(0, Math.min(100, Number(value) || 0));
	const text = number.toFixed(1);
	return `${text.endsWith(".0") ? text.slice(0, -2) : text}%`;
}

/** Hours and minutes for a total, seconds for a short run. */
export function formatDuration(seconds) {
	if (seconds === null || seconds === undefined || Number.isNaN(Number(seconds))) return "—";
	const total = Math.max(0, Math.round(Number(seconds)));
	if (total < 60) return `${total}s`;
	const minutes = Math.floor(total / 60);
	if (minutes < 60) return `${minutes}m ${String(total % 60).padStart(2, "0")}s`;
	const hours = Math.floor(minutes / 60);
	return `${hours}h ${String(minutes % 60).padStart(2, "0")}m`;
}

/** A ticking clock: m:ss under an hour, h:mm:ss above it. */
export function formatClock(seconds) {
	if (seconds === null || seconds === undefined || Number.isNaN(Number(seconds))) return "—";
	const total = Math.max(0, Math.floor(Number(seconds)));
	const hours = Math.floor(total / 3600);
	const minutes = Math.floor((total % 3600) / 60);
	const tail = String(total % 60).padStart(2, "0");
	if (hours) return `${hours}:${String(minutes).padStart(2, "0")}:${tail}`;
	return `${minutes}:${tail}`;
}

export function formatRate(value) {
	const rate = Number(value) || 0;
	if (rate <= 0) return __("0 rows/s");
	if (rate < 0.1) return __("< 0.1 rows/s");
	const text = rate >= 100 ? String(Math.round(rate)) : String(Math.round(rate * 10) / 10);
	return `${text} ${__("rows/s")}`;
}

/**
 * Seconds this job has spent working.
 *
 * `since` is when the snapshot arrived and `now` the current time, so a running job
 * keeps counting between polls while a paused one holds still.
 */
export function liveElapsed(status, since, now) {
	const base = Math.max(0, Number(status && status.elapsed_seconds) || 0);
	if (!isActive(status)) return base;
	const drift = (Number(now) - Number(since)) / 1000;
	return base + Math.max(0, Number.isFinite(drift) ? drift : 0);
}

export function progressPercent(status, processed) {
	const total = Math.max(0, Number(status && status.total) || 0);
	if (total > 0) return Math.max(0, Math.min(100, (processed / total) * 100));
	return isTerminal(status) ? 100 : 0;
}

/** Everything the progress panel shows, computed once per tick. */
export function progressView(status, options = {}) {
	const now = options.now === undefined ? Date.now() : options.now;
	const since = options.since === undefined ? now : options.since;
	const processed = Math.max(0, Number(status && status.processed) || 0);
	const total = Math.max(0, Number(status && status.total) || 0);
	const remaining = Number(status && status.remaining);
	const left = Number.isFinite(remaining)
		? Math.max(0, remaining)
		: Math.max(0, total - processed);
	const elapsed = liveElapsed(status, since, now);
	const rate = elapsed > 0 ? processed / elapsed : 0;
	const eta = left > 0 ? (rate > 0 ? left / rate : null) : 0;
	const percent = progressPercent(status, processed);
	const state = stateOf(status);
	return {
		state,
		requestState: stateWithRequest(status),
		label: stateLabel(state),
		tone: stateTone(state),
		processed,
		total,
		remaining: left,
		percent,
		elapsed,
		eta,
		rate,
		created: Math.max(0, Number(status && status.created) || 0),
		updated: Math.max(0, Number(status && status.updated) || 0),
		failed: Math.max(0, Number(status && status.failed) || 0),
		percentText: formatPercent(percent),
		countsText: `${formatCount(processed)} / ${formatCount(total)}`,
		elapsedText: formatClock(elapsed),
		elapsedLongText: formatDuration(elapsed),
		etaText: eta === null ? "—" : formatClock(eta),
		rateText: formatRate(rate),
		createdText: formatCount(status && status.created),
		updatedText: formatCount(status && status.updated),
		failedText: formatCount(status && status.failed),
		stale: Boolean(status && status.is_stale),
		dryRun: Boolean(status && status.dry_run),
		importType: (status && status.import_type) || "insert",
		retryableFailures: Math.max(0, Number(status && status.retryable_failures) || 0),
		retryOf: (status && status.retry_of) || "",
		rowFilterCount: Math.max(0, Number(status && status.row_filter_count) || 0),
		targetRate: Math.max(0, Number(status && status.target_rows_per_second) || 0),
		workerLanes: Math.max(1, Number(status && status.worker_lanes) || 1),
		autoLanes: !status || status.auto_lanes !== false,
		unfinishedRows: Math.max(0, Number(status && status.unfinished_rows) || 0),
		unfinishedSlices: Math.max(0, Number(status && status.unfinished_slices) || 0),
		handovers: Math.max(0, Number(status && status.handovers) || 0),
		budgetText: budgetLine(status),
		error: (status && status.error) || "",
	};
}

/** Which buttons make sense for the state the server reported. */
export function controlsFor(status) {
	const state = stateOf(status);
	const active = isActive(status);
	return {
		pause: active && !status.pause_requested && !status.cancel_requested,
		resume: (state === "paused" || state === "failed") && !status.pause_requested,
		cancel: active || state === "paused" || state === "failed",
		// A cancelled job still keeps its failed rows, so they can be retried too.
		retry: !active && Math.max(0, Number(status && status.retryable_failures) || 0) > 0,
		pacing: active || state === "paused",
		// A running job cannot grow threads it was not started with: pause first.
		lanes: state === "paused" || state === "failed",
	};
}

/** Keep polling while there is something to watch, including a pending request. */
export function shouldPoll(status) {
	if (!status) return false;
	if (isActive(status)) return true;
	return false;
}

/** A running job that stopped reporting is worth flagging, not hiding. */
export function staleNotice(status) {
	if (!status) return "";
	const lines = [];
	if (status.is_stale) {
		lines.push(
			__(
				"The worker has not reported for a while. Its last known progress is shown; pause or resume if it does not continue."
			)
		);
	}
	const unfinished = Math.max(0, Number(status.unfinished_rows) || 0);
	if (unfinished && !isActive(status)) {
		// A job that stopped early says what it left behind, which is the number that decides
		// whether resuming it is worth it.
		lines.push(
			__(
				"{0} rows were not reached by the slices this job did not finish. Resuming continues from them."
			).replace("{0}", formatCount(unfinished))
		);
	}
	const handovers = Math.max(0, Number(status.handovers) || 0);
	if (handovers) {
		lines.push(
			__(
				"This job handed over to a fresh worker {0} time(s) so that a worker's own time limit never ends the import."
			).replace("{0}", String(handovers))
		);
	}
	return lines.join(" ");
}

/** "a 14 h budget · hands over at 13:55", or nothing when the server did not say. */
export function budgetLine(status) {
	const budget = Math.max(0, Number(status && status.budget_seconds) || 0);
	if (!budget) return "";
	const text = __("This worker may run for {0}").replace("{0}", formatDuration(budget));
	const deadline = Number(status && status.deadline_at) || 0;
	if (!deadline) return text;
	const handover = new Date(deadline * 1000);
	const hours = String(handover.getHours()).padStart(2, "0");
	const minutes = String(handover.getMinutes()).padStart(2, "0");
	return `${text} · ${__("hands over at {0}").replace("{0}", `${hours}:${minutes}`)}`;
}

export function failureRows(status, limit = 200, reason = "") {
	const rows = (status && status.failures) || [];
	return rows
		.filter((row) => !reason || String(row.error || "") === reason)
		.slice(0, limit)
		.map((row) => ({
			rowId: row.row_id === null || row.row_id === undefined ? "" : String(row.row_id),
			entryName: row.entry_name || "",
			sourceRecord: row.source_record_id || "",
			error: row.error || "",
		}));
}

/** A long validation message, shortened for a chip; the full text stays in the tooltip. */
export function shortenReason(reason, max = 64) {
	const text = String(reason || "").trim();
	if (text.length <= max) return text;
	return `${text.slice(0, max - 1).trimEnd()}…`;
}

/**
 * How often each failure reason occurred, most common first.
 *
 * The server counts every failed row, so a run with 69 identical messages reads as one
 * line here even when only the first 200 rows are listed below.
 */
export function failureReasons(status, limit = 6) {
	return ((status && status.failure_reasons) || [])
		.map((entry) => {
			const short = shortenReason(entry && entry.reason);
			return {
				reason: String((entry && entry.reason) || ""),
				count: Math.max(0, Number(entry && entry.count) || 0),
				short,
				label: `${formatCount(entry && entry.count)} × ${short}`,
			};
		})
		.slice(0, limit);
}

function csvCell(value) {
	const text = value === null || value === undefined ? "" : String(value);
	return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

/** The retained failed rows as CSV, so the operator can work through them offline. */
export function failuresCsv(status) {
	const rows = (status && status.failures) || [];
	const columns = [
		"row_id",
		"entry",
		"source_record_id",
		"source_path",
		"source_line",
		"reason",
	];
	const lines = [columns.join(",")];
	for (const row of rows) {
		lines.push(
			[
				row.row_id,
				row.entry_name,
				row.source_record_id,
				row.source_path,
				row.source_line,
				row.error,
			]
				.map(csvCell)
				.join(",")
		);
	}
	return lines.join("\r\n");
}

export function failuresFileName(status) {
	const jobId = String((status && status.job_id) || "job").slice(0, 8);
	return `datavault-import-${jobId}-failures.csv`;
}

/**
 * One line describing the artifact the organizer wrote, so a wrong path or a
 * truncated file is visible before an import starts.
 */
export function artifactLine(summary) {
	if (!summary) return "";
	const parts = [`${formatCount(summary.rows)} ${__("rows")}`];
	const skipped = Math.max(0, Number(summary.skipped && summary.skipped.total) || 0);
	if (skipped) parts.push(`${formatCount(skipped)} ${__("skipped")}`);
	const format = String(summary.format || "");
	if (format) parts.push(format);
	return parts.join(" · ");
}

/** Why the organizer could not turn some records into rows, most common first. */
export function skippedReasons(summary, limit = 3) {
	const reasons = (summary && summary.skipped && summary.skipped.reasons) || {};
	return Object.entries(reasons)
		.filter(([, count]) => Number(count) > 0)
		.sort((left, right) => Number(right[1]) - Number(left[1]))
		.slice(0, limit)
		.map(([reason, count]) => `${formatCount(count)} ${reason}`);
}

export const MAX_LANES = 16;

/** The lane count to show for a job, and whether it was measured or asked for. */
export function laneSetting(status) {
	const lanes = Math.max(0, Number(status && status.worker_lanes) || 0);
	const auto = !status || status.auto_lanes !== false;
	const count = lanes || 1;
	return {
		lanes: count,
		auto,
		text: auto
			? __("{0} lanes, measured").replace("{0}", String(count))
			: __("{0} lanes, chosen").replace("{0}", String(count)),
	};
}

/** What the server has: cores, memory, and free database connections, in one line. */
export function capacityLine(capacity) {
	if (!capacity) return "";
	const parts = [];
	const cores = Number(capacity.cpu_cores) || 0;
	if (cores) parts.push(__("{0} CPU cores").replace("{0}", formatCount(cores)));
	const memory = Number(capacity.memory_available_mb) || 0;
	if (memory) parts.push(__("{0} MB free").replace("{0}", formatCount(memory)));
	const database = capacity.database || {};
	const free = Number(database.free);
	if (Number.isFinite(free) && database.limit)
		parts.push(
			__("{0} of {1} connections free")
				.replace("{0}", formatCount(free))
				.replace("{1}", formatCount(database.limit))
		);
	return parts.join(" · ");
}

/** Why that many lanes, in the server's own words. */
export function capacityReasons(capacity, limit = 3) {
	const plan = (capacity && capacity.plan) || {};
	return (plan.reasons || []).filter(Boolean).slice(0, limit);
}

/**
 * One row per lane: how far its slice has come.
 *
 * A lane's percentage is measured against the rows it was given, which the server
 * counted when it cut the artifact, so four lanes on a gappy id space do not all read
 * 100% until they are actually done.
 */
export function laneViews(status) {
	const lanes = (status && status.lanes) || [];
	return lanes.map((lane) => {
		const processed = Math.max(0, Number(lane.processed) || 0);
		const rows = Math.max(0, Number(lane.rows) || 0);
		const done = lane.state === "done";
		const percent = rows > 0 ? Math.min(100, (processed / rows) * 100) : done ? 100 : 0;
		return {
			index: Number(lane.index) || 0,
			label: __("Lane {0}").replace("{0}", String((Number(lane.index) || 0) + 1)),
			state: lane.state || "pending",
			tone: done ? "success" : lane.state === "running" ? "accent" : "muted",
			rows,
			processed,
			failed: Math.max(0, Number(lane.failed) || 0),
			percent,
			percentText: formatPercent(percent),
			countsText: `${formatCount(processed)} / ${formatCount(rows)}`,
			lastRowId: Number(lane.last_row_id) || 0,
		};
	});
}

/** "4 lanes · 3 running · 1 done", or nothing when the job has a single lane. */
export function laneSummary(status) {
	const lanes = (status && status.lanes) || [];
	if (lanes.length < 2) return "";
	const running = lanes.filter((lane) => lane.state === "running").length;
	const done = lanes.filter((lane) => lane.state === "done").length;
	const parts = [__("{0} lanes").replace("{0}", String(lanes.length))];
	if (running) parts.push(__("{0} running").replace("{0}", String(running)));
	if (done) parts.push(__("{0} done").replace("{0}", String(done)));
	return parts.join(" · ");
}

/** A lane count typed by hand: 0 (or empty) means "measure the server for me". */
export function parseLanes(value, maxLanes = MAX_LANES) {
	const text = String(value === null || value === undefined ? "" : value).trim();
	if (!text) return 0;
	const lanes = Number(text);
	if (!Number.isFinite(lanes) || !Number.isInteger(lanes))
		throw new Error(__("Enter worker lanes as a whole number"));
	if (lanes < 0) throw new Error(__("Worker lanes cannot be negative"));
	if (lanes > maxLanes)
		throw new Error(
			__("Worker lanes cannot be more than {0}").replace("{0}", String(maxLanes))
		);
	return lanes;
}

export function pacingValue(status) {
	const rate = Math.max(0, Number(status && status.target_rows_per_second) || 0);
	return rate > 0 ? String(rate) : "";
}

export function parsePacing(value, maxRate = 10000) {
	const text = String(value === null || value === undefined ? "" : value).trim();
	if (!text) return 0;
	const rate = Number(text);
	if (!Number.isFinite(rate)) throw new Error(__("Enter rows per second as a number"));
	if (rate < 0) throw new Error(__("Rows per second cannot be negative"));
	if (rate > maxRate)
		throw new Error(
			__("Rows per second cannot be more than {0}").replace("{0}", formatCount(maxRate))
		);
	if (rate > 0 && rate < 0.01) throw new Error(__("Rows per second must be at least 0.01"));
	return rate;
}

export function formError(form) {
	if (!String((form && form.source_path) || "").trim())
		return __("Enter the server path of the .sqlite artifact");
	const pacing = String((form && form.rows_per_second) || "").trim();
	if (pacing) {
		try {
			parsePacing(pacing);
		} catch (error) {
			return error.message;
		}
	}
	const batchSize = Number((form && form.batch_size) || 0);
	if (batchSize && (batchSize < 1 || batchSize > 5000))
		return __("Batch size must be between 1 and 5000");
	try {
		parseLanes((form && form.worker_lanes) || "");
	} catch (error) {
		return error.message;
	}
	return "";
}
