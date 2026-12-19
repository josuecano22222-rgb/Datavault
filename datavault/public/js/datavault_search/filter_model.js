let nextFilterId = 1;

const __ = (text) => (typeof window !== "undefined" && window.__ ? window.__(text) : text);

export function filterId(prefix = "filter") {
	nextFilterId += 1;
	return `${prefix}-${nextFilterId}`;
}

export function createCondition(field = "") {
	return { id: filterId("condition"), field, operator: "contains", value: "" };
}

export function createFilterGroup() {
	return { id: filterId("group"), match: "all", negate: false, conditions: [], groups: [] };
}

export function fieldDefinition(fields, fieldname) {
	return (fields || []).find((field) => field.fieldname === fieldname);
}

export function defaultOperator(field) {
	if (!field) return "contains";
	if (field.kind === "date") return "between";
	if (field.kind === "status" || field.kind === "type") return "exact";
	return "contains";
}

export function emptyValue(operator) {
	if (["is_empty", "is_not_empty"].includes(operator)) return null;
	if (operator === "in") return [];
	if (operator === "between") return { from: "", to: "" };
	return "";
}

export function setConditionField(condition, field) {
	condition.field = field.fieldname;
	condition.operator = defaultOperator(field);
	condition.value = emptyValue(condition.operator);
}

export function setConditionOperator(condition, operator) {
	condition.operator = operator;
	condition.value = emptyValue(operator);
}

export function multiText(value) {
	return Array.isArray(value) ? value.join("\n") : value == null ? "" : String(value);
}

export function setMultiText(condition, text) {
	const preserveWhitespace = condition.field === "password";
	condition.value = String(text)
		.split(/\r?\n/)
		.map((value) => (preserveWhitespace ? value : value.trim()))
		.filter((value) => value.length > 0);
}

function conditionError(condition) {
	if (!condition.field) return __("Select a field for every filter condition.");
	if (!condition.operator) return __("Select an operator for every filter condition.");
	if (["is_empty", "is_not_empty"].includes(condition.operator)) return null;
	if (condition.operator === "in") {
		if (!Array.isArray(condition.value) || condition.value.length === 0) {
			return __("Enter at least one value for every multi-value filter.");
		}
		if (condition.value.length > 200)
			return __("A multi-value filter can contain at most 200 values.");
		if (condition.value.some((value) => value == null || !String(value).trim())) {
			return __("Multi-value filters cannot contain empty values.");
		}
		return null;
	}
	if (condition.operator === "between") {
		if (!condition.value || !condition.value.from || !condition.value.to) {
			return __("Enter both dates for every date-range filter.");
		}
		return null;
	}
	if (condition.value == null || !String(condition.value).trim()) {
		return __("Enter a value for every filter condition.");
	}
	return null;
}

/**
 * Convert the draft tree to the API's bounded JSON representation.
 * Empty groups disappear, but an incomplete populated condition is an error;
 * it is never silently dropped from a search or export.
 */
export function serializeFilterGroup(group) {
	if (!group) return null;
	const conditions = [];
	const groups = [];
	for (const condition of group.conditions || []) {
		const error = conditionError(condition);
		if (error) throw new Error(error);
		conditions.push({
			field: condition.field,
			operator: condition.operator,
			...(condition.value == null ? {} : { value: condition.value }),
		});
	}
	for (const child of group.groups || []) {
		const serialized = serializeFilterGroup(child);
		if (serialized) groups.push(serialized);
	}
	if (!conditions.length && !groups.length) return null;
	return {
		match: group.match === "any" ? "any" : "all",
		negate: Boolean(group.negate),
		conditions,
		groups,
	};
}

export function filterConditionCount(group) {
	if (!group) return 0;
	return (
		(group.conditions || []).length +
		(group.groups || []).reduce((total, child) => total + filterConditionCount(child), 0)
	);
}

export function filterDepth(group, depth = 1) {
	if (!group || !(group.groups || []).length) return depth;
	return Math.max(...(group.groups || []).map((child) => filterDepth(child, depth + 1)));
}
