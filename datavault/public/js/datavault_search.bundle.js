import { createApp } from "vue";
import DatavaultSearch from "./datavault_search/DatavaultSearch.vue";

/**
 * Mount the Datavault Vue page inside Frappe's native Desk page shell.
 * Frappe supplies Vue and the desk APIs; no CDN or standalone runtime is used.
 */
export function setupDatavaultSearch(wrapper, options = {}) {
	const element = wrapper?.get ? wrapper.get(0) : wrapper;
	if (!element)
		throw new Error(
			typeof window !== "undefined" && window.__
				? window.__("Datavault search mount element is unavailable")
				: "Datavault search mount element is unavailable",
		);
	const app = createApp(DatavaultSearch, { onReady: options.onReady });
	app.config.globalProperties.__ = (text) =>
		typeof window !== "undefined" && window.__ ? window.__(text) : text;
	app.mount(element);
	return app;
}

if (typeof frappe !== "undefined") {
	frappe.ui = frappe.ui || {};
	frappe.ui.setupDatavaultSearch = setupDatavaultSearch;
}

export default setupDatavaultSearch;
