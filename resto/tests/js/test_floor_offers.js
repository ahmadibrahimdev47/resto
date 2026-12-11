// Offers on the floor screen (D-361): the dish takes its offer on the screen at once, as the server
// puts it, and a time offer runs on its days and hours, past midnight too.
//   node apps/resto/resto/tests/js/test_floor_offers.js
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./floor_harness");

const FRIES = { item_code: "FRIES", item_name: "Fries", item_group: "Food", rate: 40 };

test("a tapped dish takes its offer on the screen, and one more joins the same line", () => {
	const t = load(() => "silent");
	const f = t.floor;
	f.floor = { can_order: 1 };
	f.menu = { items: [FRIES], offers: [{ name: "Fries 20", percent: 20, types: ["Takeaway"], items: ["FRIES"], groups: [], days: [] }] };
	f.order = { name: "ORD-1", order_type: "Takeaway", items: [], net_total: 0 };
	f.tap_item(FRIES);
	f.tap_item(FRIES);
	t.done();
	assert.equal(f.order.items.length, 1);
	const line = f.order.items[0];
	assert.deepEqual([line.qty, line.amount, line.resto_offer, line.line_discount_percentage], [2, 64, "Fries 20", 20]);
	assert.equal(f.order.net_total, 64);
	// Another order type: no offer.
	f.order = { name: "ORD-2", order_type: "Delivery", items: [], net_total: 0 };
	f.tap_item(FRIES);
	t.done();
	assert.deepEqual([f.order.items[0].amount, f.order.items[0].resto_offer], [40, null]);
});

test("an offer price, the best offer, and a time offer past midnight", () => {
	const t = load(() => "silent");
	const offers = [
		{ name: "Group 10", percent: 10, types: ["Takeaway"], items: [], groups: ["Food"], days: [] },
		{ name: "At 30", price: 30, types: ["Takeaway"], items: ["FRIES"], groups: [], days: [] },
		{ name: "Late", percent: 50, types: ["Takeaway"], items: ["FRIES"], groups: [], days: [4], from_s: 22 * 3600, to_s: 2 * 3600 },
	];
	const at = (d, h) => new Date(2026, 11, d, h, 0); // 7 December 2026 is a Monday
	assert.equal(t.best_offer(offers, FRIES, "Takeaway", 40, at(7, 12)).name, "At 30");
	assert.equal(t.best_offer(offers, FRIES, "Takeaway", 40, at(11, 23)).name, "Late"); // Friday 23:00
	assert.equal(t.best_offer(offers, FRIES, "Takeaway", 40, at(12, 1)).name, "Late"); // Saturday 01:00
	assert.equal(t.best_offer(offers, FRIES, "Takeaway", 40, at(12, 23)).name, "At 30"); // Saturday 23:00
	assert.equal(t.best_offer(offers, FRIES, "Dine In", 40, at(7, 12)), null);
	t.done();
});
