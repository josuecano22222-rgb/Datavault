<script>
const paths = {
	search: ["M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14Z", "m20 20-3.5-3.5"],
	filter: ["M4 5h16", "M7 12h10", "M10 19h4"],
	refresh: ["M20 11a8 8 0 1 0-2 5.3", "M20 4v7h-7"],
	download: ["M12 3v12", "m8 11 4 4 4-4", "M4 19h16"],
	plus: ["M12 5v14", "M5 12h14"],
	close: ["m6 6 12 12", "m18 6-12 12"],
	chevron: ["m9 18 6-6-6-6"],
	copy: ["M9 9h10v10H9z", "M5 15V5h10"],
	export: ["M12 3v12", "m8 11 4 4 4-4", "M4 19h16"],
	settings: ["M4 6h16", "M4 12h16", "M4 18h16", "M8 4v4", "M16 10v4", "M10 16v4"],
};

export default {
	name: "DvIcon",
	props: { name: { type: String, required: true } },
	computed: {
		iconPaths() {
			return paths[this.name] || [];
		},
	},
};
</script>

<template>
	<svg
		class="dv-icon"
		viewBox="0 0 24 24"
		fill="none"
		stroke="currentColor"
		stroke-width="1.8"
		stroke-linecap="round"
		stroke-linejoin="round"
		aria-hidden="true"
	>
		<path v-for="path in iconPaths" :key="path" :d="path" />
	</svg>
</template>
