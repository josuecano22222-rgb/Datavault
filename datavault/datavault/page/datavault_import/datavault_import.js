/* Datavault Import — native Frappe page shell with a lazy Vue bundle. */

let datavaultImportPage = null;
let datavaultImportWrapper = null;
let datavaultImportLoad = null;

async function loadDatavaultImport(wrapper, page, force = false) {
	if (!force && datavaultImportWrapper === wrapper && frappe.ui.datavaultImportApp) return;
	if (datavaultImportLoad) return datavaultImportLoad;
	const $parent = page.main;
	datavaultImportLoad = (async () => {
		const previousApp = frappe.ui.datavaultImportApp;
		frappe.ui.datavaultImportApp = null;
		datavaultImportWrapper = null;
		if (previousApp) previousApp.unmount();
		$parent.empty();
		await frappe.require("datavault_import.bundle.js");
		// The page refreshes itself; it needs no primary action of its own.
		frappe.ui.datavaultImportApp = frappe.ui.setupDatavaultImport($parent, {});
		datavaultImportWrapper = wrapper;
	})()
		.catch(() => {
			$parent.text(
				__("The Datavault import page could not be loaded. Run bench build and try again.")
			);
		})
		.finally(() => {
			datavaultImportLoad = null;
		});
	return datavaultImportLoad;
}

frappe.pages["datavault-import"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Datavault Import"),
		single_column: true,
	});
	page.main.addClass("dv-import-page");
	datavaultImportPage = page;
	loadDatavaultImport(wrapper, page);

	if (frappe.boot?.developer_mode) {
		frappe.hot_update = frappe.hot_update || [];
		frappe.hot_update.push(() => loadDatavaultImport(wrapper, page, true));
	}
};

frappe.pages["datavault-import"].on_page_show = function (wrapper) {
	if (datavaultImportPage) loadDatavaultImport(wrapper, datavaultImportPage);
};
