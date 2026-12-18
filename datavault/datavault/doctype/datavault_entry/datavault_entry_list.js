// Datavault Entry uses Frappe's native list filters, Data Import, export, and print actions.
frappe.listview_settings["Datavault Entry"] = {
	onload(listview) {
		if (listview.datavaultActionsReady) return;
		listview.datavaultActionsReady = true;

		listview.page.add_inner_button(__("Datavault Search"), () => {
			frappe.set_route("datavault-search");
		});

		listview.page.add_inner_button(__("Import Excel"), () => {
			// Use the v16 Data Import dialog directly.  The old Form/Data Import/new
			// route does not mount the provider-aware import wizard.
			if (typeof listview.open_import_dialog === "function") {
				listview.open_import_dialog();
				return;
			}
			frappe.require("data_import_tools.bundle.js", () => {
				frappe.data_import.open_data_import_dialog({
					reference_doctype: "Datavault Entry",
					import_type: "Insert New Records",
				});
			});
		});
	},
};
