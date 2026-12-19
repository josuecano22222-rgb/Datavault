<script>
import DvIcon from "./DvIcon.vue";
import {
	createCondition,
	createFilterGroup,
	fieldDefinition,
	filterConditionCount,
	multiText,
	setConditionField,
	setConditionOperator,
	setMultiText,
} from "./filter_model.js";

const __ = (text) => (typeof window !== "undefined" && window.__ ? window.__(text) : text);

export default {
	name: "FilterGroup",
	components: { DvIcon },
	props: {
		group: { type: Object, required: true },
		fields: { type: Array, default: () => [] },
		depth: { type: Number, default: 1 },
		maxDepth: { type: Number, default: 6 },
		maxConditions: { type: Number, default: 100 },
		root: { type: Boolean, default: false },
	},
	emits: ["change", "remove"],
	computed: {
		availableFields() {
			return this.fields.filter((field) => field.can_read !== false);
		},
		typeOptions() {
			return this.fields.find((field) => field.fieldname === "type")?.options || [];
		},
		conditionCount() {
			return filterConditionCount(this.group);
		},
		canAddCondition() {
			return this.conditionCount < this.maxConditions;
		},
		canAddGroup() {
			return this.depth < this.maxDepth && this.conditionCount < this.maxConditions;
		},
		statusOptions() {
			return [
				{ value: "0", label: __("Draft") },
				{ value: "1", label: __("Submitted") },
				{ value: "2", label: __("Cancelled") },
			];
		},
	},
	methods: {
		__,
		multiText,
		changed() {
			this.$emit("change");
		},
		fieldFor(condition) {
			return fieldDefinition(this.fields, condition.field);
		},
		operatorsFor(condition) {
			const field = this.fieldFor(condition);
			if (field?.operators?.length) return field.operators;
			if (!field)
				return [
					"contains",
					"exact",
					"starts_with",
					"ends_with",
					"in",
					"is_empty",
					"is_not_empty",
				];
			if (field.kind === "date")
				return ["between", "on_or_after", "on_or_before", "is_empty", "is_not_empty"];
			return [
				"contains",
				"exact",
				"starts_with",
				"ends_with",
				"in",
				"is_empty",
				"is_not_empty",
			];
		},
		operatorLabel(operator) {
			const labels = {
				contains: __("Contains"),
				exact: __("Equals"),
				starts_with: __("Starts with"),
				ends_with: __("Ends with"),
				in: __("Is one of"),
				between: __("Between"),
				on_or_after: __("On or after"),
				on_or_before: __("On or before"),
				is_empty: __("Is empty"),
				is_not_empty: __("Is not empty"),
			};
			return labels[operator] || operator;
		},
		isDateField(condition) {
			return this.fieldFor(condition)?.kind === "date";
		},
		isTypeField(condition) {
			return this.fieldFor(condition)?.kind === "type";
		},
		isStatusField(condition) {
			return this.fieldFor(condition)?.kind === "status";
		},
		isEmptyOperator(condition) {
			return ["is_empty", "is_not_empty"].includes(condition.operator);
		},
		isMulti(condition) {
			return condition.operator === "in";
		},
		onFieldChange(condition, event) {
			const field = fieldDefinition(this.fields, event.target.value);
			if (!field) return;
			setConditionField(condition, field);
			this.changed();
		},
		onOperatorChange(condition, event) {
			setConditionOperator(condition, event.target.value);
			this.changed();
		},
		setTextValue(condition, value) {
			condition.value = value;
			this.changed();
		},
		setMultiValue(condition, event) {
			setMultiText(condition, event.target.value);
			this.changed();
		},
		setDatePart(condition, part, value) {
			condition.value = { ...(condition.value || {}), [part]: value };
			this.changed();
		},
		datePart(condition, part) {
			return condition.value && typeof condition.value === "object"
				? condition.value[part] || ""
				: "";
		},
		addCondition() {
			if (!this.canAddCondition) return;
			this.group.conditions.push(createCondition());
			this.changed();
		},
		addGroup() {
			if (!this.canAddGroup) return;
			this.group.groups.push(createFilterGroup());
			this.changed();
		},
		removeCondition(index) {
			this.group.conditions.splice(index, 1);
			this.changed();
		},
		removeGroup(child) {
			const index = this.group.groups.indexOf(child);
			if (index >= 0) this.group.groups.splice(index, 1);
			this.changed();
		},
	},
};
</script>

