// Dishes with an open price on the floor screen (D-366): the price typed is the line's, and while it
// waits on this device its own change is corrected or dropped.
//   node apps/resto/resto/tests/js/test_floor_open_price.js
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./floor_harness");

const FISH = { item_code: "FISH", item_name: "Fish", item_group: "Food", rate: null, open_price: 1, open_price_max: 500 };
const FRIES = { item_code: "FRIES", item_name: "Fries", item_group: "Food", rate: 45 };

function open(t) {
	const f = t.floor;
	f.floor = { can_order: 1 };
	f.menu = { items: [FISH, FRIES], offers: [], groups: ["Food"] };
	f.order = { name: "ORD-1", order_type: "Takeaway", status: "Open", items: [], net_total: 0 };
	return f;
}
const job = (t) => t.outbox().find((j) => j.method === "add_items");

test("on the menu with no price; an ordinary dish with none is not", () => {
	const t = load(() => "silent");
	const f = open(t);
	f.menu.items.push({ item_code: "X", item_name: "Fish soup", item_group: "Food", rate: null });
	assert.deepEqual(Array.from(f.menu_matches("fish"), (i) => i.item_code), ["FISH"]);
	t.done();
});

test("the price typed is the line's and goes with it, with no PIN", () => {
	const t = load(() => "silent");
	const f = open(t);
	f.add_open(FISH, 180, 2, " 1.5 kg ", [{ group: "Extras", option: "Tahina", price: 10 }]);
	assert.equal(f.order.net_total, 380);
	const [sent] = job(t).args.items;
	assert.deepEqual([sent.price, sent.qty, sent.notes, sent.modifiers.length], [180, 2, "1.5 kg", 1]);
	assert.equal("pin" in job(t).args, false);
	t.done();
});

test("each one is its own line", () => {
	const t = load(() => "silent");
	const f = open(t);
	f.add_open(FISH, 180, 1);
	f.add_open(FISH, 90, 1);
	assert.deepEqual(Array.from(f.order.items, (d) => d.rate), [180, 90]);
	assert.equal(f.order.net_total, 270);
	t.done();
});

test("waiting on this device: + and − correct its own change, at zero it is dropped", () => {
	const t = load(() => "silent");
	const f = open(t);
	f.drain = () => Promise.resolve();
	f.add_open(FISH, 180, 1);
	f.add_open(FISH, 90, 1);
	const [first] = f.order.items;
	f.step_pending(first, 1);
	assert.equal(f.order.net_total, 450);
	assert.deepEqual(t.outbox().map((j) => j.args.items[0].qty), [2, 1]);
	f.step_pending(first, -2);
	assert.equal(f.order.net_total, 90);
	assert.deepEqual(t.outbox().map((j) => j.args.items[0].price), [90]);
	t.done();
});
