<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref } from "vue";
import DvIcon from "./DvIcon.vue";
import FilterGroup from "./FilterGroup.vue";
import { createFilterGroup, filterConditionCount, serializeFilterGroup } from "./filter_model.js";

const __ = (text) => (typeof window !== "undefined" && window.__ ? window.__(text) : text);
const emit = defineEmits(["ready"]);
const rootElement = ref(null);
const state = reactive({
	metadata: null,
	initialized: false,
	loading: false,
	error: "",
	query: "",
	excludeQuery: "",
	mode: "partial",
	scopes: ["all"],
	types: [],
	filters: {
		combination_type: "",
		naming_series: "",
		creation_from: "",
		creation_to: "",
		modified_from: "",
		modified_to: "",
		docstatus: "",
	},
	filterRoot: createFilterGroup(),
	advancedOpen: false,
	columnOpen: false,
	page: 1,
	pageSize: 25,
	sort: [{ field: "modified", direction: "desc" }],
	rows: [],
	total: 0,
	totalIsExact: true,
	selected: [],
	columnKeys: [],
	exportOpen: false,
	exporting: false,
	exportError: "",
	exportScope: "filtered",
	exportFormat: "csv",
	exportColumns: [],
	exportMaxRows: 10000,
});

let requestSequence = 0;
let debounceTimer = null;
let lastRequestKey = "";

const metadataFields = computed(() => state.metadata?.fields || []);
const filterFields = computed(() => state.metadata?.filter_fields || []);
const authorizedFields = computed(() =>
	metadataFields.value.filter((field) => field.can_read !== false)
);
const typeOptions = computed(() => {
	const types = state.metadata?.types || {};
	return Array.isArray(types) ? types : Object.keys(types);
});
const columnDefs = computed(() => {
	const definitions = [
		{ key: "name", label: __("ID"), sortable: true },
		{ key: "type", label: __("Type"), sortable: true },
		{ key: "naming_series", label: __("Naming Series"), sortable: true },
	];
	for (const field of metadataFields.value) {
		if (field.can_read === false) continue;
		definitions.push({
			key: field.fieldname,
			label: field.label,
			sortable: false,
			doctype: field.doctype,
		});
	}
	definitions.push(
		{ key: "creation", label: __("Created"), sortable: true },
		{ key: "modified", label: __("Modified"), sortable: true },
		{ key: "actions", label: __("Actions"), sortable: false }
	);
	return definitions;
});
const visibleColumns = computed(() =>
	columnDefs.value.filter((column) => state.columnKeys.includes(column.key))
);
const exportColumnDefs = computed(() =>
	columnDefs.value.filter((column) => column.key !== "actions")
);
const pages = computed(() => Math.max(1, Math.ceil(state.total / state.pageSize)));
// Counting stops at a limit for very common terms, so searches stay fast.
const totalLabel = computed(() => (state.totalIsExact ? `${state.total}` : `${state.total}+`));
const pagesLabel = computed(() => (state.totalIsExact ? `${pages.value}` : `${pages.value}+`));
const activeFilterCount = computed(() => filterConditionCount(state.filterRoot));
const allPageSelected = computed(
	() => state.rows.length > 0 && state.rows.every((row) => state.selected.includes(row.name))
);
const somePageSelected = computed(() =>
	state.rows.some((row) => state.selected.includes(row.name))
);
const scopeSelectValue = computed(() => {
	if (state.scopes.includes("all")) return "all";
	if (!state.scopes.length) return "none";
	if (state.scopes.length === 1) return state.scopes[0];
	return "custom";
});
const exportResultCount = computed(() =>
	state.exportScope === "selected" ? state.selected.length : totalLabel.value
);