<template>
	<section class="dv-filter-group" :class="{ 'dv-filter-root': root }">
		<header class="dv-filter-group-header">
			<div class="dv-filter-group-title">
				<strong>{{ root ? __("Filter groups") : __("Nested group") }}</strong>
				<span v-if="!root" class="dv-muted">Depth {{ depth }}</span>
			</div>
			<div class="dv-filter-group-actions">
				<select
					v-model="group.match"
					class="dv-select dv-compact"
					:aria-label="__('Group matching logic')"
					@change="changed"
				>
					<option value="all">{{ __("Match all") }}</option>
					<option value="any">{{ __("Match any") }}</option>
				</select>
				<label class="dv-check dv-negate">
					<input v-model="group.negate" type="checkbox" @change="changed" />
					{{ __("NOT") }}
				</label>
				<button
					v-if="!root"
					type="button"
					class="dv-button dv-icon-button"
					:title="__('Remove group')"
					:aria-label="__('Remove group')"
					@click="$emit('remove')"
				>
					<DvIcon name="close" />
				</button>
			</div>
		</header>

		<div v-if="group.conditions.length" class="dv-filter-conditions">
			<div
				v-for="(condition, index) in group.conditions"
				:key="condition.id"
				class="dv-filter-condition"
			>
				<div class="dv-filter-condition-main">
					<select
						class="dv-select dv-filter-field"
						:value="condition.field"
						:aria-label="__('Filter field')"
						@change="onFieldChange(condition, $event)"
					>
						<option value="">{{ __("Select field") }}</option>
						<option
							v-for="field in availableFields"
							:key="field.fieldname"
							:value="field.fieldname"
						>
							{{ field.label }}
						</option>
					</select>
					<select
						class="dv-select dv-filter-operator"
						:value="condition.operator"
						:aria-label="__('Filter operator')"
						@change="onOperatorChange(condition, $event)"
					>
						<option
							v-for="operator in operatorsFor(condition)"
							:key="operator"
							:value="operator"
						>
							{{ operatorLabel(operator) }}
						</option>
					</select>
					<button
						type="button"
						class="dv-button dv-icon-button"
						:title="__('Remove condition')"
						:aria-label="__('Remove condition')"
						@click="removeCondition(index)"
					>
						<DvIcon name="close" />
					</button>
				</div>

				<div v-if="!isEmptyOperator(condition)" class="dv-filter-value">
					<div v-if="condition.operator === 'between'" class="dv-date-range">
						<input
							type="date"
							class="dv-input"
							:value="datePart(condition, 'from')"
							:aria-label="__('Range start')"
							@input="setDatePart(condition, 'from', $event.target.value)"
						/>
						<span class="dv-muted">{{ __("to") }}</span>
						<input
							type="date"
							class="dv-input"
							:value="datePart(condition, 'to')"
							:aria-label="__('Range end')"
							@input="setDatePart(condition, 'to', $event.target.value)"
						/>
					</div>

					<select
						v-else-if="
							isTypeField(condition) &&
							(condition.operator === 'exact' || isMulti(condition))
						"
						v-model="condition.value"
						class="dv-select"
						:multiple="isMulti(condition)"
						:aria-label="__('Combination type value')"
						@change="changed"
					>
						<option v-if="!isMulti(condition)" value="">
							{{ __("Select type") }}
						</option>
						<option v-for="type in typeOptions" :key="type" :value="type">
							{{ __(type) }}
						</option>
					</select>

					<select
						v-else-if="
							isStatusField(condition) &&
							(condition.operator === 'exact' || isMulti(condition))
						"
						v-model="condition.value"
						class="dv-select"
						:multiple="isMulti(condition)"
						:aria-label="__('Record status value')"
						@change="changed"
					>
						<option v-if="!isMulti(condition)" value="">
							{{ __("Select status") }}
						</option>
						<option
							v-for="status in statusOptions"
							:key="status.value"
							:value="status.value"
						>
							{{ status.label }}
						</option>
					</select>

					<textarea
						v-else-if="isMulti(condition)"
						class="dv-textarea dv-multi-value"
						:value="multiText(condition.value)"
						:placeholder="__('One value per line')"
						:aria-label="__('Multi-value filter')"
						@input="setMultiValue(condition, $event)"
					></textarea>
					<small
						v-if="
							isMulti(condition) &&
							!isTypeField(condition) &&
							!isStatusField(condition)
						"
						class="dv-muted"
					>
						{{
							__(
								"Enter one value per line. Password values are matched as original plaintext."
							)
						}}
					</small>

					<input
						v-else
						type="text"
						class="dv-input"
						:value="condition.value"
						:placeholder="
							isDateField(condition) ? __('YYYY-MM-DD') : __('Filter value')
						"
						:inputmode="isDateField(condition) ? 'numeric' : null"
						autocomplete="off"
						:aria-label="__('Filter value')"
						@input="setTextValue(condition, $event.target.value)"
					/>
				</div>
				<small v-else class="dv-muted">{{
					__("No value is needed for this operator.")
				}}</small>
			</div>
		</div>
		<div v-else class="dv-filter-empty">{{ __("No conditions in this group yet.") }}</div>

		<div v-if="group.groups.length" class="dv-nested-groups">
			<FilterGroup
				v-for="child in group.groups"
				:key="child.id"
				:group="child"
				:fields="fields"
				:depth="depth + 1"
				:max-depth="maxDepth"
				:max-conditions="maxConditions"
				@change="changed"
				@remove="removeGroup(child)"
			/>
		</div>

		<footer class="dv-filter-group-footer">
			<button
				type="button"
				class="dv-button"
				:disabled="!canAddCondition"
				@click="addCondition"
			>
				<DvIcon name="plus" />{{ __("Condition") }}
			</button>
			<button type="button" class="dv-button" :disabled="!canAddGroup" @click="addGroup">
				<DvIcon name="plus" />{{ __("Group") }}
			</button>
			<span class="dv-muted dv-filter-count">
				{{ conditionCount }} / {{ maxConditions }} {{ __("conditions") }}
			</span>
		</footer>
	</section>
</template>
