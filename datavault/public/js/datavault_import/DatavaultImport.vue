<script setup>
import { computed, onBeforeUnmount, onMounted, reactive } from "vue";

import {
	artifactLine,
	capacityLine,
	capacityReasons,
	controlsFor,
	failureReasons,
	failureRows,
	failuresCsv,
	failuresFileName,
	formatCount,
	formError,
	isActive,
	laneSetting,
	laneSummary,
	laneViews,
	MAX_LANES,
	pacingValue,
	parseLanes,
	parsePacing,
	progressView,
	skippedReasons,
	staleNotice,
	stateTone,
} from "./progress_model.js";
import {
	actionFor,
	artifactCaption,
	artifactReason,
	canForget,
	canImport,
	folderLine,
	folderNotice,
	formatBytes,
	hasBusyRows,
	importableRows,
	importAllLabel,
	isBusy,
	lockConflictHint,
	outdatedServerHint,
	queueRetryDelay,
	scanNote,
	timeoutHint,
	missingNote,
	sectionViews,
	stateLabel,
	stateTone as queueTone,
	summaryText,
} from "./discovery_model.js";

const emit = defineEmits(["ready"]);
const POLL_MS = 1200;
const CLOCK_MS = 250;
const MAX_PACING = 10000;
const IMPORT_TYPES = [
	{ value: "upsert", label: "Upsert (insert, or update an entry that matches)" },
	{ value: "insert", label: "Insert only (refuse an entry that already exists)" },
	{ value: "update", label: "Update only (change an existing entry)" },
];

const __ = (text, args = []) => {
	const translate = typeof window !== "undefined" && window.__ ? window.__(text) : text;
	return args.reduce((message, value, index) => message.replace(`{${index}}`, value), translate);
};

const state = reactive({
	loading: true,
	error: "",
	notice: "",
	polling: false,
	busy: "",
	jobs: [],
	selected: "",
	status: null,
	// When the shown snapshot arrived: the clock counts on from here between polls.
	fetchedAt: 0,
	now: Date.now(),
	pacingDraft: "",
	pacingFor: "",
	pacingServerValue: "",
	// What the organizer wrote: rows, its audit summary, and the records it skipped.
	artifact: null,
	artifactPath: "",
	// A failure reason the table is narrowed to, empty for all of them.
	reasonFilter: "",
	// What this server reported it can carry, and the lanes chosen for a paused job.
	capacity: null,
	capacityError: "",
	lanesDraft: "",
	// The import folder: what it holds, what has already been imported, what has gone away.
	queue: null,
	queueError: "",
	// The row whose "Forget" button is waiting for a second click.
	forgetFor: "",
	// How many folder requests failed in a row, and when the panel may ask again.
	queueFailures: 0,
	queueRetryAt: 0,
	form: {
		source_path: "",
		import_type: "upsert",
		batch_size: 500,
		rows_per_second: "",
		worker_lanes: "",
		dry_run: false,
	},
});

const source = computed(() => {
	const value = state.status && state.status.source_path;
	if (!value) return "";
	const parts = String(value).split("/");
	return parts[parts.length - 1] || value;
});
const view = computed(() =>
	progressView(state.status || {}, { now: state.now, since: state.fetchedAt })
);
const controls = computed(() => controlsFor(state.status || {}));
const reasons = computed(() => failureReasons(state.status));
const failures = computed(() => failureRows(state.status, 200, state.reasonFilter));
const retainedFailures = computed(() => (state.status?.failures || []).length);
const lanes = computed(() => laneViews(state.status));
const lanesLine = computed(() => laneSummary(state.status));
const lanesChosen = computed(() => (state.status ? laneSetting(state.status).text : ""));
const capacityText = computed(() => capacityLine(state.capacity));
const capacityNotes = computed(() => capacityReasons(state.capacity));
const lanePlaceholder = computed(() => {
	const plan = state.capacity && state.capacity.plan;
	return plan ? __("Auto ({0})", [String(plan.lanes)]) : __("Auto");
});
const warning = computed(() => staleNotice(state.status));
// A description belongs to the path it was read from, so editing the path hides it.
const artifactSummary = computed(() =>
	state.artifact && state.artifactPath === state.form.source_path.trim() ? state.artifact : null
);
const pendingRequest = computed(() => {
	const status = state.status;
	if (!status) return "";
	if (status.cancel_requested) return __("Cancelling after the rows in flight are saved…");
	if (status.pause_requested) return __("Pausing after the rows in flight are saved…");
	return "";
});

function call(method, args = {}) {
	return new Promise((resolve, reject) => {
		frappe.call({
			method,
			type: "POST",
			args,
			callback: (response) => resolve(response.message),
			error: reject,
		});
	});
}

function plain(text) {
	return String(text === null || text === undefined ? "" : text)
		.replace(/<[^>]*>/g, "")
		.trim();
}

function messageFrom(error) {
	if (!error) return __("The request failed");
	const messages = error._server_messages;
	if (typeof messages === "string") {
		try {
			const parsed = JSON.parse(messages);
			const first = parsed.length ? JSON.parse(parsed[0]) : null;
			if (first && first.message) return plain(first.message);
		} catch (ignored) {
			// Fall through to the plain error message below.
		}
	}
	return plain(error.message) || __("The request failed");
}

function syncPacingDraft(snapshot) {
	if (!snapshot) return;
	const value = pacingValue(snapshot);
	const changedJob = state.pacingFor !== snapshot.job_id;
	// An untouched draft follows the server; an edited one is left alone.
	if (changedJob || state.pacingDraft === state.pacingServerValue) state.pacingDraft = value;
	state.pacingFor = snapshot.job_id;
	state.pacingServerValue = value;
}

function applyStatus(snapshot) {
	if (!snapshot || !snapshot.job_id) return;
	if (snapshot.job_id !== state.status?.job_id) state.reasonFilter = "";
	state.selected = snapshot.job_id;
	state.status = snapshot;
	state.fetchedAt = Date.now();
	syncPacingDraft(snapshot);
	state.lanesDraft = String(snapshot.worker_lanes || "");
	state.jobs = [snapshot, ...state.jobs.filter((job) => job.job_id !== snapshot.job_id)];
}

async function loadJobs() {
	const jobs = await call("datavault.db_import.list_database_import_jobs");
	state.jobs = Array.isArray(jobs) ? jobs : [];
	if (!state.selected && state.jobs.length) selectJob(state.jobs[0].job_id, state.jobs[0]);
}