function loadPreferences() {
	try {
		const saved = JSON.parse(localStorage.getItem("datavault.search.preferences") || "{}");
		if (["exact", "partial", "prefix", "suffix", "multi", "boolean"].includes(saved.mode)) {
			state.mode = saved.mode;
		}
		if ([25, 50, 100, 200].includes(Number(saved.pageSize)))
			state.pageSize = Number(saved.pageSize);
		if (Array.isArray(saved.columnKeys)) state.columnKeys = saved.columnKeys.map(String);
		if (Array.isArray(saved.scopes)) state.scopes = saved.scopes.map(String);
	} catch (error) {
		// Preferences are optional and never contain queries, filters, or passwords.
	}
}

function savePreferences() {
	try {
		localStorage.setItem(
			"datavault.search.preferences",
			JSON.stringify({
				mode: state.mode,
				pageSize: state.pageSize,
				columnKeys: state.columnKeys,
				scopes: state.scopes,
			})
		);
	} catch (error) {
		// Storage can be disabled without affecting search.
	}
}

function setupMetadata(metadata) {
	state.metadata = metadata;
	const validKeys = new Set(columnDefs.value.map((column) => column.key));
	if (!state.columnKeys.length) {
		state.columnKeys = columnDefs.value
			.filter((column) => column.key !== "actions")
			.map((column) => column.key);
	} else {
		state.columnKeys = state.columnKeys.filter((key) => validKeys.has(key));
	}
	if (!state.columnKeys.length && validKeys.has("name")) state.columnKeys = ["name"];
	state.exportColumns = exportColumnDefs.value.map((column) => column.key);
	const aliases = new Set(authorizedFields.value.map((field) => field.alias));
	if (!state.scopes.includes("all"))
		state.scopes = state.scopes.filter((scope) => aliases.has(scope));
	state.initialized = true;
	runSearch(true);
}

function loadMetadata() {
	frappe.call({
		method: "datavault.api.search.get_search_metadata",
		callback: (response) => setupMetadata(response.message || {}),
		error: () => {
			state.initialized = true;
			state.error = __("Search metadata could not be loaded. Check your permissions.");
		},
	});
}

function requestArgs() {
	const serializedFilters = serializeFilterGroup(state.filterRoot);
	const quickFilters = Object.fromEntries(
		Object.entries(state.filters).filter(([, value]) => value !== "" && value != null)
	);
	return {
		query: state.query,
		mode: state.mode,
		scopes: JSON.stringify(state.scopes),
		types: JSON.stringify(state.types),
		filters: JSON.stringify(quickFilters),
		include_password: 1,
		sort: JSON.stringify(state.sort),
		exact_total: 0,
		page: state.page,
		page_size: state.pageSize,
		exclude_query: state.excludeQuery,
		filter_groups: serializedFilters ? JSON.stringify(serializedFilters) : "",
	};
}

function runSearch(force = false) {
	if (!state.metadata) return;
	clearTimeout(debounceTimer);
	let args;
	try {
		args = requestArgs();
	} catch (error) {
		state.error = error.message || __("Complete the filter draft before searching.");
		return;
	}
	const key = JSON.stringify(args);
	if (!force && key === lastRequestKey) return;
	const sequence = ++requestSequence;
	lastRequestKey = key;
	state.loading = true;
	state.error = "";
	frappe.call({
		method: "datavault.api.search.advanced_search",
		args,
		callback: (response) => {
			if (sequence !== requestSequence) return;
			const result = response.message || {};
			state.rows = Array.isArray(result.results) ? result.results : [];
			state.total = Number(result.total || 0);
			state.totalIsExact = result.total_is_exact !== false;
			state.page = Number(result.page || state.page);
			state.loading = false;
			state.initialized = true;
		},
		error: () => {
			if (sequence !== requestSequence) return;
			lastRequestKey = "";
			state.loading = false;
			state.initialized = true;
			state.error = __("Search failed. Check your filters and permissions, then try again.");
		},
	});
}

function scheduleSearch() {
	state.page = 1;
	state.error = "";
	clearTimeout(debounceTimer);
	debounceTimer = setTimeout(() => runSearch(true), 350);
}

function filtersChanged() {
	state.error = "";
	scheduleSearch();
}

