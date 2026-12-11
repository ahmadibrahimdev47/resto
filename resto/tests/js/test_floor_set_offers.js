// Offers on a number of dishes on the floor screen (D-363): worked out as the server does (the same
// cases as resto/tests/test_set_offers.py), on the order at once and back off when a dish goes.
//   node apps/resto/resto/tests/js/test_floor_set_offers.js
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./floor_harness");
const CASES = require("../set_offer_cases.json");

const plain = (v) => JSON.parse(JSON.stringify(v));

test("every case comes out as on the server", () => {
	const t = load(() => "silent");
	for (const c of CASES) {
		const lines = c.lines.map((l, key) => ({ key, ...l }));
		const got = t.set_offers(lines, c.offers, (o, at) => !o.ran || o.ran.includes(at));
		const shown = Object.fromEntries(Object.entries(got).map(([k, v]) => [k, [v.offer, v.units, v.off]]));
		assert.deepEqual(plain(shown), c.expect, c.about);
	}
	t.done();
});

const BURGER = { item_code: "BURGER", item_name: "Burger", item_group: "Sandwich", rate: 60 };
const WRAP = { item_code: "WRAP", item_name: "Wrap", item_group: "Sandwich", rate: 40 };
const OFFER = { name: "2+1", kind: "get", buy: 2, get: 1, get_percent: 100, types: ["Takeaway"], items: [], groups: ["Sandwich"], get_items: [], get_groups: [], days: [] };

function order_of(t, type = "Takeaway") {
	t.floor.floor = { can_order: 1 };
	t.floor.menu = { items: [BURGER, WRAP], offers: [OFFER] };
	t.floor.order = { name: "ORD-1", order_type: type, status: "Open", items: [], net_total: 0 };
	return t.floor.order;
}

test("the third sandwich is free at once, and paid again when one is taken off", () => {
	const t = load(() => "silent");
	const f = t.floor;
	const o = order_of(t);
	f.tap_item(BURGER);
	f.tap_item(BURGER);
	assert.equal(o.net_total, 120);
	assert.match(f.sets_hint(o), /2\+1/); // the gift is not on the order yet
	f.tap_item(WRAP);
	assert.equal(o.net_total, 120);
	assert.deepEqual(o.items.map((d) => [d.item_code, d.amount, d.set_offer, d.set_offer_amount]), [["BURGER", 120, "2+1", 0], ["WRAP", 0, "2+1", 40]]);
	assert.equal(f.sets_hint(o), "");
	f.step_pending(o.items[0], -1);
	assert.equal(o.net_total, 100);
	assert.deepEqual(o.items.map((d) => [d.amount, d.set_offer]), [[60, null], [40, null]]);
	t.done();
});

test("not for another order type, and left to the server once a part is paid", () => {
	const t = load(() => "silent");
	const f = t.floor;
	let o = order_of(t, "Delivery");
	[BURGER, BURGER, WRAP].forEach((i) => f.tap_item(i));
	assert.equal(o.net_total, 160);
	t.done();
	o = order_of(t);
	o.invoiced_total = 50;
	[BURGER, BURGER, WRAP].forEach((i) => f.tap_item(i));
	assert.equal(o.net_total, 160);
	t.done();
});
