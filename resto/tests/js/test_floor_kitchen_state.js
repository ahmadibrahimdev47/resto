// The order's kitchen state as the floor's buttons show it (D-293): its least advanced sent dish;
// marked served, served. Not sent and voided dishes do not count.
//   node apps/resto/resto/tests/js/test_floor_kitchen_state.js
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./floor_harness");

const order = (statuses, extra = {}) => ({ items: statuses.map((kitchen_status) => ({ kitchen_status })), ...extra });

test("the least advanced sent dish is the order's state", () => {
	const t = load(() => "ok");
	const f = t.floor;
	assert.equal(f.kitchen_state(order(["Served", "Ready", "In Progress"])), "In Progress");
	assert.equal(f.kitchen_state(order(["Ready", "Served", "Void", "Not Sent"])), "Ready");
	assert.equal(f.kitchen_state(order(["Served", "Served"])), "Served");
	assert.equal(f.kitchen_state(order(["Sent", "Served"])), "Sent");
	t.done();
});

test("nothing sent: no state; marked served: served", () => {
	const t = load(() => "ok");
	assert.equal(t.floor.kitchen_state(order(["Not Sent", "Void"])), null);
	assert.equal(t.floor.kitchen_state(order(["Sent"], { served_marked_at: "2026-11-28 13:00:00" })), "Served");
	t.done();
});

// The card's ⋯ menu (D-353) reads the state from the floor list's counts, not from lines.
test("a card's state from its counts matches the order's", () => {
	const t = load(() => "ok");
	const f = t.floor;
	assert.equal(f.card_kitchen_state({ sent_qty: 2, progress_qty: 1, ready_qty: 1 }), "Sent");
	assert.equal(f.card_kitchen_state({ progress_qty: 1, ready_qty: 3, served_lines: 1 }), "In Progress");
	assert.equal(f.card_kitchen_state({ ready_qty: 2, served_lines: 1 }), "Ready");
	assert.equal(f.card_kitchen_state({ served_lines: 2 }), "Served");
	assert.equal(f.card_kitchen_state({ ready_qty: 1, served_marked_at: "2026-12-10 13:00:00" }), "Served");
	assert.equal(f.card_kitchen_state({ waiting_payment: 1 }), "Served");
	assert.equal(f.card_kitchen_state({ dishes: 3 }), null);
	t.done();
});

// D-354: the last state's word by order type.
test("served reads as handed over for a takeaway and a delivery", () => {
	const t = load(() => "ok");
	const f = t.floor;
	assert.equal(f.kitchen_state_label("Served", { order_type: "Dine In" }), "Served, Waiting for Payment");
	assert.equal(f.kitchen_state_label("Served", { order_type: "Takeaway" }), "Handed to the Customer");
	assert.equal(f.kitchen_state_label("Served", { order_type: "Delivery" }), "Handed to the Driver");
	assert.equal(f.kitchen_state_label("Ready", { order_type: "Delivery" }), "Ready");
	t.done();
});
