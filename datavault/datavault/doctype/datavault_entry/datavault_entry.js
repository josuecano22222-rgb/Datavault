// Copyright (c) 2026, Datavault and contributors
// For license information, please see license.txt

frappe.provide("frappe.datavault");

const DATAVAULT_VALUE_FIELDS = [
	"url_name",
	"domain_name",
	"email_address",
	"username",
	"phone",
	"password",
	"ipv4_or_ipv6",
	"unknown",
];
const DATAVAULT_GRANT_KEY = "__datavault_resolution_grants";
const DATAVAULT_LEGACY_MODE_KEY = "__datavault_value_modes";

frappe.datavault.formMetadataPromise = frappe.datavault.formMetadataPromise || null;

function datavaultFormMetadata() {
	if (!frappe.datavault.formMetadataPromise) {
		frappe.datavault.formMetadataPromise = new Promise((resolve, reject) => {
			frappe.call({
				method: "datavault.api.entries.get_form_metadata",
				callback: (response) => resolve(response.message),
				error: reject,
			});
		});
		frappe.datavault.formMetadataPromise.catch(() => {
			frappe.datavault.formMetadataPromise = null;
		});
	}
	return frappe.datavault.formMetadataPromise;
}

function datavaultState(frm) {
	if (frm.datavaultResetOnRefresh) {
		frm.datavaultState = null;
		frm.datavaultResetOnRefresh = false;
	}
	const isNew = frm.is_new && frm.is_new();
	const key = `${frm.doc.name || "new"}:${isNew ? "new" : "saved"}`;
	if (!frm.datavaultState || frm.datavaultState.key !== key) {
		const originalValues = {};
		DATAVAULT_VALUE_FIELDS.forEach((fieldname) => {
			originalValues[fieldname] = frm.doc[fieldname] ?? "";
		});
		frm.datavaultState = {
			key,
			originalValues,
			intents: {},
			selectedLinks: {},
			grants: {},
			selecting: false,
			saving: false,
		};
		delete frm.doc[DATAVAULT_GRANT_KEY];
	}
	// Old form versions used a client-supplied mode dictionary.  It is no longer
	// consumed by the server and must not survive into a new save request.
	delete frm.doc[DATAVAULT_LEGACY_MODE_KEY];
	return frm.datavaultState;
}

function datavaultSyncGrants(frm) {
	const state = datavaultState(frm);
	if (Object.keys(state.grants).length) {
		frm.doc[DATAVAULT_GRANT_KEY] = { ...state.grants };
	} else {
		delete frm.doc[DATAVAULT_GRANT_KEY];
	}
}

function datavaultSetIntent(frm, fieldname, intent) {
	const state = datavaultState(frm);
	state.intents[fieldname] = intent;
	delete state.selectedLinks[fieldname];
	delete state.grants[fieldname];
	datavaultSyncGrants(frm);
}

function datavaultClearField(frm, fieldname) {
	const state = datavaultState(frm);
	delete state.intents[fieldname];
	delete state.selectedLinks[fieldname];
	delete state.grants[fieldname];
	datavaultSyncGrants(frm);
}

function datavaultApplyType(frm, metadata) {
	const combinationType = frm.doc.type;
	const required = (metadata.types && metadata.types[combinationType]) || [];
	const optional = metadata.optional_fields || [];
	const visible = new Set([...required, ...optional]);
	const fields = metadata.fields || [];

	fields.forEach((field) => {
		const fieldname = field.fieldname;
		const isVisible = visible.has(fieldname);
		const isRequired = required.includes(fieldname);
		frm.set_df_property(fieldname, "hidden", 0);
		frm.toggle_display(fieldname, isVisible);
		frm.set_df_property(fieldname, "reqd", isRequired ? 1 : 0);
		frm.set_df_property(
			fieldname,
			"description",
			isRequired
				? __("Required for the selected combination type")
				: isVisible
				? __("Optional for this combination type")
				: ""
		);
		if (!isVisible) {
			// Type changes must not leave stale Link values or grants behind.
			datavaultClearField(frm, fieldname);
			if (frm.doc[fieldname]) frm.set_value(fieldname, "");
		}
	});
	frm.refresh_fields();
}

