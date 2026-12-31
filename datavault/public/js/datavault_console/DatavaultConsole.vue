<script setup>
import { computed, onMounted, reactive } from "vue";

import {
	defaultSortArgument,
	maximumTypeCount as modelMaximumTypeCount,
	resultLabel as modelResultLabel,
	typeCounts as modelTypeCounts,
} from "./console_model.js";

const emit = defineEmits(["ready"]);
const state = reactive({
	metadata: null,
	rows: [],
	total: 0,
	loading: true,
	error: "",
	query: "",
	mode: "partial",
	// The query behind the visible rows; the draft above may have been edited since.
	applied: { query: "", mode: "partial" },
	exporting: false,
	exportMessage: "",
});

const __ = (text, args = []) => {
	const translate = typeof window !== "undefined" && window.__ ? window.__(text) : text;
	return args.reduce((message, value, index) => message.replace(`{${index}}`, value), translate);
};
const modes = [
	{ value: "partial", label: __("Contains") },
	{ value: "exact", label: __("Exact") },
	{ value: "prefix", label: __("Starts with") },
	{ value: "suffix", label: __("Ends with") },
	{ value: "multi", label: __("Multiple terms") },
	{ value: "boolean", label: __("Boolean") },
];
const specifications = [
	{
		title: __("Spreadsheet columns"),
		body: __(
			"Url Name, Domain Name, Email Address, Username, Phone, Password, Ipv4 OR Ipv6, and Unknown are recognized. Type is optional and can be inferred from the populated combination."
		),
	},
	{
		title: __("Entry ID and row validation"),
		body: __(
			"Updates find their entry by ID or, without one, by the other identifying values in the row; an ambiguous row is refused. Populated unmapped or unsupported columns must be mapped or explicitly excluded before import."
		),
	},
	{
		title: __("Raw values and Links"),
		body: __(
			"Public raw APIs and Entry model saves use authoritative raw values. Explicit Links select existing records. Spreadsheet imports accept renamed non-password record names; password names remain opaque and are never implicit selections."
		),
	},
	{
		title: __("Permissions and plaintext"),
		body: __(
			"Plaintext values, including password whitespace, are exported and printed with ordinary Datavault Entry read permission. A specialized value is omitted when its own DocType read permission is unavailable."
		),
	},
];

const authorizedFields = computed(() =>
	(state.metadata?.fields || []).filter((field) => field.can_read !== false)
);
const restrictedFields = computed(() =>
	(state.metadata?.fields || []).filter((field) => field.can_read === false)
);
// The three below are computed over a pure model, so the chart logic is unit-tested rather than
// only seen in a browser; the component keeps the reactivity and the strings stay here, where the
// translation extractor can see them.
const consoleLabels = {
	search: __("Search results"),
	recent: __("Recent entries"),
	unspecified: __("Unspecified"),
};
const typeCountsData = computed(() => modelTypeCounts(state.rows, consoleLabels, __));
const typeCounts = computed(() => typeCountsData.value);
const maximumTypeCount = computed(() => modelMaximumTypeCount(typeCountsData.value));
const resultLabel = computed(() => modelResultLabel(state.applied, consoleLabels));

function call(method, args = {}) {
	return new Promise((resolve, reject) => {
		frappe.call({
			method,
			args,
			callback: (response) => resolve(response.message),
			error: reject,
		});
	});
}

function sortArgument() {
	return defaultSortArgument();
}

// Only the latest request may update the page, whichever order they finish in.
let requestSequence = 0;

async function loadConsole() {
	const sequence = ++requestSequence;
	state.loading = true;
	state.error = "";
	try {
		const [metadata, result] = await Promise.all([
			call("datavault.api.search.get_search_metadata"),
			call("datavault.api.search.global_search", {
				query: "",
				mode: "partial",
				page: 1,
				page_size: 50,
				sort: sortArgument(),
				include_password: 0,
			}),
		]);
		state.metadata = metadata || {};
		if (sequence !== requestSequence) return;
		state.applied = { query: "", mode: "partial" };
		state.rows = Array.isArray(result?.results) ? result.results : [];
		state.total = Number(result?.total || 0);
	} catch (error) {
		if (sequence !== requestSequence) return;
		state.error = __(
			"Datavault status could not be loaded. Check your permissions and try again."
		);
	} finally {
		if (sequence === requestSequence) state.loading = false;
	}
}

