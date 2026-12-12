// Full offline mode (D-360): an order made with no connection lives on the device under a temporary
// number; once the server answers it is made there first, then its own changes follow to it.
//   node apps/resto/resto/tests/js/test_floor_offline_orders.js
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { load, tick } = require("./floor_harness");

// A floor with full offline mode on, its drawing left out.
function setup(server) {
	const t = load(server);
	const f = t.floor;
	f.floor = { full_offline: 1, can_order: 1, roles: { cashier: 1 }, halls: [{ tables: [{ name: "T1", status: "free" }] }], orders: [], user_name: "Waiter", service_percent: { "Dine In": 12 }, delivery_fee: 0 };
	f.menu = { groups: [], items: [] };
	f.render_order = () => {};
	f.render_floor = () => {};
	f.close_order = () => (f.order = null);
	f.refused = () => {};
	return t;
}

const settle = async (t) => {
	for (let i = 0; i < 6; i++) await tick();
	await t.floor.drain();
};

test("an order made with no connection is made on the server first, then its dishes go to the real order", async () => {
	let online = false;
	const t = setup((method) => {
		if (!online) return 0; // no answer
		if (method === "sync_offline_order") return { message: { synced: "ORD-9", order_no: 12, review: 0 } };
		return "ok";
	});
	const f = t.floor;
	f.offline = true;
	f.new_temp({ order_type: "Dine In", table: "T1", guests: 2 });
	const temp = Object.keys(f._temps)[0];
	assert.match(temp, /^OFF-/);
	assert.equal(f._temps[temp].service_charge_percent, 12);
	// On the floor: the free table is shown taken by it.
	assert.equal(f.floor.halls[0].tables[0].order.name, temp);
	await f.sync_call("add_items", { order: temp, items: [{ item_code: "SOUP", qty: 2 }] }, "2 × Soup");
	assert.deepEqual(t.outbox().map((j) => [j.method, j.args.order, !!j.ok]), [
		["sync_offline_order", temp, true],
		["add_items", temp, true],
	]);

	online = true;
	t.seen.calls.length = 0;
	await settle(t);
	t.done();
	assert.deepEqual(t.seen.calls.map((c) => [c.method, c.args.order]), [
		["sync_offline_order", temp],
		["add_items", "ORD-9"],
	]);
	assert.equal(t.seen.calls[0].args.made_at, "2026-11-25 20:00:00");
	assert.equal(t.outbox().length, 0);
	assert.equal(f._temps[temp], undefined);
	assert.equal(f._synced[temp], "ORD-9");
	assert.equal(f.order.name, "ORD-9");
	assert.ok(t.seen.alerts.some((a) => /1 order/.test(a)), "says the orders were saved");
});

test("an order the server will not make is listed for review and its changes are dropped", async () => {
	const t = setup((method) => (method === "sync_offline_order" ? "refuse" : method === "log_refused" ? "ok" : 0));
	const f = t.floor;
	f.offline = true;
	f.new_temp({ order_type: "Takeaway", customer_name: "Guest" });
	const temp = Object.keys(f._temps)[0];
	f._temps[temp].items.push({ item_code: "SOUP", item_name: "Soup", qty: 1, kitchen_status: "Sent" });
	await f.sync_call("add_items", { order: temp, items: [{ item_code: "SOUP", qty: 1 }] });
	await settle(t);
	t.done();
	const logged = t.seen.calls.find((c) => c.method === "log_refused");
	assert.ok(logged, "the refusal is sent to the server's list");
	assert.equal(logged.args.order, temp);
	assert.match(logged.args.details, /SOUP/);
	assert.deepEqual(JSON.parse(logged.args.details).jobs.map((j) => [j.method, j.args.items]), [["add_items", [{ item_code: "SOUP", qty: 1 }]]]);
	assert.equal(t.outbox().length, 0);
	assert.equal(f._temps[temp], undefined);
	assert.equal(t.seen.msgs.filter((m) => /were not saved/.test(m)).length, 1);
});

test("two orders refused one after the other are told in one window", async () => {
	const t = setup((method) => (method === "sync_offline_order" ? "refuse" : method === "log_refused" ? "ok" : 0));
	const f = t.floor;
	f.offline = true;
	f.new_temp({ order_type: "Takeaway" });
	f.new_temp({ order_type: "Takeaway" });
	await settle(t);
	t.done();
	const said = t.seen.msgs.filter((m) => /were not saved/.test(m));
	assert.equal(said.length, 1);
	assert.match(said[0], /2 order/);
	assert.equal((said[0].match(/<li>/g) || []).length, 2);
});

test("a dish added with no connection is taken off again from the changes waiting, never once printed", async () => {
	const t = setup(() => 0);
	const f = t.floor;
	f.offline = true;
	f.new_temp({ order_type: "Takeaway" });
	const temp = Object.keys(f._temps)[0];
	const o = f._temps[temp];
	const line = { name: "__new_1", item_code: "SOUP", item_name: "Soup", qty: 2, rate: 5, amount: 10, kitchen_status: "Not Sent", _pending: 1 };
	o.items.push(line);
	o.net_total = 10;
	await f.sync_call("add_items", { order: temp, items: [{ item_code: "SOUP", qty: 2 }] });
	f.step_pending(line, -1);
	assert.deepEqual(t.outbox().find((j) => j.method === "add_items").args.items, [{ item_code: "SOUP", qty: 1 }]);
	assert.equal(line.qty, 1);
	f.step_pending(line, -1);
	assert.equal(t.outbox().filter((j) => j.method === "add_items").length, 0, "nothing left to add");
	assert.equal(o.items.length, 0);

	// Printed for the kitchen: it stays.
	const printed = { ...line, name: "__new_2", qty: 1, amount: 5, kitchen_status: "Sent" };
	o.items.push(printed);
	await f.sync_call("add_items", { order: temp, items: [{ item_code: "SOUP", qty: 1 }] }, "", { kept: 1 });
	f.step_pending(printed, -1);
	t.done();
	assert.equal(printed.qty, 1);
	assert.ok(t.seen.alerts.some((a) => /Printed for the kitchen/.test(a)));
});

test("a change made with no connection that the server refuses later is listed for review", async () => {
	let online = false;
	const t = setup((method) => (!online ? 0 : method === "update_line" ? "refuse" : "ok"));
	const f = t.floor;
	f.offline = true;
	await f.sync_call("update_line", { order: "ORD-1", line: "L1", step: 1 }, "+1 × Soup");
	assert.equal(t.outbox()[0].off, 1);
	online = true;
	await settle(t);
	t.done();
	const logged = t.seen.calls.find((c) => c.method === "log_refused");
	assert.ok(logged);
	assert.equal(logged.args.method, "update_line");
	assert.equal(logged.args.label, "+1 × Soup");
});

test("a new order the server was too slow to answer goes on under the same id, so it is made once", async () => {
	const t = setup((method) => (method === "sync_offline_order" ? { message: { synced: "ORD-5", order_no: 5, review: 0 } } : 0));
	const f = t.floor;
	f.open_temp = () => {};
	f.ask_guests({ name: "T1" });
	await t.seen.dialogs[0].opts.primary_action({ guests: 2 });
	await settle(t);
	t.done();
	const asked = t.seen.calls.find((c) => c.method === "create_order").args;
	const sent = t.seen.calls.find((c) => c.method === "sync_offline_order").args;
	assert.ok(asked.offline_id);
	assert.equal(sent.offline_id, asked.offline_id);
	assert.equal(sent.table, "T1");
});
