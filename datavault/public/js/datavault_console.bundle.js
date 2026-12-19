import { createApp } from "vue";
import DatavaultConsole from "./datavault_console/DatavaultConsole.vue";

/** Mount the Datavault console inside Frappe's native Desk page shell. */
export function setupDatavaultConsole(wrapper, options = {}) {
	const element = wrapper?.get ? wrapper.get(0) : wrapper;
	if (!element)
		throw new Error(
			typeof window !== "undefined" && window.__
				? window.__("Datavault console mount element is unavailable")
				: "Datavault console mount element is unavailable"
		);
	const app = createApp(DatavaultConsole, { onReady: options.onReady });
	app.config.globalProperties.__ = (text, args = []) => {
		const translate = typeof window !== "undefined" && window.__ ? window.__(text) : text;
		return args.reduce(
			(message, value, index) => message.replace(`{${index}}`, value),
			translate
		);
	};
	app.mount(element);
	return app;
}

if (typeof frappe !== "undefined") {
	frappe.ui = frappe.ui || {};
	frappe.ui.setupDatavaultConsole = setupDatavaultConsole;
}

export default setupDatavaultConsole;