function clearSearch() {
	state.query = "";
	state.excludeQuery = "";
	state.filters = {
		combination_type: "",
		naming_series: "",
		creation_from: "",
		creation_to: "",
		modified_from: "",
		modified_to: "",
		docstatus: "",
	};
	state.types = [];
	state.scopes = ["all"];
	state.filterRoot = createFilterGroup();
	state.page = 1;
	state.error = "";
	savePreferences();
	runSearch(true);
}

function resetFilters() {
	state.filters = Object.fromEntries(Object.keys(state.filters).map((key) => [key, ""]));
	state.types = [];
	state.excludeQuery = "";
	state.scopes = ["all"];
	state.filterRoot = createFilterGroup();
	state.page = 1;
	state.error = "";
	runSearch(true);
}

function toggleScope(alias, checked) {
	if (alias === "all") {
		state.scopes = checked ? ["all"] : [];
	} else {
		const allAliases = authorizedFields.value.map((field) => field.alias);
		const selected = new Set(state.scopes.includes("all") ? allAliases : state.scopes);
		if (checked) selected.add(alias);
		else selected.delete(alias);
		state.scopes = Array.from(selected);
	}
	state.page = 1;
	savePreferences();
	scheduleSearch();
}

function changeScope(event) {
	if (event.target.value === "custom") return;
	state.scopes =
		event.target.value === "all"
			? ["all"]
			: event.target.value === "none"
			? []
			: [event.target.value];
	state.page = 1;
	savePreferences();
	scheduleSearch();
}

function toggleColumn(column, checked) {
	if (checked && !state.columnKeys.includes(column.key)) state.columnKeys.push(column.key);
	if (!checked) state.columnKeys = state.columnKeys.filter((key) => key !== column.key);
	savePreferences();
}

function sortDirection(field) {
	return state.sort.find((item) => item.field === field)?.direction || "";
}

function toggleSort(field, event) {
	const existing = state.sort.find((item) => item.field === field);
	if (event.shiftKey) {
		if (existing) existing.direction = existing.direction === "asc" ? "desc" : "asc";
		else state.sort.push({ field, direction: "asc" });
		state.sort = state.sort.slice(0, 3);
	} else {
		const direction =
			existing && state.sort.length === 1 && existing.direction === "asc" ? "desc" : "asc";
		state.sort = [{ field, direction }];
	}
	state.page = 1;
	runSearch(true);
}

function isSelected(name) {
	return state.selected.includes(name);
}

function toggleRow(name, checked) {
	if (checked && !state.selected.includes(name)) state.selected.push(name);
	if (!checked) state.selected = state.selected.filter((item) => item !== name);
}

function togglePage(event) {
	for (const row of state.rows) toggleRow(row.name, event.target.checked);
}

function clearSelection() {
	state.selected = [];
}

function displayValue(value) {
	return value == null || value === "" ? "—" : String(value);
}

function specializedName(row, column) {
	return column.doctype ? row[`${column.key}_name`] : null;
}

function openEntry(name) {
	frappe.set_route("Form", "Datavault Entry", name);
}

function openValue(column, row) {
	const name = specializedName(row, column);
	if (name && column.doctype) frappe.set_route("Form", column.doctype, name);
}

function copyRow(row) {
	const text = columnDefs.value
		.filter((column) => column.key !== "actions")
		.map((column) => row[column.key])
		.filter((value) => value != null && value !== "")
		.map(String)
		.join("\n");
	if (navigator.clipboard?.writeText) {
		navigator.clipboard.writeText(text).then(
			() => frappe.show_alert({ message: __("Values copied"), indicator: "green" }),
			() => frappe.show_alert({ message: __("Could not copy values"), indicator: "red" })
		);
	}
}

