/* Datavault Console — native Frappe page shell with a lazy Vue bundle. */

let datavaultConsolePage = null;
let datavaultConsoleWrapper = null;
let datavaultConsoleLoad = null;

async function loadDatavaultConsole(wrapper, page, force = false) {
	if (!force && datavaultConsoleWrapper === wrapper && frappe.ui.datavaultConsoleApp) return;
	if (datavaultConsoleLoad) return datavaultConsoleLoad;
	const $parent = page.main;
	datavaultConsoleLoad = (async () => {
		const previousApp = frappe.ui.datavaultConsoleApp;
		frappe.ui.datavaultConsoleApp = null;
		datavaultConsoleWrapper = null;
		if (previousApp) previousApp.unmount();
		$parent.empty();
		await frappe.require("datavault_console.bundle.js");
		frappe.ui.datavaultConsoleApp = frappe.ui.setupDatavaultConsole($parent, {
			onReady: () =>
				page.set_primary_action(__("New entry"), () => frappe.new_doc("Datavault Entry")),
		});
		datavaultConsoleWrapper = wrapper;
	})()
		.catch(() => {
			$parent.text(
				__("The Datavault console could not be loaded. Run bench build and try again.")
			);
		})
		.finally(() => {
			datavaultConsoleLoad = null;
		});
	return datavaultConsoleLoad;
}

frappe.pages["datavault-console"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Datavault Console"),
		single_column: true,
	});
	page.main.addClass("dv-console-page");
	datavaultConsolePage = page;
	loadDatavaultConsole(wrapper, page);

	if (frappe.boot?.developer_mode) {
		frappe.hot_update = frappe.hot_update || [];
		frappe.hot_update.push(() => loadDatavaultConsole(wrapper, page, true));
	}
};

frappe.pages["datavault-console"].on_page_show = function (wrapper) {
	if (datavaultConsolePage) loadDatavaultConsole(wrapper, datavaultConsolePage);
};
