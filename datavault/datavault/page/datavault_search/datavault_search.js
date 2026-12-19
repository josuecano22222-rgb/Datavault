/* Datavault Search — native Frappe page shell with a Vue SFC bundle. */

let datavaultSearchPage = null;
let datavaultSearchWrapper = null;
let datavaultSearchLoad = null;

async function loadDatavaultVue(wrapper, page, force = false) {
	if (!force && datavaultSearchWrapper === wrapper && frappe.ui.datavaultSearchApp) return;
	if (datavaultSearchLoad) return datavaultSearchLoad;
	const $parent = page.main;
	datavaultSearchLoad = (async () => {
		const previousApp = frappe.ui.datavaultSearchApp;
		frappe.ui.datavaultSearchApp = null;
		datavaultSearchWrapper = null;
		if (previousApp) previousApp.unmount();
		$parent.empty();
		await frappe.require("datavault_search.bundle.js");
		frappe.ui.datavaultSearchApp = frappe.ui.setupDatavaultSearch($parent, {
			onReady: (actions) => {
				page.set_primary_action(__("Search"), () => actions.runSearch(true));
			},
		});
		datavaultSearchWrapper = wrapper;
	})()
		.catch(() => {
			$parent.text(
				__(
					"The Datavault search interface could not be loaded. Run bench build and try again."
				)
			);
		})
		.finally(() => {
			datavaultSearchLoad = null;
		});
	return datavaultSearchLoad;
}

frappe.pages["datavault-search"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Datavault Search"),
		single_column: true,
	});
	page.main.addClass("dv-search-page");
	datavaultSearchPage = page;
	loadDatavaultVue(wrapper, page);

	if (frappe.boot?.developer_mode) {
		frappe.hot_update = frappe.hot_update || [];
		frappe.hot_update.push(() => loadDatavaultVue(wrapper, page, true));
	}
};

frappe.pages["datavault-search"].on_page_show = function (wrapper) {
	if (datavaultSearchPage) loadDatavaultVue(wrapper, datavaultSearchPage);
};