function selectJob(jobId, snapshot) {
	state.selected = jobId;
	state.error = "";
	state.notice = "";
	state.status = snapshot || null;
	state.fetchedAt = Date.now();
	state.pacingFor = "";
	state.pacingDraft = "";
	state.pacingServerValue = "";
	state.lanesDraft = String((snapshot && snapshot.worker_lanes) || "");
	syncPacingDraft(snapshot || null);
	if (!snapshot) refreshStatus().catch((error) => (state.error = messageFrom(error)));
}

async function refreshStatus() {
	if (!state.selected) return;
	const snapshot = await call("datavault.db_import.get_database_import_status", {
		job_id: state.selected,
	});
	applyStatus(snapshot);
}

const discovery = computed(() => sectionViews(state.queue));
const importable = computed(() => importableRows(state.queue));
const importAll = computed(() => importAllLabel(importable.value.length));
const queueSummary = computed(() => summaryText(state.queue && state.queue.counts));
const queueFolder = computed(() => folderLine(state.queue));
const queueNotice = computed(() => folderNotice(state.queue));
const queueScanNote = computed(() => scanNote(state.queue));
const queueBusy = computed(() => hasBusyRows(state.queue));

async function refreshQueue(silent = false) {
	if (!silent) state.busy = "queue";
	state.queueError = "";
	try {
		// A silent poll reads the ledger the worker is writing; only an explicit scan re-reads the
		// folder, so watching an import does not rescan the disk every second.
		state.queue = await call("datavault.api.import_queue.artifact_queue", {
			refresh: silent ? 0 : 1,
		});
		state.queueFailures = 0;
		state.queueRetryAt = 0;
	} catch (error) {
		state.queueFailures += 1;
		state.queueRetryAt = Date.now() + queueRetryDelay(state.queueFailures);
		state.queueError = failureHint(error);
	} finally {
		if (!silent && state.busy === "queue") state.busy = "";
		state.loading = false;
	}
}

async function queueImport(names, label) {
	if (!names.length) return;
	state.busy = "queue-import";
	state.error = "";
	state.notice = "";
	try {
		await call("datavault.api.import_queue.import_artifacts", {
			names: JSON.stringify(names),
			import_type: state.form.import_type,
			batch_size: Number(state.form.batch_size) || 500,
			background: 1,
		});
		state.notice = label;
		await refreshQueue(true);
		await loadJobs();
	} catch (error) {
		state.error = messageFrom(error);
	} finally {
		if (state.busy === "queue-import") state.busy = "";
	}
}

function importDetected() {
	const names = importable.value.map((row) => row.name);
	return queueImport(
		names,
		__("Import of {0} started; the files stay listed as imported once they are done.", [
			names.length,
		])
	);
}

function importRow(row) {
	return queueImport([row.name], __("Import of {0} started.", [row.file_name]));
}

function askForget(row) {
	state.forgetFor = state.forgetFor === row.name ? "" : row.name;
}

async function forgetRow(row) {
	state.forgetFor = "";
	state.busy = `forget:${row.name}`;
	try {
		await call("datavault.api.import_queue.forget_artifact", { name: row.name });
		state.notice = __("Forget {0}: the next scan offers it again.", [row.file_name]);
		await refreshQueue(true);
	} catch (error) {
		state.error = messageFrom(error);
	} finally {
		if (state.busy === `forget:${row.name}`) state.busy = "";
	}
}

// The two failures worth naming: a server that does not have this page's endpoints, and a scan the
// gateway gave up on. Anything else is shown as it came.
function failureHint(error) {
	const message = messageFrom(error);
	const status = Number((error && (error.status || (error.xhr && error.xhr.status))) || 0);
	return (
		timeoutHint(message, status) ||
		lockConflictHint(message) ||
		outdatedServerHint(message) ||
		message
	);
}

// Fill the manual form from a detected file, for the cases the folder import does not cover
// (a dry run before committing, a different batch size).
function useInForm(row) {
	state.form.source_path =
		(state.queue && state.queue.folder ? `${state.queue.folder}/` : "") + row.file_name;
	state.notice = __("The form now points at {0}.", [row.file_name]);
}

async function refreshAll() {
	state.busy = "refresh";
	state.error = "";
	try {
		await loadJobs();
		await refreshQueue();
		if (state.selected) await refreshStatus();
	} catch (error) {
		state.error = messageFrom(error);
	} finally {
		state.busy = "";
		state.loading = false;
	}
}

async function startImport() {
	const problem = formError(state.form);
	if (problem) {
		state.error = problem;
		return;
	}
	let pace = 0;
	try {
		pace = parsePacing(state.form.rows_per_second, MAX_PACING);
	} catch (error) {
		state.error = error.message;
		return;
	}
	state.busy = "start";
	state.error = "";
	state.notice = "";
	state.artifact = null;
	state.artifactPath = "";
	try {
		const snapshot = await call("datavault.db_import.import_database_api", {
			source_path: state.form.source_path.trim(),
			import_type: state.form.import_type,
			batch_size: Number(state.form.batch_size) || 500,
			rows_per_second: pace,
			worker_lanes: parseLanes(state.form.worker_lanes || ""),
			dry_run: state.form.dry_run ? 1 : 0,
			background: 1,
		});
		applyStatus(snapshot);
		state.notice = state.form.dry_run
			? __("Dry run started; nothing will be written.")
			: __("Import started.");
	} catch (error) {
		state.error = messageFrom(error);
	} finally {
		state.busy = "";
		state.loading = false;
	}
}

async function checkArtifact() {
	const path = state.form.source_path.trim();
	if (!path) {
		state.error = __("Enter the server path of the .sqlite artifact");
		return;
	}
	state.busy = "check";
	state.error = "";
	state.notice = "";
	state.artifact = null;
	state.artifactPath = "";
	try {
		state.artifact = await call("datavault.db_import.inspect_database_api", {
			source_path: path,
			import_type: state.form.import_type,
			limit: 50,
		});
		state.artifactPath = path;
	} catch (error) {
		state.error = messageFrom(error);
	} finally {
		state.busy = "";
	}
}

async function jobAction(busy, method, extra = {}) {
	if (!state.selected) return;
	state.busy = busy;
	state.error = "";
	state.notice = "";
	try {
		const snapshot = await call(method, { job_id: state.selected, ...extra });
		if (snapshot && snapshot.job_id) applyStatus(snapshot);
		await loadJobs();
	} catch (error) {
		state.error = messageFrom(error);
	} finally {
		state.busy = "";
	}
}

function pauseJob() {
	return jobAction("pause", "datavault.db_import.pause_database_import");
}

function resumeJob() {
	return jobAction("resume", "datavault.db_import.resume_database_import", { background: 1 });
}

