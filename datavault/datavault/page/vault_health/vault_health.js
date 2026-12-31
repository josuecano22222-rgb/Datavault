/* Vault Health — the report `bench --site <site> datavault status` prints, on the Desk. */

let datavaultHealthPage = null;

frappe.pages["vault-health"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Vault Health"),
		single_column: true,
	});
	page.main.addClass("dv-health-page");
	page.set_primary_action(__("Refresh"), () => showHealth(page), "refresh");
	datavaultHealthPage = page;
	showHealth(page);
};

frappe.pages["vault-health"].on_page_show = function () {
	if (datavaultHealthPage) showHealth(datavaultHealthPage);
};

const escape = (value) =>
	typeof frappe.utils?.escape_html === "function"
		? frappe.utils.escape_html(String(value ?? ""))
		: String(value ?? "");

function callHealth() {
	return new Promise((resolve, reject) => {
		frappe.call({
			method: "datavault.api.health.vault_health",
			callback: (response) => resolve(response.message),
			error: reject,
		});
	});
}

function line(label, value, state) {
	const css = state ? ` class="indicator-pill ${escape(state)}"` : "";
	return `<tr><th style="text-align: start; padding: 4px 12px 4px 0">${escape(
		label,
	)}</th><td style="padding: 4px 0"><span${css}>${escape(value)}</span></td></tr>`;
}

function table(rows) {
	return `<table class="table table-borderless" style="width: auto">${rows.join("")}</table>`;
}

function healthHtml(report) {
	const documents = report.documents || {};
	const missing = documents.missing || [];
	const present = (documents.expected || 0) - missing.length;
	const rows = [
		line(__("Version"), report.version || ""),
		line(__("Database"), report.engine || ""),
		line(
			__("Standard documents"),
			`${present}/${documents.expected || 0}`,
			missing.length ? "orange" : "green",
		),
		...missing.map((document) =>
			line(__("Missing"), `${document.doctype} ${document.name}`, "red"),
		),
	];
	for (const [name, app] of Object.entries(report.studio?.apps || {})) {
		rows.push(line(__("Studio app"), `/${app.route} — ${name}`, app.ok ? "green" : "red"));
		for (const page of Object.values(app.pages || {})) {
			rows.push(
				line(
					__("Studio page"),
					`${page.route} — ${page.title}`,
					page.installed && page.published ? "green" : "red",
				),
			);
		}
	}
	const indexes = report.indexes || {};
	rows.push(
		line(
			__("Search indexes"),
			indexes.error
				? indexes.error
				: `${(indexes.total || 0) - (indexes.missing || []).length}/${indexes.total || 0}`,
			indexes.error || (indexes.missing || []).length ? "orange" : "green",
		),
	);
	rows.push(
		line(
			__("Arabic catalogue"),
			report.translations?.present ? __("Present") : __("Missing"),
			report.translations?.present ? "green" : "red",
		),
	);
	for (const [doctype, count] of Object.entries(report.counts || {})) {
		rows.push(line(doctype, count === null ? __("Not installed") : String(count)));
	}
	const banner = report.ok
		? `<p class="text-success">${escape(
				__("Everything Datavault ships is present on this site."),
			)}</p>`
		: `<p class="text-danger">${escape(
				__("This site is missing part of Datavault. Run bench migrate, then refresh."),
			)}</p>`;
	return banner + table(rows);
}

async function showHealth(page) {
	page.main.find(".dv-health").remove();
	page.main.append('<div class="dv-health"></div>');
	const $target = page.main.find(".dv-health");
	$target.text(__("Reading the site…"));
	try {
		$target.html(healthHtml(await callHealth()));
	} catch (error) {
		$target.text(__("The health report could not be read. Run bench migrate, then refresh."));
	}
}
