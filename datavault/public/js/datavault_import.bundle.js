import { createApp } from "vue";

import DatavaultImport from "./datavault_import/DatavaultImport.vue";

/**
 * Mount the Datavault import page inside Frappe's native Desk page shell.
 * Frappe supplies Vue and the desk APIs; no CDN or standalone runtime is used.
 */
export function setupDatavaultImport(wrapper, options = {}) {
	const element = wrapper?.get ? wrapper.get(0) : wrapper;
	if (!element)
		throw new Error(
			typeof window !== "undefined" && window.__
				? window.__("Datavault import mount element is unavailable")
				: "Datavault import mount element is unavailable"
		);
	const app = createApp(DatavaultImport, { onReady: options.onReady });
	app.config.globalProperties.__ = (text) =>
		typeof window !== "undefined" && window.__ ? window.__(text) : text;
	app.mount(element);
	return app;
}

if (typeof frappe !== "undefined") {
	frappe.ui = frappe.ui || {};
	frappe.ui.setupDatavaultImport = setupDatavaultImport;
}

export default setupDatavaultImport;