function datavaultBindControl(frm, field) {
	const fieldname = field.fieldname;
	const control = frm.fields_dict[fieldname];
	const $input = control?.$input || control?.$wrapper?.find("input");
	if (!$input || !$input.length || $input.data("datavaultBound")) return;
	$input.data("datavaultBound", true);

	// ControlLink strips HTML-looking text and validates every value as an
	// existing Link.  Datavault controls accept authoritative raw text instead;
	// the server performs the appropriate raw or explicit-Link resolution.
	control.parse = (value) => value;
	control.validate = (value) => value;

	// Do not let a late blur overwrite a value while Save is awaiting our
	// server-side resolution.  Normal control behavior resumes afterward.
	if (
		typeof control.parse_validate_and_set_in_model === "function" &&
		!control.datavaultWrapped
	) {
		const original = control.parse_validate_and_set_in_model;
		control.parse_validate_and_set_in_model = function (value, event, label) {
			if (frm.datavaultState?.saving) return Promise.resolve();
			return original.call(this, value, event, label);
		};
		control.datavaultWrapped = true;
	}

	// Awesomplete replaces the input before emitting its selection event.  Keep
	// that synchronous input event from being misclassified as manual raw text.
	const awesomplete = control.awesomplete;
	if (
		awesomplete &&
		typeof awesomplete.replace === "function" &&
		!awesomplete.datavaultWrapped
	) {
		const replace = awesomplete.replace;
		awesomplete.replace = function (item) {
			const state = datavaultState(frm);
			state.selecting = true;
			try {
				return replace.call(this, item);
			} finally {
				setTimeout(() => {
					state.selecting = false;
				}, 0);
			}
		};
		awesomplete.datavaultWrapped = true;
	}

	$input.on("input.datavault", () => {
		const state = datavaultState(frm);
		if (state.saving || state.selecting) return;
		datavaultSetIntent(frm, fieldname, "raw");
	});
	$input.on("awesomplete-select.datavault", (event) => {
		const originalEvent = event.originalEvent;
		const item = control.awesomplete?.get_item(originalEvent?.text?.value);
		if (!item?.value) return;
		const state = datavaultState(frm);
		state.selectedLinks[fieldname] = { name: item.value, label: item.label || item.value };
		state.intents[fieldname] = "link";
		delete state.grants[fieldname];
		datavaultSyncGrants(frm);
	});
}

function datavaultCurrentValue(frm, fieldname) {
	const state = datavaultState(frm);
	const control = frm.fields_dict[fieldname];
	const $input = control?.$input;
	const modelValue = frm.doc[fieldname] ?? "";
	const inputValue = $input?.length ? $input.val() : modelValue;
	const controlValue = control?.get_input_value ? control.get_input_value() : inputValue;
	const isNew = frm.is_new && frm.is_new();
	const intent = state.intents[fieldname];

	if (intent === "link") {
		const selected = state.selectedLinks[fieldname];
		return { value: selected?.name ?? modelValue ?? controlValue, intent };
	}
	if (intent === "raw") {
		return { value: inputValue ?? modelValue, intent };
	}

	if (!isNew && String(modelValue) === String(state.originalValues[fieldname] ?? "")) {
		// The model still contains the stored Link.  A title shown in the input
		// is not raw text; use the actual model name for explicit Link resolution.
		const mappedValue = controlValue ?? inputValue;
		if (String(mappedValue ?? "") === String(modelValue)) {
			return { value: modelValue, intent: "link" };
		}
	}

	// Nobody typed this value: it came from Duplicate, "Create a new …", or a prefill.
	return { value: controlValue ?? inputValue ?? modelValue, intent: "unknown" };
}

// A value set by code is normally a Link name.  Reading it as text would, for a
// duplicated Entry, store the password's internal ID as a new password.
function datavaultDetectIntent(field, current) {
	if (current.intent !== "unknown") return Promise.resolve(current);
	return frappe.db
		.get_value(field.doctype, { name: current.value }, "name")
		.then((response) => ({
			value: current.value,
			intent: response?.message?.name === current.value ? "link" : "raw",
		}));
}