function onRowKeydown(event, row) {
	if (event.target !== event.currentTarget) return;
	if (event.key === "ArrowDown" || event.key === "ArrowUp") {
		event.preventDefault();
		const rows = event.currentTarget.parentElement.querySelectorAll("tr[data-row-name]");
		const index = Array.from(rows).indexOf(event.currentTarget);
		const next = rows[index + (event.key === "ArrowDown" ? 1 : -1)];
		if (next) next.focus();
	}
	if (event.key === "Enter") {
		event.preventDefault();
		openEntry(row.name);
	}
}

function goToPage() {
	state.page = Math.min(pages.value, Math.max(1, Number(state.page) || 1));
	runSearch(true);
}

function pageSizeChanged() {
	state.page = 1;
	savePreferences();
	runSearch(true);
}

function openExport() {
	try {
		serializeFilterGroup(state.filterRoot);
	} catch (error) {
		state.error = error.message || __("Complete the filter draft before exporting.");
		return;
	}
	state.exportError = "";
	state.exportScope = "filtered";
	state.exportOpen = true;
}

function closeExport() {
	if (!state.exporting) state.exportOpen = false;
}

function downloadResult(result) {
	let content = result.content;
	if (result.encoding === "base64") {
		const binary = window.atob(content);
		const bytes = new Uint8Array(binary.length);
		for (let index = 0; index < binary.length; index += 1)
			bytes[index] = binary.charCodeAt(index);
		content = bytes;
	}
	const blob = new Blob([content], { type: result.content_type });
	const url = URL.createObjectURL(blob);
	const link = document.createElement("a");
	link.href = url;
	link.download = result.filename;
	document.body.appendChild(link);
	link.click();
	link.remove();
	window.setTimeout(() => URL.revokeObjectURL(url), 0);
}

function downloadExport() {
	if (state.exporting) return;
	if (!state.exportColumns.length) {
		state.exportError = __("Select at least one export column.");
		return;
	}
	if (state.exportScope === "selected" && !state.selected.length) {
		state.exportError = __("Select at least one result row.");
		return;
	}
	if (
		!Number.isInteger(Number(state.exportMaxRows)) ||
		Number(state.exportMaxRows) < 1 ||
		Number(state.exportMaxRows) > 10000
	) {
		state.exportError = __("Maximum rows must be between 1 and 10000.");
		return;
	}
	let args;
	try {
		args = requestArgs();
	} catch (error) {
		state.exportError = error.message || __("Complete the filter draft before exporting.");
		return;
	}
	delete args.page;
	delete args.page_size;
	delete args.exact_total;
	args.include_password = 1;
	args.max_rows = Number(state.exportMaxRows);
	args.file_format = state.exportFormat;
	args.columns = JSON.stringify(state.exportColumns);
	if (state.exportScope === "selected") args.entry_names = JSON.stringify(state.selected);
	state.exporting = true;
	state.exportError = "";
	frappe.call({
		method: "datavault.api.exports.export_search_results",
		args,
		callback: (response) => {
			state.exporting = false;
			const result = response.message;
			if (!result) {
				state.exportError = __("Export failed.");
				return;
			}
			try {
				downloadResult(result);
				state.exportOpen = false;
				frappe.show_alert({ message: __("Export downloaded"), indicator: "green" });
			} catch (error) {
				state.exportError = __("The export could not be downloaded.");
			}
		},
		error: () => {
			state.exporting = false;
			state.exportError = __(
				"Export failed. Check your filters and permissions, then try again."
			);
		},
	});
}

function onDocumentKeydown(event) {
	if (!rootElement.value?.isConnected) return;
	if (event.ctrlKey && event.key.toLowerCase() === "k") {
		event.preventDefault();
		rootElement.value.querySelector('[data-role="query"]')?.focus();
	}
	if (event.ctrlKey && event.key === "Enter") {
		event.preventDefault();
		state.page = 1;
		runSearch(true);
	}
	if (event.key === "Escape") {
		if (state.exportOpen) closeExport();
		else if (state.advancedOpen) state.advancedOpen = false;
		else if (
			document.activeElement === rootElement.value.querySelector('[data-role="query"]')
		) {
			state.query = "";
			runSearch(true);
		}
	}
}