async function runSearch() {
	const sequence = ++requestSequence;
	const applied = { query: state.query, mode: state.mode };
	state.loading = true;
	state.error = "";
	state.exportMessage = "";
	try {
		const result = await call("datavault.api.search.advanced_search", {
			...applied,
			page: 1,
			page_size: 50,
			sort: sortArgument(),
			include_password: 0,
		});
		if (sequence !== requestSequence) return;
		state.applied = applied;
		state.rows = Array.isArray(result?.results) ? result.results : [];
		state.total = Number(result?.total || 0);
	} catch (error) {
		if (sequence !== requestSequence) return;
		state.error = __("Search failed. Check the query and your permissions, then try again.");
	} finally {
		if (sequence === requestSequence) state.loading = false;
	}
}

function clearSearch() {
	state.query = "";
	state.mode = "partial";
	loadConsole();
}

function newEntry() {
	frappe.new_doc("Datavault Entry");
}

function openEntries() {
	frappe.set_route("List", "Datavault Entry");
}

function openSearch() {
	frappe.set_route("datavault-search");
}

function openImport() {
	const openDialog = () => {
		if (frappe.data_import?.open_data_import_dialog) {
			frappe.data_import.open_data_import_dialog({
				reference_doctype: "Datavault Entry",
				import_type: "Insert New Records",
			});
		}
	};
	if (typeof frappe.data_import?.open_data_import_dialog === "function") {
		openDialog();
	} else {
		frappe.require("data_import_tools.bundle.js", openDialog);
	}
}

function openEntry(row) {
	if (row?.name) frappe.set_route("Form", "Datavault Entry", row.name);
}

