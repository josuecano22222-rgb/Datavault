// The console's non-reactive logic. Nothing here touches Vue, `frappe`, or the DOM, so it can be
// unit-tested with `node --test`, and the component stays a view over these functions.

/** The sort the console always asks for: newest first, in the API's own argument format. */
export function defaultSortArgument() {
	return JSON.stringify([{ field: "modified", direction: "desc" }]);
}

/**
 * The type breakdown chart, largest first, ties broken by label.
 *
 * `rows` are the search results as the API returns them, `labels` carries the one string this
 * module would otherwise have to invent (so it stays in the component where the translation
 * extractor can see it), and `translate` is the page's `__`.
 */
export function typeCounts(rows, labels = {}, translate = (text) => text) {
	const counts = new Map();
	for (const row of rows || []) {
		const label = row.type ? translate(row.type) : labels.unspecified || "Unspecified";
		counts.set(label, (counts.get(label) || 0) + 1);
	}
	return [...counts.entries()]
		.map(([label, count]) => ({ label, count }))
		.sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
}

/** The tallest bar in the chart, never zero, so the SVG heights stay finite. */
export function maximumTypeCount(items) {
	return Math.max(1, ...(items || []).map((item) => item.count));
}

/** What the results panel is showing: a search, or the latest entries. */
export function resultLabel(applied, labels = {}) {
	return applied && applied.query
		? labels.search || "Search results"
		: labels.recent || "Recent entries";
}
