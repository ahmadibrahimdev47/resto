// A dish's price on an order (D-298): its order type's own price where it has one, else the base
// price; a dish priced for no list of this order is not on its menu.
//   node apps/resto/resto/tests/js/test_floor_menu_rate.js
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./floor_harness");

test("the order type's own price, else the base price", () => {
	const t = load(() => "ok");
	const f = t.floor;
	const fries = { item_code: "F", item_name: "Fries", rate: 40, rates: { Delivery: 50 } };
	const combo = { item_code: "C", item_name: "Combo", rate: null, rates: { Delivery: 90 } };
	f.menu = { items: [fries, combo] };
	f.order = { order_type: "Delivery", items: [] };
	assert.equal(f.menu_rate(fries), 50);
	assert.deepEqual(f.menu_matches("").map((i) => i.item_code), ["F", "C"]);
	f.order = { order_type: "Dine In", items: [] };
	assert.equal(f.menu_rate(fries), 40);
	assert.deepEqual(f.menu_matches("").map((i) => i.item_code), ["F"]); // the combo has no dine-in price
	assert.equal(f.menu_rate({ item_code: "F", rate: 30 }), 30); // a line's own rate (tap on a line)
	t.done();
});