function cancelJob() {
	return jobAction("cancel", "datavault.db_import.cancel_database_import");
}

function retryJob() {
	return jobAction("retry", "datavault.db_import.retry_failed_database_import", {
		background: 1,
	});
}

async function applyPacing() {
	let rate = 0;
	try {
		rate = parsePacing(state.pacingDraft, MAX_PACING);
	} catch (error) {
		state.error = error.message;
		return;
	}
	const jobId = state.selected;
	await jobAction("pacing", "datavault.db_import.set_database_import_pacing", {
		rows_per_second: rate,
	});
	if (state.selected === jobId && !state.error)
		state.notice = rate
			? __("Pacing set to {0} rows per second.", [formatCount(rate)])
			: __("Pacing cleared; the import runs as fast as it can.");
}

async function refreshCapacity() {
	state.busy = "capacity";
	state.capacityError = "";
	try {
		let requested = 0;
		try {
			requested = parseLanes(state.form.worker_lanes || "");
		} catch (ignored) {
			requested = 0;
		}
		state.capacity = await call("datavault.db_import.get_database_import_capacity", {
			worker_lanes: requested,
		});
	} catch (error) {
		// A page built from a newer app than the running worker answers 417 here — the worker
		// still holds the module it imported before the update — so say what fixes it.
		const message = messageFrom(error);
		state.capacityError = outdatedServerHint(message) || message;
	} finally {
		if (state.busy === "capacity") state.busy = "";
	}
}

async function applyLanes() {
	if (!state.selected) return;
	let lanes = 0;
	try {
		lanes = parseLanes(state.lanesDraft || "");
	} catch (error) {
		state.error = error.message;
		return;
	}
	state.busy = "lanes";
	state.error = "";
	state.notice = "";
	try {
		const snapshot = await call("datavault.db_import.set_database_import_lanes", {
			job_id: state.selected,
			worker_lanes: lanes,
		});
		if (snapshot && snapshot.job_id) applyStatus(snapshot);
		state.notice = lanes
			? __("This import will run {0} lanes when it resumes.", [String(lanes)])
			: __("This import will measure the server again when it resumes.");
	} catch (error) {
		state.error = messageFrom(error);
	} finally {
		state.busy = "";
	}
}

function toggleReason(reason) {
	state.reasonFilter = state.reasonFilter === reason ? "" : reason;
}

function downloadFailures() {
	const csv = failuresCsv(state.status);
	if (!csv) return;
	const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
	const url = URL.createObjectURL(blob);
	const link = document.createElement("a");
	link.href = url;
	link.download = failuresFileName(state.status);
	document.body.appendChild(link);
	link.click();
	document.body.removeChild(link);
	URL.revokeObjectURL(url);
	state.notice = __("Downloaded the listed failed rows.");
}

function rowView(job) {
	return progressView(job, { now: state.now, since: state.now });
}

function shortId(jobId) {
	return String(jobId || "").slice(0, 8);
}

function fileName(path) {
	const parts = String(path || "").split("/");
	return parts[parts.length - 1] || String(path || "");
}

let clockTimer = null;
let pollTimer = null;
let ticks = 0;

async function pollTick() {
	state.now = Date.now();
	if (state.polling) return;
	ticks += 1;
	const watching = state.selected && isActive(state.status);
	if (watching) {
		state.polling = true;
		try {
			await refreshStatus();
		} catch (error) {
			// Keep the last known numbers; the stale notice covers a silent worker.
		} finally {
			state.polling = false;
		}
	} else if (ticks % 4 === 0) {
		try {
			await Promise.all([loadJobs(), refreshQueue(true)]);
		} catch (error) {
			// A failed poll keeps the last known list on screen.
		}
	}
	// The folder changes by itself when a queued import finishes, so watch it closely while one
	// is running: that is when the operator is waiting for the row to turn into "Imported".
	if (queueBusy.value && Date.now() >= state.queueRetryAt) {
		try {
			await refreshQueue(true);
		} catch (error) {
			// As above: the previous list stays until the next tick.
		}
	}
}

onMounted(async () => {
	clockTimer = setInterval(() => {
		state.now = Date.now();
	}, CLOCK_MS);
	pollTimer = setInterval(pollTick, POLL_MS);
	await Promise.all([refreshAll(), refreshCapacity()]);
	emit("ready");
});

onBeforeUnmount(() => {
	if (clockTimer) clearInterval(clockTimer);
	if (pollTimer) clearInterval(pollTimer);
	clockTimer = null;
	pollTimer = null;
});
</script>