function formatDate(value) {
	if (!value) return "—";
	const date = new Date(String(value).replace(" ", "T"));
	return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function downloadResult(result) {
	let blob;
	if (result.encoding === "base64") {
		const binary = window.atob(result.content || "");
		const bytes = new Uint8Array(binary.length);
		for (let index = 0; index < binary.length; index += 1)
			bytes[index] = binary.charCodeAt(index);
		blob = new Blob([bytes], { type: result.content_type || "application/octet-stream" });
	} else {
		blob = new Blob([result.content || ""], { type: result.content_type || "text/csv" });
	}
	const url = URL.createObjectURL(blob);
	const anchor = document.createElement("a");
	anchor.href = url;
	anchor.download = result.filename || "datavault-search.csv";
	document.body.appendChild(anchor);
	anchor.click();
	anchor.remove();
	URL.revokeObjectURL(url);
}

async function exportCsv() {
	if (state.exporting) return;
	state.exporting = true;
	state.error = "";
	state.exportMessage = "";
	try {
		const result = await call("datavault.api.exports.export_search_results", {
			...state.applied,
			include_password: 1,
			max_rows: 10000,
			file_format: "csv",
		});
		downloadResult(result);
		state.exportMessage = __("{0} row(s) exported with your current permissions.", [
			result.rows || 0,
		]);
	} catch (error) {
		state.error = __("Export failed. Check your read permission and try again.");
	} finally {
		state.exporting = false;
	}
}

onMounted(() => {
	loadConsole();
	emit("ready", {});
});
</script>

<template>
	<div class="dv-console">
		<header class="dv-hero">
			<div>
				<div class="dv-eyebrow">{{ __("DATAVAULT · CONTROL CENTER") }}</div>
				<h1>{{ __("Your vault, at a glance") }}</h1>
				<p>
					{{
						__(
							"Search, transfer, and inspect permission-aware Datavault activity without leaving Desk."
						)
					}}
				</p>
			</div>
			<div class="dv-hero-actions">
				<button class="dv-button primary" type="button" @click="newEntry">
					{{ __("New entry") }}
				</button>
				<button class="dv-button" type="button" @click="openImport">
					{{ __("Import Excel") }}
				</button>
				<button
					class="dv-button"
					type="button"
					:disabled="state.exporting"
					@click="exportCsv"
				>
					{{ state.exporting ? __("Exporting…") : __("Export CSV") }}
				</button>
			</div>
		</header>

		<div v-if="state.error" class="dv-alert error" role="alert">{{ state.error }}</div>
		<div v-if="state.exportMessage" class="dv-alert success" role="status">
			{{ state.exportMessage }}
		</div>

		<section class="dv-metrics" :aria-label="__('Datavault status')">
			<article class="dv-metric featured">
				<span>{{ __("Entries in view") }}</span>
				<strong>{{ state.total }}</strong>
				<small>{{ __("Permission-aware search total") }}</small>
			</article>
			<article class="dv-metric">
				<span>{{ __("Readable value types") }}</span>
				<strong>{{ authorizedFields.length }}<em>/8</em></strong>
				<small>{{ __("Specialized DocTypes available") }}</small>
			</article>
			<article class="dv-metric">
				<span>{{ __("Password storage") }}</span>
				<strong class="dv-text-value">{{ __("Plain text") }}</strong>
				<small>{{ __("Whitespace preserved on export") }}</small>
			</article>
			<article class="dv-metric">
				<span>{{ __("Restricted value types") }}</span>
				<strong>{{ restrictedFields.length }}</strong>
				<small>{{ __("Omitted when read is unavailable") }}</small>
			</article>
		</section>

		<section class="dv-grid dv-main-grid">
			<article class="dv-panel dv-results-panel">
				<div class="dv-panel-header">
					<div>
						<div class="dv-eyebrow">{{ __("SEARCH & ACTIVITY") }}</div>
						<h2>{{ resultLabel }}</h2>
					</div>
					<button class="dv-link-button" type="button" @click="openSearch">
						{{ __("Advanced search →") }}
					</button>
				</div>
				<form class="dv-search-form" @submit.prevent="runSearch">
					<label class="dv-search-input">
						<span>{{ __("Search") }}</span>
						<input
							v-model="state.query"
							type="search"
							:placeholder="__('ID, type, value, or query expression')"
						/>
					</label>
					<label>
						<span>{{ __("Match") }}</span>
						<select v-model="state.mode">
							<option v-for="mode in modes" :key="mode.value" :value="mode.value">
								{{ mode.label }}
							</option>
						</select>
					</label>
					<button class="dv-button primary" type="submit" :disabled="state.loading">
						{{ __("Run search") }}
					</button>
					<button class="dv-button" type="button" @click="clearSearch">
						{{ __("Reset") }}
					</button>
				</form>
				<div v-if="state.loading" class="dv-loading" role="status">
					<span class="dv-spinner"></span>{{ __("Loading Datavault…") }}
				</div>
				<div v-else-if="!state.rows.length" class="dv-empty">
					{{ __("No entries match this view.") }}
				</div>
				<div v-else class="dv-table-wrap">
					<table class="dv-table">
						<thead>
							<tr>
								<th>{{ __("Entry ID") }}</th>
								<th>{{ __("Type") }}</th>
								<th>{{ __("Last modified") }}</th>
								<th></th>
							</tr>
						</thead>
						<tbody>
							<tr v-for="row in state.rows" :key="row.name">
								<td>
									<button
										class="dv-entry-link"
										type="button"
										@click="openEntry(row)"
									>
										{{ row.name }}
									</button>
								</td>
								<td>
									<span class="dv-type-badge">{{
										row.type ? __(row.type) : "—"
									}}</span>
								</td>
								<td>{{ formatDate(row.modified) }}</td>
								<td>
									<button
										class="dv-icon-button"
										type="button"
										:aria-label="__('Open entry')"
										@click="openEntry(row)"
									>
										↗
									</button>
								</td>
							</tr>
						</tbody>
					</table>
				</div>
				<div class="dv-panel-footer">
					<button class="dv-link-button" type="button" @click="openEntries">
						{{ __("Open all entries →") }}
					</button>
					<span>{{ __("IDs and metadata only in this view") }}</span>
				</div>
			</article>

			<article class="dv-panel dv-chart-panel">
				<div class="dv-panel-header">
					<div>
						<div class="dv-eyebrow">{{ __("VISUAL OVERVIEW") }}</div>
						<h2>{{ __("Type mix") }}</h2>
					</div>
					<span class="dv-soft-badge">{{ state.rows.length }} {{ __("loaded") }}</span>
				</div>
				<div v-if="typeCounts.length" class="dv-chart-content">
					<svg
						class="dv-bars"
						viewBox="0 0 320 180"
						role="img"
						:aria-label="__('Entry type distribution')"
					>
						<line
							v-for="tick in 4"
							:key="tick"
							x1="42"
							:y1="20 + (tick - 1) * 40"
							x2="310"
							:y2="20 + (tick - 1) * 40"
							class="dv-grid-line"
						/>
						<g v-for="(item, index) in typeCounts.slice(0, 6)" :key="item.label">
							<rect
								:x="52 + index * 42"
								:y="160 - (item.count / maximumTypeCount) * 125"
								width="25"
								:height="(item.count / maximumTypeCount) * 125"
								rx="5"
								class="dv-bar"
							/>
							<text :x="64 + index * 42" y="176" class="dv-axis-label">
								{{ item.count }}
							</text>
						</g>
					</svg>
					<div class="dv-legend">
						<div v-for="item in typeCounts.slice(0, 6)" :key="item.label">
							<span class="dv-legend-dot"></span><span>{{ item.label }}</span
							><strong>{{ item.count }}</strong>
						</div>
					</div>
				</div>
				<div v-else class="dv-empty">
					{{ __("Run a search to populate the type graph.") }}
				</div>
				<p class="dv-chart-note">
					{{
						__(
							"Graph summarizes the loaded result page; native Workspace charts show site-wide counts."
						)
					}}
				</p>
			</article>
		</section>

		<section class="dv-grid dv-lower-grid">
			<article class="dv-panel">
				<div class="dv-panel-header">
					<div>
						<div class="dv-eyebrow">{{ __("ACCESS CONTROL") }}</div>
						<h2>{{ __("Permission & status") }}</h2>
					</div>
				</div>
				<div class="dv-permission-list">
					<div
						v-for="field in state.metadata?.fields || []"
						:key="field.fieldname"
						class="dv-permission-row"
					>
						<span class="dv-permission-name"
							>{{ field.label }}<small>{{ field.doctype }}</small></span
						>
						<span
							:class="
								field.can_read === false
									? 'dv-status-pill restricted'
									: 'dv-status-pill allowed'
							"
							>{{
								field.can_read === false ? __("Restricted") : __("Readable")
							}}</span
						>
					</div>
				</div>
				<p class="dv-note">
					{{
						__(
							"Navigation and API responses never grant access. Specialized values are checked again on search, export, and print."
						)
					}}
				</p>
			</article>

			<article class="dv-panel">
				<div class="dv-panel-header">
					<div>
						<div class="dv-eyebrow">{{ __("OPERATIONS") }}</div>
						<h2>{{ __("Tools & specifications") }}</h2>
					</div>
				</div>
				<div class="dv-tool-grid">
					<button type="button" @click="openSearch">
						<span>⌕</span><strong>{{ __("Vue search") }}</strong
						><small>{{ __("Filters, values & export dialog") }}</small>
					</button>
					<button type="button" @click="openImport">
						<span>⇧</span><strong>{{ __("Excel import") }}</strong
						><small>{{ __("Preview, map & validate rows") }}</small>
					</button>
					<button type="button" @click="openEntries">
						<span>▤</span><strong>{{ __("Native list") }}</strong
						><small>{{ __("Export, print & record actions") }}</small>
					</button>
				</div>
				<div class="dv-specs">
					<details v-for="specification in specifications" :key="specification.title">
						<summary>{{ specification.title }}<span>+</span></summary>
						<p>{{ specification.body }}</p>
					</details>
				</div>
			</article>
		</section>
	</div>
</template>

<style scoped>
.dv-console {
	--dv-line: var(--border-color, #dce3ec);
	--dv-muted: var(--text-muted, #68788c);
	--dv-surface: var(--bg-color, #fff);
	--dv-subtle: var(--fg-color, #f5f7fa);
	--dv-ink: var(--text-color, #36414c);
	--dv-accent: var(--primary-color, #5e64ff);
	color: var(--dv-ink);
	font-size: 13px;
	padding: 4px;
}
.dv-console * {
	box-sizing: border-box;
}
.dv-hero {
	display: flex;
	justify-content: space-between;
	gap: 24px;
	align-items: center;
	padding: 22px 24px;
	margin-bottom: 16px;
	border: 1px solid var(--dv-line);
	border-radius: 8px;
	color: var(--dv-ink);
	background: var(--dv-surface);
}
.dv-hero h1 {
	margin: 5px 0 7px;
	color: var(--dv-ink);
	font-size: 25px;
	letter-spacing: -0.5px;
}
.dv-hero p {
	margin: 0;
	max-width: 650px;
	color: var(--dv-muted);
	line-height: 1.55;
}
.dv-eyebrow {
	color: var(--dv-muted);
	font-size: 10px;
	font-weight: 700;
	letter-spacing: 1.4px;
}
.dv-hero .dv-eyebrow {
	color: var(--dv-muted);
}
.dv-hero-actions {
	display: flex;
	flex-wrap: wrap;
	justify-content: flex-end;
	gap: 8px;
}
.dv-button {
	min-height: 34px;
	padding: 7px 12px;
	border: 1px solid var(--dv-line);
	border-radius: 7px;
	color: var(--dv-ink);
	background: var(--dv-surface);
	cursor: pointer;
	font: inherit;
	font-weight: 600;
}
.dv-button:hover {
	border-color: var(--dv-accent);
}
.dv-button.primary {
	color: #fff;
	border-color: var(--dv-accent);
	background: var(--dv-accent);
}
.dv-hero .dv-button {
	color: var(--dv-ink);
	border-color: var(--dv-line);
	background: var(--dv-surface);
}
.dv-hero .dv-button.primary {
	color: #fff;
	border-color: var(--dv-accent);
	background: var(--dv-accent);
}
.dv-button:disabled {
	cursor: wait;
	opacity: 0.6;
}
.dv-alert {
	padding: 10px 13px;
	margin: 0 0 12px;
	border: 1px solid var(--dv-line);
	border-radius: 8px;
}
.dv-alert.error {
	color: var(--red-600, #a33b3b);
	background: var(--red-50, #fff3f3);
	border-color: var(--red-200, #efc5c5);
}
.dv-alert.success {
	color: var(--green-600, #247455);
	background: var(--green-50, #effaf4);
	border-color: var(--green-200, #bce4d0);
}
.dv-metrics {
	display: grid;
	grid-template-columns: repeat(4, minmax(0, 1fr));
	gap: 12px;
	margin-bottom: 16px;
}
.dv-metric {
	min-height: 112px;
	padding: 15px 17px;
	border: 1px solid var(--dv-line);
	border-radius: 11px;
	background: var(--dv-surface);
}
.dv-metric.featured {
	border-color: var(--dv-accent);
	background: var(--dv-surface);
}
.dv-metric > span {
	display: block;
	color: var(--dv-muted);
	font-size: 11px;
	font-weight: 600;
}
.dv-metric strong {
	display: block;
	margin: 8px 0 4px;
	font-size: 27px;
	line-height: 1;
}
.dv-metric strong em {
	font-size: 14px;
	font-style: normal;
	opacity: 0.65;
}
.dv-metric strong.dv-text-value {
	font-size: 19px;
}
.dv-metric small {
	color: var(--dv-muted);
	font-size: 10px;
}
.dv-grid {
	display: grid;
	gap: 16px;
	margin-bottom: 16px;
}
.dv-main-grid {
	grid-template-columns: minmax(0, 1.65fr) minmax(280px, 1fr);
}
.dv-lower-grid {
	grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
}
.dv-panel {
	min-width: 0;
	padding: 18px;
	border: 1px solid var(--dv-line);
	border-radius: 11px;
	background: var(--dv-surface);
}
.dv-panel-header {
	display: flex;
	justify-content: space-between;
	gap: 12px;
	align-items: flex-start;
	margin-bottom: 15px;
}
.dv-panel h2 {
	margin: 4px 0 0;
	font-size: 17px;
}
.dv-link-button,
.dv-icon-button {
	padding: 0;
	border: 0;
	color: var(--dv-accent);
	background: none;
	cursor: pointer;
	font: inherit;
}
.dv-link-button {
	font-size: 11px;
	font-weight: 600;
}
.dv-icon-button {
	width: 27px;
	height: 27px;
	border-radius: 5px;
	font-size: 17px;
}
.dv-icon-button:hover {
	background: var(--dv-subtle);
}
.dv-search-form {
	display: grid;
	grid-template-columns: minmax(180px, 1fr) 140px auto auto;
	gap: 8px;
	align-items: end;
	padding: 12px;
	border: 1px solid var(--dv-line);
	border-radius: 8px;
	background: var(--dv-subtle);
}
.dv-search-form label > span,
.dv-search-input > span {
	display: block;
	margin-bottom: 4px;
	color: var(--dv-muted);
	font-size: 10px;
	font-weight: 600;
}
.dv-search-form input,
.dv-search-form select {
	width: 100%;
	min-height: 34px;
	padding: 6px 9px;
	color: var(--dv-ink);
	border: 1px solid var(--dv-line);
	border-radius: 6px;
	background: var(--dv-surface);
	outline: none;
}
.dv-search-form input:focus,
.dv-search-form select:focus {
	border-color: var(--dv-accent);
	box-shadow: 0 0 0 2px color-mix(in srgb, var(--dv-accent) 18%, transparent);
}
.dv-loading,
.dv-empty {
	padding: 30px 10px;
	color: var(--dv-muted);
	text-align: center;
}
.dv-spinner {
	display: inline-block;
	width: 14px;
	height: 14px;
	margin-inline-end: 7px;
	border: 2px solid var(--dv-line);
	border-top-color: var(--dv-accent);
	border-radius: 50%;
	vertical-align: middle;
	animation: dv-console-spin 0.8s linear infinite;
}
@keyframes dv-console-spin {
	to {
		transform: rotate(360deg);
	}
}
.dv-table-wrap {
	overflow: auto;
	margin-top: 12px;
	border: 1px solid var(--dv-line);
	border-radius: 8px;
}
.dv-table {
	width: 100%;
	min-width: 570px;
	border-collapse: collapse;
}
.dv-table th,
.dv-table td {
	padding: 9px 10px;
	border-bottom: 1px solid var(--dv-line);
	text-align: start;
}
.dv-table th {
	color: var(--dv-muted);
	font-size: 10px;
	background: var(--dv-subtle);
}
.dv-table tr:last-child td {
	border-bottom: 0;
}
.dv-table tbody tr:hover {
	background: var(--dv-subtle);
}
.dv-entry-link {
	padding: 0;
	border: 0;
	color: var(--dv-accent);
	background: none;
	cursor: pointer;
	font-weight: 600;
}
.dv-type-badge,
.dv-soft-badge,
.dv-status-pill {
	display: inline-flex;
	padding: 3px 7px;
	border-radius: 10px;
	font-size: 10px;
	white-space: nowrap;
}
.dv-type-badge,
.dv-soft-badge {
	color: var(--dv-muted);
	background: var(--dv-subtle);
}
.dv-panel-footer {
	display: flex;
	justify-content: space-between;
	gap: 10px;
	margin-top: 12px;
	color: var(--dv-muted);
	font-size: 10px;
}
.dv-chart-content {
	display: grid;
	gap: 12px;
}
.dv-bars {
	width: 100%;
	max-height: 210px;
}
.dv-grid-line {
	stroke: var(--dv-line);
	stroke-width: 1;
}
.dv-bar {
	fill: var(--dv-accent);
	opacity: 0.85;
}
.dv-axis-label {
	fill: var(--dv-muted);
	font-size: 10px;
	text-anchor: middle;
}
.dv-legend {
	display: grid;
	gap: 7px;
}
.dv-legend > div {
	display: grid;
	grid-template-columns: 9px minmax(0, 1fr) auto;
	gap: 7px;
	align-items: center;
	color: var(--dv-muted);
	font-size: 11px;
}
.dv-legend strong {
	color: var(--dv-ink);
}
.dv-legend-dot {
	width: 7px;
	height: 7px;
	border-radius: 50%;
	background: var(--dv-accent);
}
.dv-chart-note,
.dv-note {
	margin: 15px 0 0;
	color: var(--dv-muted);
	font-size: 11px;
	line-height: 1.55;
}
.dv-permission-list {
	display: grid;
	gap: 7px;
}
.dv-permission-row {
	display: flex;
	justify-content: space-between;
	gap: 10px;
	align-items: center;
	padding: 8px 0;
	border-bottom: 1px solid var(--dv-line);
}
.dv-permission-row:last-child {
	border-bottom: 0;
}
.dv-permission-name {
	display: grid;
	gap: 2px;
	font-weight: 600;
}
.dv-permission-name small {
	color: var(--dv-muted);
	font-size: 10px;
	font-weight: 400;
}
.dv-status-pill.allowed {
	color: var(--green-600, #247455);
	background: var(--green-100, #e9f7ef);
}
.dv-status-pill.restricted {
	color: var(--orange-600, #8a5a20);
	background: var(--orange-100, #fff4df);
}
.dv-tool-grid {
	display: grid;
	grid-template-columns: repeat(3, minmax(0, 1fr));
	gap: 8px;
}
.dv-tool-grid button {
	display: grid;
	gap: 5px;
	padding: 12px 10px;
	border: 1px solid var(--dv-line);
	border-radius: 8px;
	color: var(--dv-ink);
	background: var(--dv-subtle);
	cursor: pointer;
	text-align: start;
}
.dv-tool-grid button:hover {
	border-color: var(--dv-accent);
}
.dv-tool-grid span {
	color: var(--dv-accent);
	font-size: 20px;
}
.dv-tool-grid strong {
	font-size: 11px;
}
.dv-tool-grid small {
	color: var(--dv-muted);
	font-size: 10px;
	line-height: 1.4;
}
.dv-specs {
	margin-top: 15px;
}
.dv-specs details {
	border-top: 1px solid var(--dv-line);
}
.dv-specs summary {
	display: flex;
	justify-content: space-between;
	gap: 8px;
	padding: 10px 0;
	cursor: pointer;
	font-weight: 600;
	list-style: none;
}
.dv-specs summary::-webkit-details-marker {
	display: none;
}
.dv-specs details[open] summary span {
	transform: rotate(45deg);
}
.dv-specs p {
	margin: 0;
	padding: 0 0 11px;
	color: var(--dv-muted);
	font-size: 11px;
	line-height: 1.6;
}
@media (max-width: 1100px) {
	.dv-metrics {
		grid-template-columns: repeat(2, minmax(0, 1fr));
	}
	.dv-main-grid,
	.dv-lower-grid {
		grid-template-columns: 1fr;
	}
}
@media (max-width: 700px) {
	.dv-hero {
		align-items: flex-start;
		flex-direction: column;
		padding: 18px;
	}
	.dv-hero-actions {
		justify-content: flex-start;
	}
	.dv-metrics {
		grid-template-columns: 1fr;
	}
	.dv-search-form {
		grid-template-columns: 1fr 1fr;
	}
	.dv-search-input {
		grid-column: 1 / -1;
	}
	.dv-tool-grid {
		grid-template-columns: 1fr;
	}
	.dv-panel-footer {
		align-items: flex-start;
		flex-direction: column;
	}
}
</style>