onMounted(() => {
	loadPreferences();
	loadMetadata();
	document.addEventListener("keydown", onDocumentKeydown);
	emit("ready", { runSearch: (force = true) => runSearch(force) });
});

onBeforeUnmount(() => {
	requestSequence += 1;
	clearTimeout(debounceTimer);
	document.removeEventListener("keydown", onDocumentKeydown);
});
</script>

<template>
	<div ref="rootElement" class="dv-search">
		<form class="dv-toolbar" @submit.prevent="runSearch(true)">
			<div class="dv-field grow">
				<label for="dv-global-query">{{ __("Global search") }}</label>
				<input
					id="dv-global-query"
					data-role="query"
					v-model="state.query"
					class="dv-input"
					type="search"
					:placeholder="__('email:example@domain.com  username:administrator')"
					autocomplete="off"
					@input="scheduleSearch"
				/>
			</div>
			<div class="dv-field">
				<label for="dv-search-mode">{{ __("Mode") }}</label>
				<select
					id="dv-search-mode"
					v-model="state.mode"
					class="dv-select"
					@change="scheduleSearch"
				>
					<option value="partial">{{ __("Partial") }}</option>
					<option value="exact">{{ __("Exact") }}</option>
					<option value="prefix">{{ __("Prefix") }}</option>
					<option value="suffix">{{ __("Suffix") }}</option>
					<option value="multi">{{ __("Multi-term") }}</option>
					<option value="boolean">{{ __("Boolean") }}</option>
				</select>
			</div>
			<div class="dv-field">
				<label for="dv-scope">{{ __("Scope") }}</label>
				<select
					id="dv-scope"
					:value="scopeSelectValue"
					class="dv-select"
					@change="changeScope"
				>
					<option value="all">{{ __("All") }}</option>
					<option
						v-for="field in authorizedFields"
						:key="field.alias"
						:value="field.alias"
					>
						{{ field.label }}
					</option>
					<option v-if="scopeSelectValue === 'custom'" value="custom">
						{{ __("Custom") }}
					</option>
					<option v-if="scopeSelectValue === 'none'" value="none">
						{{ __("None") }}
					</option>
				</select>
			</div>
			<button
				class="dv-button primary"
				type="submit"
				:disabled="state.loading || !state.metadata"
			>
				<DvIcon name="search" />{{ __("Search") }}
			</button>
			<button class="dv-button" type="button" @click="clearSearch">{{ __("Clear") }}</button>
			<button
				class="dv-button"
				type="button"
				:aria-expanded="state.advancedOpen ? 'true' : 'false'"
				@click="state.advancedOpen = !state.advancedOpen"
			>
				<DvIcon name="filter" />{{ __("Advanced")
				}}<span v-if="activeFilterCount"> ({{ activeFilterCount }})</span>
			</button>
			<button
				class="dv-button dv-icon-button"
				type="button"
				:title="__('Refresh')"
				:aria-label="__('Refresh')"
				:disabled="state.loading"
				@click="runSearch(true)"
			>
				<DvIcon name="refresh" />
			</button>
		</form>

		<div class="dv-filters" :aria-label="__('Search scopes')">
			<label class="dv-chip">
				<input
					type="checkbox"
					:checked="state.scopes.includes('all')"
					@change="toggleScope('all', $event.target.checked)"
				/>
				{{ __("All") }}
			</label>
			<label
				v-for="field in metadataFields"
				:key="field.fieldname"
				class="dv-chip"
				:class="{ disabled: field.can_read === false }"
			>
				<input
					type="checkbox"
					:disabled="field.can_read === false"
					:checked="state.scopes.includes('all') || state.scopes.includes(field.alias)"
					@change="toggleScope(field.alias, $event.target.checked)"
				/>
				{{ field.label
				}}<span v-if="field.can_read === false"> ({{ __("No permission") }})</span>
			</label>
		</div>

		<div v-if="state.advancedOpen" class="dv-advanced open">
			<FilterGroup
				:group="state.filterRoot"
				:fields="filterFields"
				:max-depth="state.metadata?.max_filter_depth || 6"
				:max-conditions="state.metadata?.max_filter_conditions || 100"
				root
				@change="filtersChanged"
			/>
			<details class="dv-quick-filters">
				<summary>{{ __("Quick filters") }}</summary>
				<div class="dv-advanced-grid">
					<div class="dv-field">
						<label for="dv-quick-type">{{ __("Combination type") }}</label>
						<select
							id="dv-quick-type"
							v-model="state.filters.combination_type"
							class="dv-select"
							@change="scheduleSearch"
						>
							<option value="">{{ __("All types") }}</option>
							<option v-for="type in typeOptions" :key="type" :value="type">
								{{ __(type) }}
							</option>
						</select>
					</div>
					<div class="dv-field">
						<label for="dv-quick-series">{{ __("Naming series") }}</label>
						<select
							id="dv-quick-series"
							v-model="state.filters.naming_series"
							class="dv-select"
							@change="scheduleSearch"
						>
							<option value="">{{ __("All series") }}</option>
							<option
								v-for="series in state.metadata?.naming_series || []"
								:key="series"
								:value="series"
							>
								{{ series }}
							</option>
						</select>
					</div>
					<div class="dv-field">
						<label for="dv-created-from">{{ __("Created from") }}</label
						><input
							id="dv-created-from"
							v-model="state.filters.creation_from"
							class="dv-input"
							type="date"
							@change="scheduleSearch"
						/>
					</div>
					<div class="dv-field">
						<label for="dv-created-to">{{ __("Created to") }}</label
						><input
							id="dv-created-to"
							v-model="state.filters.creation_to"
							class="dv-input"
							type="date"
							@change="scheduleSearch"
						/>
					</div>
					<div class="dv-field">
						<label for="dv-modified-from">{{ __("Modified from") }}</label
						><input
							id="dv-modified-from"
							v-model="state.filters.modified_from"
							class="dv-input"
							type="date"
							@change="scheduleSearch"
						/>
					</div>
					<div class="dv-field">
						<label for="dv-modified-to">{{ __("Modified to") }}</label
						><input
							id="dv-modified-to"
							v-model="state.filters.modified_to"
							class="dv-input"
							type="date"
							@change="scheduleSearch"
						/>
					</div>
					<div class="dv-field">
						<label for="dv-quick-status">{{ __("Record status") }}</label>
						<select
							id="dv-quick-status"
							v-model="state.filters.docstatus"
							class="dv-select"
							@change="scheduleSearch"
						>
							<option value="">{{ __("Any") }}</option>
							<option value="0">{{ __("Draft") }}</option>
							<option value="1">{{ __("Submitted") }}</option>
							<option value="2">{{ __("Cancelled") }}</option>
						</select>
					</div>
				</div>
			</details>
			<div class="dv-field dv-exclude-field">
				<label for="dv-exclude-query">{{ __("Exclude expression (optional)") }}</label>
				<textarea
					id="dv-exclude-query"
					v-model="state.excludeQuery"
					class="dv-textarea"
					:placeholder="__('NOT username:administrator')"
					@input="scheduleSearch"
				></textarea>
			</div>
			<div class="dv-advanced-actions">
				<button
					class="dv-button primary"
					type="button"
					:disabled="state.loading"
					@click="
						state.page = 1;
						runSearch(true);
					"
				>
					{{ __("Apply filters") }}
				</button>
				<button class="dv-button" type="button" @click="resetFilters">
					{{ __("Reset filters") }}
				</button>
			</div>
		</div>

		<div class="dv-help">
			{{
				__(
					"Use field operators such as email:, username:, domain:, url:, phone:, ip:, and password:. Boolean mode supports AND, OR, NOT and parentheses. Ctrl+K focuses search; Ctrl+Enter runs search."
				)
			}}
		</div>

		<div class="dv-summary">
			<div>
				<strong>{{ totalLabel }}</strong> {{ __("results") }}
				<span class="dv-muted">{{
					state.total ? `(${__("Page")} ${state.page} / ${pagesLabel})` : ""
				}}</span>
			</div>
			<div class="dv-selection">
				<button
					class="dv-button"
					type="button"
					@click="state.columnOpen = !state.columnOpen"
				>
					{{ __("Columns") }}
				</button>
				<button
					class="dv-button"
					type="button"
					:disabled="!state.selected.length"
					@click="clearSelection"
				>
					{{ __("Clear selection") }}
				</button>
				<button
					class="dv-button primary"
					type="button"
					:disabled="!state.metadata"
					@click="openExport"
				>
					<DvIcon name="download" />{{ __("Export") }}
				</button>
			</div>
		</div>
		<div v-if="state.selected.length" class="dv-selection-note">
			{{ state.selected.length }} {{ __("row(s) selected across pages") }}
		</div>

		<div v-if="state.columnOpen" class="dv-columns open">
			<label v-for="column in columnDefs" :key="column.key">
				<input
					type="checkbox"
					:checked="state.columnKeys.includes(column.key)"
					@change="toggleColumn(column, $event.target.checked)"
				/>
				{{ column.label }}
			</label>
		</div>

		<div v-if="state.loading" class="dv-status" role="status">
			<span class="dv-spinner"></span> {{ __("Searching…") }}
		</div>
		<div v-else-if="state.error" class="dv-status error" role="alert">{{ state.error }}</div>
		<div v-else-if="!state.initialized" class="dv-status">
			{{ __("Loading search metadata…") }}
		</div>
		<div v-else-if="!state.rows.length" class="dv-status">
			{{ state.total ? __("No rows on this page.") : __("No matching records.") }}
		</div>
		<div v-else class="dv-table-wrap">
			<table class="dv-table">
				<thead>
					<tr>
						<th>
							<input
								type="checkbox"
								:checked="allPageSelected"
								:indeterminate="somePageSelected && !allPageSelected"
								:aria-label="__('Select all results on this page')"
								@change="togglePage"
							/>
						</th>
						<th v-for="column in visibleColumns" :key="column.key">
							<button
								v-if="column.sortable"
								class="dv-sort"
								:class="sortDirection(column.key)"
								type="button"
								@click="toggleSort(column.key, $event)"
							>
								{{ column.label }}
							</button>
							<span v-else>{{ column.label }}</span>
						</th>
					</tr>
				</thead>
				<tbody>
					<tr
						v-for="row in state.rows"
						:key="row.name"
						:data-row-name="row.name"
						tabindex="0"
						@keydown="onRowKeydown($event, row)"
					>
						<td>
							<input
								type="checkbox"
								:checked="isSelected(row.name)"
								:aria-label="__('Select result')"
								@change="toggleRow(row.name, $event.target.checked)"
							/>
						</td>
						<td v-for="column in visibleColumns" :key="column.key">
							<button
								v-if="column.key === 'name'"
								class="dv-link"
								type="button"
								@click="openEntry(row.name)"
							>
								{{ displayValue(row.name) }}
							</button>
							<button
								v-else-if="specializedName(row, column)"
								class="dv-link dv-value"
								type="button"
								:title="__('Open specialized record')"
								@click="openValue(column, row)"
							>
								{{ displayValue(row[column.key]) }}
							</button>
							<span v-else-if="column.key === 'actions'" class="dv-actions">
								<button
									class="dv-button"
									type="button"
									@click="openEntry(row.name)"
								>
									{{ __("Open") }}
								</button>
								<button class="dv-button" type="button" @click="copyRow(row)">
									{{ __("Copy") }}
								</button>
							</span>
							<span v-else class="dv-value">{{
								displayValue(row[column.key])
							}}</span>
						</td>
					</tr>
				</tbody>
			</table>
		</div>

		<div class="dv-pagination">
			<button
				class="dv-button"
				type="button"
				:disabled="state.page <= 1 || state.loading"
				@click="
					state.page -= 1;
					runSearch(true);
				"
			>
				{{ __("Previous") }}
			</button>
			<div class="dv-field">
				<label for="dv-page-number">{{ __("Page") }}</label
				><input
					id="dv-page-number"
					v-model.number="state.page"
					class="dv-input"
					type="number"
					min="1"
					:max="pages"
					@change="goToPage"
				/>
			</div>
			<button
				class="dv-button"
				type="button"
				:disabled="state.page >= pages || state.loading"
				@click="
					state.page += 1;
					runSearch(true);
				"
			>
				{{ __("Next") }}
			</button>
			<div class="dv-field">
				<label for="dv-page-size">{{ __("Rows") }}</label
				><select
					id="dv-page-size"
					v-model.number="state.pageSize"
					class="dv-select"
					@change="pageSizeChanged"
				>
					<option :value="25">25</option>
					<option :value="50">50</option>
					<option :value="100">100</option>
					<option :value="200">200</option>
				</select>
			</div>
		</div>

		<div v-if="state.exportOpen" class="dv-modal-backdrop" @click.self="closeExport">
			<section
				class="dv-export-dialog"
				role="dialog"
				aria-modal="true"
				:aria-label="__('Export search results')"
			>
				<header class="dv-dialog-header">
					<h3>{{ __("Export search results") }}</h3>
					<button
						class="dv-button dv-icon-button"
						type="button"
						:aria-label="__('Close')"
						@click="closeExport"
					>
						<DvIcon name="close" />
					</button>
				</header>
				<div class="dv-export-grid">
					<div class="dv-field">
						<label for="dv-export-scope">{{ __("Rows to export") }}</label>
						<select id="dv-export-scope" v-model="state.exportScope" class="dv-select">
							<option value="filtered">
								{{ __("All filtered results") }} ({{ totalLabel }})
							</option>
							<option value="selected" :disabled="!state.selected.length">
								{{ __("Checked rows") }} ({{ state.selected.length }})
							</option>
						</select>
					</div>
					<div class="dv-field">
						<label for="dv-export-format">{{ __("Format") }}</label>
						<select
							id="dv-export-format"
							v-model="state.exportFormat"
							class="dv-select"
						>
							<option value="csv">CSV</option>
							<option value="xlsx">XLSX</option>
							<option value="json">JSON</option>
						</select>
					</div>
					<div class="dv-field">
						<label for="dv-export-max">{{ __("Maximum rows") }}</label>
						<input
							id="dv-export-max"
							v-model.number="state.exportMaxRows"
							class="dv-input"
							type="number"
							min="1"
							max="10000"
						/>
					</div>
				</div>
				<fieldset class="dv-export-columns">
					<legend>{{ __("Columns") }}</legend>
					<label v-for="column in exportColumnDefs" :key="column.key"
						><input
							v-model="state.exportColumns"
							type="checkbox"
							:value="column.key"
						/>{{ column.label }}</label
					>
				</fieldset>
				<p class="dv-muted dv-export-note">
					{{
						__(
							"Exports contain original plaintext values when you have read permission. Authentication and DocType permissions still apply."
						)
					}}
				</p>
				<p class="dv-muted">
					{{ exportResultCount }}
					{{ __("row(s) in the selected source; the server limit is 10,000 rows.") }}
				</p>
				<div v-if="state.exportError" class="dv-status error" role="alert">
					{{ state.exportError }}
				</div>
				<footer class="dv-dialog-footer">
					<button
						class="dv-button"
						type="button"
						:disabled="state.exporting"
						@click="closeExport"
					>
						{{ __("Cancel") }}
					</button>
					<button
						class="dv-button primary"
						type="button"
						:disabled="state.exporting || !state.exportColumns.length"
						@click="downloadExport"
					>
						<DvIcon name="export" />{{
							state.exporting ? __("Preparing…") : __("Export")
						}}
					</button>
				</footer>
			</section>
		</div>
	</div>
</template>
