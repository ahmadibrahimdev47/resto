// Combos on the floor screen (D-364): the dishes picked are lines of the order at their share of the
// combo's price, sent in one change, and taken off together.
//   node apps/resto/resto/tests/js/test_floor_combos.js
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./floor_harness");

const plain = (v) => JSON.parse(JSON.stringify(v));
const BURGER = { item_code: "BURGER", item_name: "Burger", item_group: "Sandwich", rate: 150 };
const FRIES = { item_code: "FRIES", item_name: "Fries", item_group: "Side", rate: 45 };
const COLA = { item_code: "COLA", item_name: "Cola", item_group: "Drink", rate: 35 };
const LARGE = { item_code: "LARGE", item_name: "Large Cola", item_group: "Drink", rate: 50 };
const COMBO = {
	name: "Burger Meal",
	kind: "combo",
	set_price: 185,
	types: ["Takeaway"],
	days: [],
	items: [],
	groups: [],
	slots: [
		{ slot: "Sandwich", qty: 1, choices: [{ item: "BURGER", groups: [], extra: 0 }] },
		{ slot: "Side", qty: 1, choices: [{ item: null, groups: ["Side"], extra: 0 }] },
		{ slot: "Drink", qty: 1, choices: [{ item: "LARGE", groups: [], extra: 10 }, { item: null, groups: ["Drink"], extra: 0 }] },
	],
};

function open(t, type = "Takeaway") {
	const f = t.floor;
	f.floor = { can_order: 1 };
	f.menu = { items: [BURGER, FRIES, COLA, LARGE], offers: [COMBO], groups: [] };
	f.order = { name: "ORD-1", order_type: type, status: "Open", items: [], net_total: 0 };
	return f;
}
const pick = (item, slot, extra = 0, more = {}) => ({ item, slot, extra, ...more });

test("each dish has its share of the price, and they go in one change", () => {
	const t = load(() => "silent");
	const f = open(t);
	f.add_combo(COMBO, [pick(BURGER, "Sandwich"), pick(FRIES, "Side"), pick(COLA, "Drink")], 1);
	// 185 over 150, 45 and 35: 120.65, 36.20 and 28.15.
	assert.deepEqual(f.order.items.map((d) => d.amount), [120.65, 36.2, 28.15]);
	assert.equal(f.order.net_total, 185);
	assert.equal(new Set(f.order.items.map((d) => d.combo)).size, 1);
	const job = t.outbox().find((j) => j.method === "add_items");
	assert.deepEqual(
		plain(job.args.items.map((i) => [i.item_code, i.qty, i.combo, i.slot, i.combo_qty])),
		[["BURGER", 1, "Burger Meal", "Sandwich", 1], ["FRIES", 1, "Burger Meal", "Side", 1], ["COLA", 1, "Burger Meal", "Drink", 1]]
	);
	t.done();
});

test("two of it, a dearer choice and a priced option", () => {
	const t = load(() => "silent");
	const f = open(t);
	f.add_combo(COMBO, [pick(BURGER, "Sandwich", 0, { modifiers: [{ group: "Extras", option: "Cheese" }], options_text: "Cheese", options_price: 15 }), pick(FRIES, "Side"), pick(LARGE, "Drink", 10)], 2);
	assert.equal(f.order.net_total, 2 * (185 + 10 + 15));
	assert.deepEqual(f.order.items.map((d) => d.qty), [2, 2, 2]);
	t.done();
});

test("never above what its dishes cost on the menu", () => {
	const t = load(() => "silent");
	const f = open(t);
	f.add_combo({ ...COMBO, set_price: 300 }, [pick(BURGER, "Sandwich"), pick(FRIES, "Side"), pick(COLA, "Drink")], 1);
	assert.equal(f.order.net_total, 230);
	t.done();
});

test("a dish tapped does not join a combo's line", () => {
	const t = load(() => "silent");
	const f = open(t);
	f.add_combo(COMBO, [pick(BURGER, "Sandwich"), pick(FRIES, "Side"), pick(COLA, "Drink")], 1);
	f.tap_item(COLA);
	assert.equal(f.order.items.length, 4);
	assert.equal(f.order.net_total, 220);
	t.done();
});

test("one dish taken off takes the whole combo, and its change still waiting goes too", () => {
	const t = load(() => "silent");
	const f = open(t);
	f.offline = true; // nothing is on its way
	f.drain = () => Promise.resolve();
	f.tap_item(FRIES);
	f.add_combo(COMBO, [pick(BURGER, "Sandwich"), pick(FRIES, "Side"), pick(COLA, "Drink")], 1);
	t.confirm_all();
	f.remove_combo(f.order.items[2]);
	assert.deepEqual(f.order.items.map((d) => [d.item_code, d.combo]), [["FRIES", undefined]]);
	assert.equal(f.order.net_total, 45);
	assert.deepEqual(plain(t.outbox().map((j) => j.args.items)), [[{ item_code: "FRIES", qty: 1 }]]);
	t.done();
});

test("picking: one takes the other's place, a full choice gives one back", () => {
	const t = load(() => "silent");
	assert.deepEqual(plain(t.combo_pick(["A"], "B", 1)), ["B"]);
	assert.deepEqual(plain(t.combo_pick(["A"], "A", 3)), ["A", "A"]);
	assert.deepEqual(plain(t.combo_pick(["A", "B", "A"], "A", 3)), ["A", "B"]);
	assert.deepEqual(plain(t.combo_pick(["A", "B"], "C", 2)), ["A", "B"]);
	t.done();
});

test("on the menu for its order types, each choice with the dishes it may be", () => {
	const t = load(() => "silent");
	let f = open(t);
	assert.deepEqual(f.combos_now().map((c) => c.name), ["Burger Meal"]);
	assert.deepEqual(plain(f.combo_slots(COMBO).map((s) => s.items.map((i) => i.item_code))), [["BURGER"], ["FRIES"], ["COLA", "LARGE"]]);
	f = open(t, "Delivery");
	assert.equal(f.combos_now().length, 0);
	t.done();
});
