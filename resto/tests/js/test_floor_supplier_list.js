// The supplier list of «شراء بضاعة» (D-334): «+ مورد جديد» is offered whatever is typed, and the
// other suppliers are still filtered by Frappe's own filter, which reads `this`.
//   node apps/resto/resto/tests/js/test_floor_supplier_list.js
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./floor_harness");

test("the new-supplier row always shows; the others go through the list's own filter", () => {
	const t = load(() => "ok");
	const RestoFloor = t.floor.constructor;
	// Like Frappe's Autocomplete: the filter uses the list it is called on.
	const ac = {
		get_item: (item) => item.label,
		filter(item, input) {
			return this.get_item(item).includes(input);
		},
	};
	RestoFloor.always_show(ac, "__new__");
	const items = [
		{ value: "S1", label: "مورد الخضار" },
		{ value: "S2", label: "مخبز" },
		{ value: "__new__", label: "+ مورد جديد" },
	];
	// Awesomplete calls it as a method of the list.
	const shown = (input) => items.filter((it) => ac.filter(it, input)).map((it) => it.value);
	assert.deepEqual(shown("خضار"), ["S1", "__new__"]);
	assert.deepEqual(shown("مخبز"), ["S2", "__new__"]);
	assert.deepEqual(shown("لا شيء"), ["__new__"]);
	RestoFloor.always_show(null, "__new__"); // no list yet: nothing to do
	t.done();
});

test("on focus the whole list opens; a letter typed filters it again", () => {
	const t = load(() => "ok");
	const RestoFloor = t.floor.constructor;
	const handlers = {};
	const $input = { on: (ev, fn) => (handlers[ev] = fn) };
	let opened = 0;
	const ac = {
		minChars: 2,
		get_item: (item) => item.label,
		filter(item, input) {
			return this.get_item(item).includes(input);
		},
		evaluate() {
			opened++;
		},
	};
	RestoFloor.always_show(ac, "__new__", $input);
	const items = [
		{ value: "CASH", label: "مورد نقدي" },
		{ value: "S2", label: "مخبز" },
		{ value: "__new__", label: "+ مورد جديد" },
	];
	const shown = (input) => items.filter((it) => ac.filter(it, input)).map((it) => it.value);
	handlers.focus();
	assert.equal(opened, 1);
	assert.equal(ac.minChars, 0);
	assert.deepEqual(shown("مورد نقدي"), ["CASH", "S2", "__new__"]);
	handlers.input();
	assert.deepEqual(shown("مخ"), ["S2", "__new__"]);
	t.done();
});