// The server treats an unchanged model value as the stored Link.  Text that happens
// to equal that Link name needs an explicit resolution to be read as a raw value.
function datavaultMatchesStoredLink(frm, fieldname, current) {
	const isNew = frm.is_new && frm.is_new();
	const original = datavaultState(frm).originalValues[fieldname];
	return !isNew && Boolean(original) && String(current.value) === String(original);
}

function datavaultPrepareField(frm, field, current) {
	const fieldname = field.fieldname;
	if (current.intent === "raw" && !datavaultMatchesStoredLink(frm, fieldname, current)) {
		// The server resolves typed text in the same transaction as the Entry, so a
		// rejected save leaves no unused value record behind.
		datavaultSetIntent(frm, fieldname, "raw");
		return Promise.resolve(frm.set_value(fieldname, current.value));
	}
	return datavaultResolveField(frm, field, current.value, current.intent);
}

function datavaultResolveField(frm, field, requested, intent) {
	const fieldname = field.fieldname;
	const state = datavaultState(frm);
	const isNew = frm.is_new && frm.is_new();
	const args = {
		doctype: field.doctype,
		name: isNew ? null : frm.doc.name,
		create: intent === "raw" ? 1 : 0,
	};
	if (intent === "raw") args.value = requested;
	else args.link_name = requested;

	return new Promise((resolve, reject) => {
		frappe.call({
			method: "datavault.api.entries.resolve_link",
			args,
			callback: (response) => {
				const message = response.message;
				if (!message?.name || !message.grant) {
					reject(new Error("Datavault value resolution did not return a grant"));
					return;
				}
				state.selectedLinks[fieldname] = { name: message.name, label: message.name };
				state.intents[fieldname] = "link";
				state.grants[fieldname] = message.grant;
				datavaultSyncGrants(frm);
				Promise.resolve(frm.set_value(fieldname, message.name))
					.then(resolve)
					.catch(reject);
			},
			error: reject,
		});
	});
}

function datavaultSetupForm(frm) {
	datavaultState(frm);
	return datavaultFormMetadata().then((metadata) => {
		const combinationType = frm.doc.type;
		const required = (metadata.types && metadata.types[combinationType]) || [];
		frm.datavaultVisibleFields = new Set([...required, ...(metadata.optional_fields || [])]);
		frm.datavaultFields = metadata.fields || [];
		datavaultApplyType(frm, metadata);
		frm.datavaultFields.forEach((field) => datavaultBindControl(frm, field));
	});
}

function datavaultBeforeSave(frm) {
	const state = datavaultState(frm);
	state.saving = true;
	return datavaultSetupForm(frm)
		.then(() => {
			const visible = frm.datavaultVisibleFields || new Set();
			const tasks = [];
			frm.datavaultFields.forEach((field) => {
				const fieldname = field.fieldname;
				if (!visible.has(fieldname)) return;
				const current = datavaultCurrentValue(frm, fieldname);
				if (current.value == null || current.value === "") {
					datavaultClearField(frm, fieldname);
					tasks.push(Promise.resolve(frm.set_value(fieldname, "")));
					return;
				}
				tasks.push(
					datavaultDetectIntent(field, current).then((detected) =>
						datavaultPrepareField(frm, field, detected)
					)
				);
			});
			return Promise.all(tasks);
		})
		.then(() => {
			datavaultState(frm).saving = false;
			datavaultSyncGrants(frm);
		})
		.catch((error) => {
			datavaultState(frm).saving = false;
			frappe.msgprint(
				__("The value could not be resolved. Check your permissions and try again.")
			);
			throw error;
		});
}

frappe.ui.form.on("Datavault Entry", {
	setup(frm) {
		datavaultState(frm);
	},
	refresh(frm) {
		datavaultSetupForm(frm).catch(() => {
			frappe.msgprint(__("Datavault form metadata could not be loaded."));
		});
	},
	before_save(frm) {
		return datavaultBeforeSave(frm);
	},
	after_save(frm) {
		// The following refresh captures canonical server-returned Link names and
		// discards grants that belonged to the previous save.
		frm.datavaultResetOnRefresh = true;
	},
	type(frm) {
		datavaultSetupForm(frm).catch(() => {});
	},
});