<template>
	<div class="dvi">
		<header class="dvi-hero">
			<div>
				<div class="dvi-eyebrow">{{ __("Datavault") }}</div>
				<h1>{{ __("Database import") }}</h1>
				<p>
					{{
						__(
							"Bulk import the .sqlite artifact from the organizer CLI. Progress, elapsed time, speed and time left update while it runs, and a pause stops after the rows in flight are saved."
						)
					}}
				</p>
			</div>
			<div class="dvi-actions">
				<button
					class="dvi-button is-quiet"
					type="button"
					:disabled="state.busy === 'refresh'"
					@click="refreshAll"
				>
					{{ state.busy === "refresh" ? __("Refreshing…") : __("Refresh") }}
				</button>
			</div>
		</header>

		<div v-if="state.error" class="dvi-alert is-error" role="alert">
			<span>{{ state.error }}</span>
			<button type="button" class="dvi-dismiss" @click="state.error = ''">×</button>
		</div>
		<div v-if="state.notice" class="dvi-alert is-notice">
			<span>{{ state.notice }}</span>
			<button type="button" class="dvi-dismiss" @click="state.notice = ''">×</button>
		</div>

		<section class="dvi-panel dvi-discovery">
			<div class="dvi-panel-head">
				<div>
					<h2>{{ __("Databases in the import folder") }}</h2>
					<p class="dvi-muted">
						{{ queueFolder }}
						<span v-if="queueSummary">— {{ queueSummary }}</span>
					</p>
				</div>
				<div class="dvi-actions">
					<button
						class="dvi-button is-quiet"
						type="button"
						:disabled="state.busy === 'queue'"
						@click="refreshQueue()"
					>
						{{ state.busy === "queue" ? __("Scanning…") : __("Scan now") }}
					</button>
					<button
						class="dvi-button"
						type="button"
						:disabled="!importable.length || state.busy === 'queue-import'"
						@click="importDetected"
					>
						{{ importAll }}
					</button>
				</div>
			</div>

			<p class="dvi-muted">
				{{
					__(
						"Every database in this folder is listed here once. An import is remembered against the file, so a file that is renamed, copied, or moved back is not imported twice, and a file deleted after its import stays on record."
					)
				}}
			</p>

			<p v-if="queueScanNote" class="dvi-muted">{{ queueScanNote }}</p>

			<div v-if="queueNotice" class="dvi-alert is-warning">
				<span>{{ queueNotice }}</span>
			</div>
			<div v-if="state.queueError" class="dvi-alert is-error">
				<span>{{ state.queueError }}</span>
				<button type="button" class="dvi-dismiss" @click="state.queueError = ''">×</button>
			</div>

			<div v-for="section in discovery" :key="section.key" class="dvi-discovery-group">
				<h3 class="dvi-discovery-title">
					{{ section.title }}
					<span class="dvi-badge">{{ section.rows.length }}</span>
				</h3>
				<p v-if="!section.rows.length" class="dvi-muted">{{ section.empty }}</p>
				<ul v-else class="dvi-artifacts">
					<li v-for="row in section.rows" :key="row.name" class="dvi-artifact">
						<div class="dvi-artifact-text">
							<span class="dvi-artifact-name">{{ row.file_name }}</span>
							<span class="dvi-badge" :class="`tone-${queueTone(row)}`">{{
								stateLabel(row)
							}}</span>
						</div>
						<p v-if="artifactCaption(row)" class="dvi-muted">
							{{ artifactCaption(row) }}
						</p>
						<p v-if="missingNote(row)" class="dvi-muted">{{ missingNote(row) }}</p>
						<p v-if="artifactReason(row)" class="dvi-muted">
							{{ artifactReason(row) }}
						</p>
						<div class="dvi-actions">
							<button
								v-if="canImport(row)"
								class="dvi-button"
								type="button"
								:disabled="state.busy === 'queue-import'"
								@click="importRow(row)"
							>
								{{ actionFor(row).label }}
							</button>
							<button
								class="dvi-button is-quiet"
								type="button"
								@click="useInForm(row)"
							>
								{{ __("Use in the form") }}
							</button>
							<template v-if="canForget(row)">
								<button
									v-if="state.forgetFor === row.name"
									class="dvi-button is-quiet is-danger"
									type="button"
									:disabled="state.busy === `forget:${row.name}`"
									@click="forgetRow(row)"
								>
									{{ __("Forget it") }}
								</button>
								<button
									v-else
									class="dvi-button is-quiet"
									type="button"
									@click="askForget(row)"
								>
									{{ __("Forget") }}
								</button>
							</template>
						</div>
						<p v-if="state.forgetFor === row.name" class="dvi-muted">
							{{
								__(
									"Forgetting removes the record only; the database is not touched, and the file becomes importable again."
								)
							}}
						</p>
					</li>
				</ul>
			</div>
		</section>

		<div class="dvi-grid">
			<section class="dvi-panel">
				<div class="dvi-panel-head">
					<h2>{{ __("Start an import") }}</h2>
				</div>
				<p class="dvi-muted">
					{{
						__(
							"Put the artifact on the server first. The path is resolved there, so it is not uploaded through the browser."
						)
					}}
				</p>
				<label class="dvi-field">
					<span>{{ __("Artifact path on the server") }}</span>
					<input
						v-model="state.form.source_path"
						class="dvi-input"
						type="text"
						spellcheck="false"
						:placeholder="'/home/frappe/artifacts/datavault.sqlite'"
					/>
				</label>
				<div class="dvi-check-artifact">
					<button
						class="dvi-button is-quiet"
						type="button"
						:disabled="state.busy === 'check'"
						@click="checkArtifact"
					>
						{{ state.busy === "check" ? __("Checking…") : __("Check artifact") }}
					</button>
					<span v-if="artifactSummary" class="dvi-muted">{{
						artifactLine(artifactSummary)
					}}</span>
				</div>
				<div v-if="artifactSummary" class="dvi-artifact-facts">
					<span
						v-for="reason in skippedReasons(artifactSummary)"
						:key="reason"
						class="dvi-badge is-dry"
					>
						{{ __("skipped: {0}", [reason]) }}
					</span>
					<span
						v-if="artifactSummary.preview && artifactSummary.preview.warnings"
						class="dvi-badge"
					>
						{{
							__("{0} preview warnings", [
								formatCount(artifactSummary.preview.warnings),
							])
						}}
					</span>
					<span
						v-if="!artifactSummary.skipped || !artifactSummary.skipped.total"
						class="dvi-badge"
					>
						{{ __("no skipped records") }}
					</span>
				</div>
				<label class="dvi-field">
					<span>{{ __("Import type") }}</span>
					<select v-model="state.form.import_type" class="dvi-select">
						<option v-for="type in IMPORT_TYPES" :key="type.value" :value="type.value">
							{{ __(type.label) }}
						</option>
					</select>
				</label>
				<div class="dvi-fields">
					<label class="dvi-field">
						<span>{{ __("Batch size") }}</span>
						<input
							v-model="state.form.batch_size"
							class="dvi-input"
							type="number"
							min="1"
							max="5000"
							step="100"
						/>
					</label>
					<label class="dvi-field">
						<span>{{ __("Rows per second (optional)") }}</span>
						<input
							v-model="state.form.rows_per_second"
							class="dvi-input"
							type="number"
							min="0.01"
							step="1"
							:placeholder="__('No limit')"
						/>
					</label>
					<label class="dvi-field">
						<span>{{ __("Worker lanes") }}</span>
						<input
							v-model="state.form.worker_lanes"
							class="dvi-input"
							type="number"
							min="0"
							:max="MAX_LANES"
							step="1"
							:placeholder="lanePlaceholder"
						/>
					</label>
				</div>
				<div class="dvi-capacity">
					<button
						class="dvi-button is-quiet"
						type="button"
						:disabled="state.busy === 'capacity'"
						@click="refreshCapacity"
					>
						{{ __("Measure this server") }}
					</button>
					<span v-if="capacityText" class="dvi-muted">{{ capacityText }}</span>
					<span v-else-if="state.capacityError" class="dvi-muted is-bad">{{
						state.capacityError
					}}</span>
					<span v-for="note in capacityNotes" :key="note" class="dvi-badge is-dry">{{
						note
					}}</span>
				</div>
				<p class="dvi-muted">
					{{
						__(
							"One lane is one thread with its own database connection and its own slice of the artifact. Leave it empty to let the server say how many it can carry."
						)
					}}
				</p>
				<label class="dvi-check">
					<input v-model="state.form.dry_run" type="checkbox" />
					<span>{{ __("Dry run: report every row without writing anything") }}</span>
				</label>
				<button
					class="dvi-button is-primary"
					type="button"
					:disabled="state.busy === 'start'"
					@click="startImport"
				>
					{{ state.busy === "start" ? __("Starting…") : __("Start import") }}
				</button>
			</section>

			<section class="dvi-panel">
				<div class="dvi-panel-head">
					<h2>{{ __("Progress") }}</h2>
					<span v-if="state.status" class="dvi-chip" :class="'tone-' + view.tone">
						{{ view.label }}
					</span>
				</div>

				<div v-if="!state.status" class="dvi-empty">
					<p v-if="state.loading">{{ __("Loading imports…") }}</p>
					<p v-else>
						{{ __("No import selected. Start one, or pick a recent import below.") }}
					</p>
				</div>

				<div v-else class="dvi-progress">
					<div class="dvi-meta">
						<span class="dvi-badge"
							>{{ __("Job") }} {{ shortId(state.status.job_id) }}</span
						>
						<span v-if="view.dryRun" class="dvi-badge is-dry">{{
							__("Dry run")
						}}</span>
						<span v-if="view.retryOf" class="dvi-badge">
							{{ __("Retry of") }} {{ shortId(view.retryOf) }}
						</span>
						<span v-if="view.rowFilterCount" class="dvi-badge">
							{{ __("Only {0} selected rows", [formatCount(view.rowFilterCount)]) }}
						</span>
						<span class="dvi-badge">{{ __(view.importType) }}</span>
						<span class="dvi-badge" :title="capacityText">{{ lanesChosen }}</span>
						<span v-if="lanesLine" class="dvi-badge">{{ lanesLine }}</span>
					</div>

					<div class="dvi-clocks">
						<div class="dvi-clock">
							<span class="dvi-clock-label">{{ __("Elapsed") }}</span>
							<span class="dvi-clock-value">{{ view.elapsedText }}</span>
							<span class="dvi-clock-hint">{{ view.elapsedLongText }}</span>
						</div>
						<div class="dvi-clock">
							<span class="dvi-clock-label">{{ __("Time left") }}</span>
							<span class="dvi-clock-value">{{ view.etaText }}</span>
							<span class="dvi-clock-hint">{{ __("estimate") }}</span>
						</div>
						<div class="dvi-clock">
							<span class="dvi-clock-label">{{ __("Speed") }}</span>
							<span class="dvi-clock-value">{{ view.rateText }}</span>
							<span class="dvi-clock-hint">{{ __("average") }}</span>
						</div>
					</div>

					<div
						class="dvi-bar"
						role="progressbar"
						:aria-valuenow="view.percent"
						aria-valuemin="0"
						aria-valuemax="100"
					>
						<div
							class="dvi-bar-fill"
							:class="'tone-' + view.tone"
							:style="{ width: view.percentText }"
						></div>
					</div>
					<div class="dvi-bar-line">
						<span
							><strong>{{ view.percentText }}</strong> {{ __("done") }}</span
						>
						<span class="dvi-muted">{{ view.countsText }} {{ __("rows") }}</span>
					</div>

					<div class="dvi-counters">
						<div class="dvi-counter">
							<span class="dvi-counter-value">{{ view.createdText }}</span>
							<span class="dvi-counter-label">{{ __("Created") }}</span>
						</div>
						<div class="dvi-counter">
							<span class="dvi-counter-value">{{ view.updatedText }}</span>
							<span class="dvi-counter-label">{{ __("Updated") }}</span>
						</div>
						<div class="dvi-counter">
							<span class="dvi-counter-value" :class="{ 'is-bad': view.failed }">{{
								view.failedText
							}}</span>
							<span class="dvi-counter-label">{{ __("Failed") }}</span>
						</div>
						<div class="dvi-counter">
							<span class="dvi-counter-value">{{
								formatCount(view.remaining)
							}}</span>
							<span class="dvi-counter-label">{{ __("Remaining") }}</span>
						</div>
					</div>

					<div v-if="lanes.length > 1" class="dvi-lanes">
						<div v-for="lane in lanes" :key="lane.index" class="dvi-lane">
							<span class="dvi-lane-name">{{ lane.label }}</span>
							<span class="dvi-lane-bar">
								<span
									class="dvi-lane-fill"
									:class="'tone-' + lane.tone"
									:style="{ width: lane.percentText }"
								></span>
							</span>
							<span class="dvi-lane-counts">{{ lane.countsText }}</span>
							<span v-if="lane.failed" class="dvi-lane-bad">
								{{ __("{0} failed", [formatCount(lane.failed)]) }}
							</span>
						</div>
					</div>

					<p v-if="pendingRequest" class="dvi-pending">{{ pendingRequest }}</p>
					<p v-if="warning" class="dvi-alert is-warning">{{ warning }}</p>
					<p v-if="view.budgetText" class="dvi-muted dvi-budget">
						{{ view.budgetText }}
					</p>
					<p v-if="view.error" class="dvi-alert is-error">{{ view.error }}</p>
					<p class="dvi-muted dvi-source" :title="state.status.source_path">
						{{ __("Source: {0}", [source]) }}
					</p>

					<div class="dvi-controls">
						<button
							v-if="controls.pause"
							class="dvi-button"
							type="button"
							:disabled="state.busy === 'pause'"
							@click="pauseJob"
						>
							{{ __("Pause") }}
						</button>
						<button
							v-if="controls.resume"
							class="dvi-button is-primary"
							type="button"
							:disabled="state.busy === 'resume'"
							@click="resumeJob"
						>
							{{ __("Resume") }}
						</button>
						<button
							v-if="controls.cancel"
							class="dvi-button is-quiet is-danger"
							type="button"
							:disabled="state.busy === 'cancel'"
							@click="cancelJob"
						>
							{{ __("Cancel") }}
						</button>
						<button
							v-if="controls.retry"
							class="dvi-button is-quiet"
							type="button"
							:disabled="state.busy === 'retry'"
							@click="retryJob"
						>
							{{
								__("Retry {0} failed rows", [formatCount(view.retryableFailures)])
							}}
						</button>
					</div>

					<div v-if="controls.lanes" class="dvi-pacing">
						<label class="dvi-field">
							<span>{{ __("Worker lanes on resume") }}</span>
							<input
								v-model="state.lanesDraft"
								class="dvi-input"
								type="number"
								min="0"
								:max="MAX_LANES"
								step="1"
								:placeholder="lanePlaceholder"
							/>
						</label>
						<button
							class="dvi-button is-quiet"
							type="button"
							:disabled="state.busy === 'lanes'"
							@click="applyLanes"
						>
							{{ __("Apply lanes") }}
						</button>
						<span class="dvi-muted">{{
							__(
								"Takes effect when the import resumes; empty measures the server again."
							)
						}}</span>
					</div>

					<div v-if="controls.pacing" class="dvi-pacing">
						<label class="dvi-field">
							<span>{{ __("Rows per second") }}</span>
							<input
								v-model="state.pacingDraft"
								class="dvi-input"
								type="number"
								min="0.01"
								step="1"
								:placeholder="__('No limit')"
							/>
						</label>
						<button
							class="dvi-button is-quiet"
							type="button"
							:disabled="state.busy === 'pacing'"
							@click="applyPacing"
						>
							{{ __("Apply pace") }}
						</button>
						<span class="dvi-muted">{{
							view.targetRate
								? __("Holding {0} rows per second", [formatCount(view.targetRate)])
								: __("Running as fast as it can")
						}}</span>
					</div>
				</div>
			</section>
		</div>

		<section class="dvi-panel">
			<div class="dvi-panel-head">
				<h2>{{ __("Recent imports") }}</h2>
				<span class="dvi-muted">{{ __("Your last 20, newest first") }}</span>
			</div>
			<ul v-if="state.jobs.length" class="dvi-jobs">
				<li v-for="job in state.jobs" :key="job.job_id">
					<button
						type="button"
						class="dvi-job"
						:class="{ 'is-selected': job.job_id === state.selected }"
						@click="selectJob(job.job_id, job)"
					>
						<span class="dvi-chip" :class="'tone-' + stateTone(job.state)">{{
							rowView(job).label
						}}</span>
						<span class="dvi-job-file">{{ fileName(job.source_path) }}</span>
						<span class="dvi-muted dvi-job-counts">
							{{ rowView(job).countsText }} · {{ rowView(job).percentText }}
						</span>
						<span class="dvi-job-bar">
							<span
								class="dvi-job-bar-fill"
								:class="'tone-' + rowView(job).tone"
								:style="{ width: rowView(job).percentText }"
							></span>
						</span>
						<span class="dvi-muted dvi-job-clock">{{ rowView(job).elapsedText }}</span>
					</button>
				</li>
			</ul>
			<p v-else class="dvi-empty">
				{{ __("Nothing yet. Imports you start appear here with their progress.") }}
			</p>
		</section>

		<section v-if="state.status && view.failed" class="dvi-panel">
			<div class="dvi-panel-head">
				<h2>{{ __("Failed rows") }}</h2>
				<span class="dvi-muted dvi-failure-count">
					{{
						__("{0} of {1} failed rows listed", [
							formatCount(retainedFailures),
							formatCount(view.failed),
						])
					}}
				</span>
				<button
					class="dvi-button is-quiet"
					type="button"
					:disabled="!retainedFailures"
					@click="downloadFailures"
				>
					{{ __("Download CSV") }}
				</button>
			</div>
			<div v-if="reasons.length" class="dvi-reasons">
				<button
					v-for="entry in reasons"
					:key="entry.reason"
					type="button"
					class="dvi-reason"
					:class="{ 'is-active': state.reasonFilter === entry.reason }"
					:title="entry.reason"
					@click="toggleReason(entry.reason)"
				>
					{{ entry.label }}
				</button>
				<button
					v-if="state.reasonFilter"
					type="button"
					class="dvi-reason is-clear"
					@click="state.reasonFilter = ''"
				>
					{{ __("Show all") }}
				</button>
			</div>
			<table v-if="failures.length" class="dvi-failures">
				<thead>
					<tr>
						<th>{{ __("Row") }}</th>
						<th>{{ __("Entry") }}</th>
						<th>{{ __("Source record") }}</th>
						<th>{{ __("Reason") }}</th>
					</tr>
				</thead>
				<tbody>
					<tr v-for="(row, index) in failures" :key="row.rowId + '-' + index">
						<td class="dvi-number">{{ row.rowId }}</td>
						<td>{{ row.entryName }}</td>
						<td class="dvi-muted">{{ row.sourceRecord }}</td>
						<td>{{ row.error }}</td>
					</tr>
				</tbody>
			</table>
			<p v-else class="dvi-empty">{{ __("No listed row matches this reason.") }}</p>
		</section>
	</div>
</template>

<style scoped>
.dvi {
	--dv-line: var(--border-color, #dce3ec);
	--dv-muted: var(--text-muted, #68788c);
	--dv-surface: var(--bg-color, #fff);
	--dv-subtle: var(--fg-color, #f5f7fa);
	--dv-ink: var(--text-color, #36414c);
	--dv-accent: var(--primary-color, #5e64ff);
	--dv-success: var(--green-600, #16803c);
	--dv-warning: var(--orange-600, #b45309);
	--dv-danger: var(--red-600, #c0362c);
	color: var(--dv-ink);
	font-size: 13px;
	padding: 4px;
}
.dvi * {
	box-sizing: border-box;
}
.dvi-hero {
	display: flex;
	justify-content: space-between;
	gap: 24px;
	align-items: center;
	padding: 22px 24px;
	margin-bottom: 16px;
	border: 1px solid var(--dv-line);
	border-radius: 8px;
	background: var(--dv-surface);
}
.dvi-hero h1 {
	margin: 5px 0 7px;
	color: var(--dv-ink);
	font-size: 25px;
	letter-spacing: -0.5px;
}
.dvi-hero p {
	margin: 0;
	max-width: 680px;
	color: var(--dv-muted);
	line-height: 1.55;
}
.dvi-eyebrow {
	color: var(--dv-muted);
	font-size: 10px;
	font-weight: 700;
	letter-spacing: 1.4px;
	text-transform: uppercase;
}
.dvi-actions {
	display: flex;
	gap: 8px;
	flex-wrap: wrap;
}
.dvi-discovery {
	margin-bottom: 16px;
}
.dvi-discovery-group + .dvi-discovery-group {
	margin-top: 14px;
}
.dvi-discovery-title {
	display: flex;
	align-items: center;
	gap: 8px;
	margin: 0 0 6px;
	color: var(--dv-ink);
	font-size: 12px;
	font-weight: 700;
	letter-spacing: 0.6px;
	text-transform: uppercase;
}
.dvi-artifacts {
	display: flex;
	flex-direction: column;
	gap: 8px;
	margin: 0;
	padding: 0;
	list-style: none;
}
.dvi-artifact {
	display: flex;
	flex-direction: column;
	gap: 4px;
	padding: 10px 12px;
	border: 1px solid var(--dv-line);
	border-radius: 8px;
	background: var(--dv-subtle);
}
.dvi-artifact p {
	margin: 0;
}
.dvi-artifact-text {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
}
.dvi-artifact-name {
	color: var(--dv-ink);
	font-size: 13px;
	font-weight: 700;
	word-break: break-all;
}
.dvi-badge.tone-success {
	border-color: var(--dv-success);
	color: var(--dv-success);
}
.dvi-badge.tone-warning {
	border-color: var(--dv-warning);
	color: var(--dv-warning);
}
.dvi-badge.tone-danger {
	border-color: var(--dv-danger);
	color: var(--dv-danger);
}
.dvi-grid {
	display: grid;
	grid-template-columns: minmax(280px, 380px) minmax(320px, 1fr);
	gap: 16px;
	margin-bottom: 16px;
}
@media (max-width: 900px) {
	.dvi-grid {
		grid-template-columns: 1fr;
	}
}
.dvi-panel {
	border: 1px solid var(--dv-line);
	border-radius: 8px;
	background: var(--dv-surface);
	padding: 18px 20px;
	margin-bottom: 16px;
}
.dvi-panel-head {
	display: flex;
	justify-content: space-between;
	align-items: baseline;
	gap: 12px;
	margin-bottom: 12px;
}
.dvi-panel-head h2 {
	margin: 0;
	font-size: 14px;
	font-weight: 700;
	letter-spacing: 0.2px;
}
.dvi-muted {
	color: var(--dv-muted);
}
.dvi-empty {
	margin: 0;
	padding: 18px 0;
	color: var(--dv-muted);
	text-align: center;
}
.dvi-field {
	display: flex;
	flex-direction: column;
	gap: 5px;
	margin-bottom: 12px;
}
.dvi-field > span {
	color: var(--dv-muted);
	font-size: 11px;
	font-weight: 600;
	letter-spacing: 0.3px;
	text-transform: uppercase;
}
.dvi-check-artifact {
	display: flex;
	align-items: center;
	gap: 10px;
	margin: -4px 0 12px;
	font-size: 11px;
}
.dvi-artifact-facts {
	display: flex;
	flex-wrap: wrap;
	gap: 6px;
	margin: -4px 0 12px;
}
.dvi-fields {
	display: grid;
	grid-template-columns: 1fr 1fr;
	gap: 12px;
}
.dvi-input,
.dvi-select {
	width: 100%;
	padding: 7px 10px;
	border: 1px solid var(--dv-line);
	border-radius: 6px;
	background: var(--dv-surface);
	color: var(--dv-ink);
	font-size: 13px;
}
.dvi-input:focus,
.dvi-select:focus {
	outline: none;
	border-color: var(--dv-accent);
	box-shadow: 0 0 0 2px rgba(94, 100, 255, 0.15);
}
.dvi-check {
	display: flex;
	align-items: flex-start;
	gap: 8px;
	margin: 4px 0 14px;
	color: var(--dv-muted);
	line-height: 1.45;
}
.dvi-check input {
	margin-top: 2px;
}
.dvi-button {
	padding: 7px 14px;
	border: 1px solid var(--dv-line);
	border-radius: 6px;
	background: var(--dv-surface);
	color: var(--dv-ink);
	font-size: 12px;
	font-weight: 600;
	cursor: pointer;
	transition: background 120ms ease, border-color 120ms ease;
}
.dvi-button:hover:not(:disabled) {
	border-color: var(--dv-accent);
}
.dvi-button:disabled {
	opacity: 0.55;
	cursor: progress;
}
.dvi-button.is-primary {
	border-color: var(--dv-accent);
	background: var(--dv-accent);
	color: #fff;
}
.dvi-button.is-quiet {
	background: var(--dv-subtle);
}
.dvi-button.is-danger {
	color: var(--dv-danger);
}
.dvi-button.is-quiet.is-danger:hover:not(:disabled) {
	border-color: var(--dv-danger);
}
.dvi-alert {
	display: flex;
	justify-content: space-between;
	align-items: flex-start;
	gap: 12px;
	padding: 10px 14px;
	margin-bottom: 12px;
	border: 1px solid var(--dv-line);
	border-inline-start-width: 3px;
	border-radius: 6px;
	line-height: 1.5;
	background: var(--dv-subtle);
}
.dvi-alert.is-error {
	border-inline-start-color: var(--dv-danger);
	color: var(--dv-danger);
}
.dvi-alert.is-notice {
	border-inline-start-color: var(--dv-accent);
}
.dvi-alert.is-warning {
	border-inline-start-color: var(--dv-warning);
	color: var(--dv-warning);
	margin-bottom: 8px;
}
.dvi-dismiss {
	border: none;
	background: none;
	color: inherit;
	font-size: 16px;
	line-height: 1;
	cursor: pointer;
	padding: 0 2px;
}
.dvi-pending {
	margin: 0 0 8px;
	color: var(--dv-warning);
	font-weight: 600;
}
.dvi-progress {
	display: flex;
	flex-direction: column;
	gap: 12px;
}
.dvi-meta {
	display: flex;
	flex-wrap: wrap;
	gap: 6px;
}
.dvi-badge {
	padding: 3px 8px;
	border: 1px solid var(--dv-line);
	border-radius: 999px;
	background: var(--dv-subtle);
	color: var(--dv-muted);
	font-size: 11px;
	font-weight: 600;
}
.dvi-badge.is-dry {
	border-color: var(--dv-warning);
	color: var(--dv-warning);
}
.dvi-chip {
	padding: 3px 9px;
	border: 1px solid var(--dv-line);
	border-radius: 999px;
	background: var(--dv-subtle);
	color: var(--dv-muted);
	font-size: 11px;
	font-weight: 700;
	letter-spacing: 0.2px;
	white-space: nowrap;
}
.dvi-chip.tone-accent,
.dvi-badge.tone-accent {
	border-color: var(--dv-accent);
	color: var(--dv-accent);
}
.dvi-chip.tone-success {
	border-color: var(--dv-success);
	color: var(--dv-success);
}
.dvi-chip.tone-warning {
	border-color: var(--dv-warning);
	color: var(--dv-warning);
}
.dvi-chip.tone-danger {
	border-color: var(--dv-danger);
	color: var(--dv-danger);
}
.dvi-clocks {
	display: grid;
	grid-template-columns: repeat(3, minmax(0, 1fr));
	gap: 10px;
}
.dvi-clock {
	display: flex;
	flex-direction: column;
	gap: 2px;
	padding: 10px 12px;
	border: 1px solid var(--dv-line);
	border-radius: 8px;
	background: var(--dv-subtle);
}
.dvi-clock-label {
	color: var(--dv-muted);
	font-size: 10px;
	font-weight: 700;
	letter-spacing: 0.8px;
	text-transform: uppercase;
}
.dvi-clock-value {
	color: var(--dv-ink);
	font-size: 24px;
	font-weight: 700;
	line-height: 1.15;
	font-variant-numeric: tabular-nums;
}
.dvi-clock-hint {
	color: var(--dv-muted);
	font-size: 10px;
}
.dvi-bar {
	height: 10px;
	border-radius: 999px;
	background: var(--dv-subtle);
	border: 1px solid var(--dv-line);
	overflow: hidden;
}
.dvi-bar-fill {
	height: 100%;
	background: var(--dv-accent);
	transition: width 300ms ease;
}
.dvi-bar-fill.tone-success {
	background: var(--dv-success);
}
.dvi-bar-fill.tone-warning {
	background: var(--dv-warning);
}
.dvi-bar-fill.tone-danger {
	background: var(--dv-danger);
}
.dvi-bar-fill.tone-muted {
	background: var(--dv-muted);
}
.dvi-bar-line {
	display: flex;
	justify-content: space-between;
	gap: 12px;
	font-size: 12px;
}
.dvi-counters {
	display: grid;
	grid-template-columns: repeat(4, minmax(0, 1fr));
	gap: 10px;
}
.dvi-counter {
	display: flex;
	flex-direction: column;
	padding: 8px 10px;
	border: 1px solid var(--dv-line);
	border-radius: 6px;
}
.dvi-counter-value {
	font-size: 17px;
	font-weight: 700;
	font-variant-numeric: tabular-nums;
}
.dvi-counter-value.is-bad {
	color: var(--dv-danger);
}
.dvi-counter-label {
	color: var(--dv-muted);
	font-size: 10px;
	font-weight: 600;
	letter-spacing: 0.5px;
	text-transform: uppercase;
}
.dvi-source {
	margin: 0;
	font-size: 11px;
	word-break: break-all;
}
.dvi-controls {
	display: flex;
	flex-wrap: wrap;
	gap: 8px;
}
.dvi-pacing {
	display: flex;
	align-items: flex-end;
	gap: 10px;
	padding-top: 10px;
	border-top: 1px solid var(--dv-line);
}
.dvi-pacing .dvi-field {
	margin-bottom: 0;
	min-width: 140px;
}
.dvi-pacing .dvi-muted {
	font-size: 11px;
	padding-bottom: 8px;
}
.dvi-jobs {
	list-style: none;
	margin: 0;
	padding: 0;
	display: flex;
	flex-direction: column;
	gap: 6px;
}
.dvi-job {
	display: grid;
	grid-template-columns: 120px minmax(120px, 1.4fr) 150px minmax(90px, 1fr) 60px;
	align-items: center;
	gap: 12px;
	width: 100%;
	padding: 9px 12px;
	border: 1px solid var(--dv-line);
	border-radius: 7px;
	background: var(--dv-surface);
	color: var(--dv-ink);
	text-align: start;
	cursor: pointer;
}
.dvi-job:hover {
	border-color: var(--dv-accent);
}
.dvi-job.is-selected {
	border-color: var(--dv-accent);
	box-shadow: 0 0 0 2px rgba(94, 100, 255, 0.12);
}
.dvi-job-file {
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
	font-weight: 600;
}
.dvi-job-counts,
.dvi-job-clock {
	font-size: 11px;
	font-variant-numeric: tabular-nums;
}
.dvi-job-bar {
	position: relative;
	display: block;
	height: 6px;
	border-radius: 999px;
	background: var(--dv-subtle);
	border: 1px solid var(--dv-line);
	overflow: hidden;
}
.dvi-job-bar-fill {
	display: block;
	height: 100%;
	background: var(--dv-accent);
}
.dvi-job-bar-fill.tone-success {
	background: var(--dv-success);
}
.dvi-job-bar-fill.tone-warning {
	background: var(--dv-warning);
}
.dvi-job-bar-fill.tone-danger {
	background: var(--dv-danger);
}
.dvi-job-bar-fill.tone-muted {
	background: var(--dv-muted);
}
.dvi-capacity {
	display: flex;
	flex-wrap: wrap;
	align-items: center;
	gap: 8px;
	margin: -2px 0 4px;
}
.dvi-lanes {
	display: flex;
	flex-direction: column;
	gap: 4px;
	margin: 4px 0 8px;
}
.dvi-lane {
	display: grid;
	grid-template-columns: 64px 1fr 110px auto;
	align-items: center;
	gap: 8px;
	font-size: 11px;
	color: var(--dv-muted);
}
.dvi-lane-name {
	font-weight: 600;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.dvi-lane-bar {
	position: relative;
	display: block;
	height: 6px;
	border-radius: 999px;
	background: var(--dv-subtle);
	overflow: hidden;
}
.dvi-lane-fill {
	display: block;
	height: 100%;
	border-radius: 999px;
	background: var(--dv-accent);
	transition: width 0.2s ease;
}
.dvi-lane-fill.tone-success {
	background: var(--dv-success, #2e7d32);
}
.dvi-lane-fill.tone-muted {
	background: var(--dv-muted);
}
.dvi-lane-counts {
	text-align: end;
	font-variant-numeric: tabular-nums;
}
.dvi-lane-bad {
	color: var(--dv-danger, #b3261e);
}
.dvi-failure-count {
	flex: 1;
}
.dvi-reasons {
	display: flex;
	flex-wrap: wrap;
	gap: 6px;
	margin: -4px 0 12px;
}
.dvi-reason {
	max-width: 100%;
	padding: 4px 10px;
	border: 1px solid var(--dv-line);
	border-radius: 999px;
	background: var(--dv-subtle);
	color: var(--dv-muted);
	font-size: 11px;
	font-weight: 600;
	text-align: start;
	cursor: pointer;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.dvi-reason:hover {
	border-color: var(--dv-accent);
}
.dvi-reason.is-active {
	border-color: var(--dv-accent);
	color: var(--dv-accent);
}
.dvi-reason.is-clear {
	border-style: dashed;
}
.dvi-failures {
	width: 100%;
	border-collapse: collapse;
	font-size: 12px;
}
.dvi-failures th,
.dvi-failures td {
	padding: 7px 10px;
	border-bottom: 1px solid var(--dv-line);
	text-align: start;
	vertical-align: top;
}
.dvi-failures th {
	color: var(--dv-muted);
	font-size: 10px;
	font-weight: 700;
	letter-spacing: 0.6px;
	text-transform: uppercase;
}
.dvi-number {
	font-variant-numeric: tabular-nums;
	color: var(--dv-muted);
}
</style>
