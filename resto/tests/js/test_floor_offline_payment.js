// A bill paid on the device while the server is away (D-377): the money is taken once, the payment is
// never discarded, and the server bills it once, after the order's other changes.
//   node apps/resto/resto/tests/js/test_floor_offline_payment.js
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { load, tick } = require("./floor_harness");

const PAY = "settle_offline";
const MODES = [
	{ mode_of_payment: "Cash", type: "Cash", default: 1 },
	{ mode_of_payment: "Card", type: "Bank", default: 0 },
];
const dish = (v) => ({ name: "L1", item_code: "SOUP", item_name: "Soup", qty: 2, rate: 50, amount: 100, kitchen_status: "Sent", ...v });

// A failed test stops its timers too, so the run ends.
const made = [];
test.afterEach(() => made.splice(0).forEach((t) => t.done()));

function setup(server, floor) {
	const t = load(server);
	made.push(t);
	const $el = new Proxy(function () {}, { get: () => $el, apply: () => $el });
	t.floor.$order = $el;
	const f = t.floor;
	f.floor = {
		full_offline: 1,
		can_order: 1,
		roles: { cashier: 1 },
		halls: [{ tables: [{ name: "T1", status: "free" }, { name: "T2", status: "occupied", order: { name: "ORD-1" } }] }],
		orders: [{ name: "ORD-2", order_type: "Takeaway" }],
		user_name: "Cashier",
		service_percent: {},
		delivery_fee: 0,
		receipt_mode: "auto",
		payment_modes: MODES,
		bill_rules: { taxes: [], exact: 1, disable_rounded_total: 1 },
		...floor,
	};
	f.menu = { groups: [], items: [] };
	f.render_order = () => {};
	f.render_floor = () => {};
	f.refresh = () => {};
	f.close_order = () => (f.order = null);
	f.offline = true;
	return t;
}
const real = (v) => ({ name: "ORD-1", order_type: "Dine In", resto_table: "T2", guests: 2, net_total: 100, items: [dish()], ...v });
// The payment card, without its window: the bill it was given is paid in cash.
const pay_with = (f, amount, free) => {
	f.pay = (lines, customer, bill) => {
		f._bill = bill;
		f.take_here(f.order, bill, [{ mode_of_payment: "Cash", amount }, { mode_of_payment: "Card", amount: 0 }], "req1", free);
	};
};
const tables = (f) => f.floor.halls[0].tables;
const settle = async (t) => {
	for (let i = 0; i < 6; i++) await tick();
	await t.floor.drain();
};

test("an order known to the server is paid here: receipt printed, table paid, billed once the server answers", async () => {
	let online = false;
	const t = setup((method) => (online ? (method === PAY ? { message: { order: "ORD-1", sales_invoice: "INV-1", review: 0 } } : "ok") : 0));
	const f = t.floor;
	f.order = real();
	pay_with(f, 120);
	await f.action("pay");
	assert.equal(f._bill.payable, 100);
	assert.equal(f._bill.here, 1);
	assert.equal(f.order, null);
	assert.equal(t.seen.printed.length, 1);
	assert.match(t.seen.printed[0], /Receipt, printed without a connection/);
	assert.match(t.seen.printed[0], />20</, "the change");
	const job = t.outbox().at(-1);
	assert.match(job.method, /settle_offline$/);
	assert.deepEqual([job.op, job.ok, job.kept, job.off], ["req1", 1, 1, 1]);
	assert.deepEqual([job.args.order, job.args.expected, job.args.request_id, job.args.free_table], ["ORD-1", 100, "req1", 0]);
	const t2 = tables(f)[1];
	assert.deepEqual([t2.status, t2.order, t2.paid.name, t2.paid.here], ["paid", null, "ORD-1", 1]);

	// The floor read again before the payment arrived: still shown paid.
	f.floor.halls[0].tables[1] = { name: "T2", status: "occupied", order: { name: "ORD-1" } };
	f.apply_temps();
	assert.equal(tables(f)[1].status, "paid");

	online = true;
	t.seen.calls.length = 0;
	await settle(t);
	t.done();
	assert.equal(t.seen.calls.filter((c) => c.method === PAY).length, 1);
	assert.equal(t.outbox().length, 0);
	assert.deepEqual(Object.keys(f._paid_here), []);
	assert.ok(t.seen.alerts.some((a) => /1 payment/.test(a)));
});

test("a temporary order paid here: made, its dishes, its kitchen paper, then its payment, all to the real order", async () => {
	let online = false;
	const t = setup((method) => {
		if (!online) return 0;
		if (method === "sync_offline_order") return { message: { synced: "ORD-9", order_no: 12, review: 0 } };
		if (method === PAY) return { message: { order: "ORD-9", sales_invoice: "INV-9", review: 0 } };
		return "ok";
	});
	const f = t.floor;
	f.new_temp({ order_type: "Takeaway" });
	const temp = f.order.name;
	f.order.items.push(dish({ kitchen_status: "Not Sent", _pending: 1 }));
	f.order.net_total = 100;
	await f.sync_call("add_items", { order: temp, items: [{ item_code: "SOUP", qty: 2 }] }, "2 × Soup");
	pay_with(f, 100);
	await f.action("pay");
	assert.equal(t.outbox().length, 2, "not before its dishes went to the kitchen");
	await f.action("send");
	await f.action("pay");
	assert.equal(f.floor.orders.some((o) => o.name === temp), false, "off the floor's list");
	assert.ok(t.outbox().every((j) => j.ok));
	assert.ok(t.outbox().slice(0, 2).every((j) => j.kept), "what was paid for is never discarded");

	online = true;
	t.seen.calls.length = 0;
	await settle(t);
	t.done();
	assert.deepEqual(t.seen.calls.map((c) => [c.method, c.args.order]), [
		["sync_offline_order", temp],
		["add_items", "ORD-9"],
		["send_to_kitchen", "ORD-9"],
		[PAY, "ORD-9"],
	]);
	assert.deepEqual([Object.keys(f._temps), Object.keys(f._paid_here)], [[], []]);
});

test("a payment the server could not bill is said with its reason, and not lost", async () => {
	let online = false;
	const t = setup((method) => (online ? (method === PAY ? { message: { order: "ORD-1", review: 1, message: "The bill on the server is 120" } } : "ok") : 0));
	const f = t.floor;
	f.order = real();
	pay_with(f, 100);
	await f.action("pay");
	online = true;
	await settle(t);
	t.done();
	assert.ok(t.seen.msgs.some((m) => /was not billed/.test(m) && /The bill on the server is 120/.test(m)));
	assert.equal(t.outbox().length, 0);
	assert.deepEqual(Object.keys(f._paid_here), []);
});

test("an order the server will not make: the money taken for it is listed on its own", async () => {
	let online = false;
	const t = setup((method) => (!online ? 0 : method === "sync_offline_order" ? "refuse" : "ok"));
	const f = t.floor;
	f.new_temp({ order_type: "Takeaway" });
	const temp = f.order.name;
	f.order.items.push(dish());
	pay_with(f, 100);
	await f.action("pay");
	online = true;
	await settle(t);
	for (let i = 0; i < 6; i++) await tick();
	t.done();
	const logged = t.seen.calls.filter((c) => c.method === "log_refused");
	assert.equal(logged.length, 2);
	const money = logged.find((c) => /settle_offline$/.test(c.args.method));
	assert.equal(money.args.order, temp);
	assert.equal(JSON.parse(money.args.details).expected, 100);
	assert.equal(t.seen.calls.some((c) => c.method === PAY), false);
});

test("the table is freed here, and with the payment on the server", async () => {
	const t = setup(() => 0);
	const f = t.floor;
	f.order = real();
	pay_with(f, 100);
	await f.action("pay");
	f.open_table(tables(f)[1]);
	const d = t.seen.dialogs.at(-1);
	d.opts.primary_action();
	t.done();
	assert.equal(tables(f)[1].status, "free");
	assert.equal(t.outbox().at(-1).args.free_table, 1);
	await f.load_order("ORD-1");
	assert.ok(t.seen.alerts.some((a) => /billed once the server answers/.test(a)), "not opened again");
	assert.equal(f.order, null);
});

test("discarding the changes not sent keeps a payment", async () => {
	const t = setup(() => 0);
	const f = t.floor;
	f.order = real();
	pay_with(f, 100);
	await f.action("pay");
	f.show_pending();
	t.seen.dialogs.at(-1).opts.secondary_action();
	t.done();
	assert.equal(t.outbox().length, 1);
	assert.ok(t.seen.alerts.some((a) => /Payments taken on this device are kept/.test(a)));
});

test("who may not take money, or with no methods read: it waits for the server", async () => {
	for (const floor of [{ roles: { waiter: 1 } }, { payment_modes: [] }, { full_offline: 0 }]) {
		const t = setup(() => 0, floor);
		const f = t.floor;
		f.order = real();
		let opened = 0;
		f.pay = () => opened++;
		t.set_outbox([{ op: "x", method: "update_line", args: { order: "ORD-1" }, ok: 1, at: Date.now() }]);
		await f.action("pay");
		t.done();
		assert.equal(opened, 0);
		assert.equal(f.order.name, "ORD-1");
	}
});

test("connected: the bill comes from the server; no answer to it, and it is paid here", async () => {
	const t = setup(() => 0);
	const f = t.floor;
	f.offline = false;
	f.order = real();
	const asked = [];
	f.pay = async (lines, customer, here) => {
		asked.push(!!here);
		if (!here) throw { network: true };
	};
	await f.action("pay");
	t.done();
	assert.deepEqual(asked, [false, true]);
});

// The floor as the server answers it, with one table and one takeaway open.
const floor_answer = (marks) => ({
	...{ full_offline: 1, can_order: 1, roles: { cashier: 1 } },
	halls: [{ tables: [{ name: "T2", order: { name: "ORD-1", modified: marks[0] } }, { name: "T3" }] }],
	orders: [{ name: "ORD-2", modified: marks[1] }, { name: "ORD-3", staff_meal: 1, modified: "x" }],
});

test("the open orders are kept on the cashier's device, only the changed ones read again", async () => {
	const t = setup((method, args) =>
		method === "open_orders" ? { message: JSON.parse(args.names).map((name) => ({ ...real({ name }), modified: "m" })) } : "ok"
	);
	const f = t.floor;
	f.offline = false;
	const asked = () => t.seen.calls.filter((c) => c.method === "open_orders").map((c) => JSON.parse(c.args.names));
	await f.keep_orders(floor_answer(["1", "1"]));
	assert.deepEqual(asked(), [["ORD-1", "ORD-2"]]);
	f._kept_read = 0;
	await f.keep_orders(floor_answer(["1", "1"]));
	assert.equal(asked().length, 1, "nothing changed, nothing read");
	await f.keep_orders(floor_answer(["1", "2"]));
	assert.deepEqual(asked().at(-1), ["ORD-2"]);
	await f.keep_orders(floor_answer(["1", "3"]));
	assert.equal(asked().length, 2, "at most every ten seconds");
	const left = floor_answer(["1", "2"]);
	left.orders = [];
	await f.keep_orders(left);
	assert.deepEqual(Object.keys(f._kept), ["ORD-1"], "a closed order goes");
	// A waiter's device, or full offline mode off: nothing is read.
	f._kept = {};
	f._kept_read = 0;
	f.floor.roles = { waiter: 1 };
	await f.keep_orders(floor_answer(["1", "1"]));
	f.floor.roles = { cashier: 1 };
	await f.keep_orders({ ...floor_answer(["1", "1"]), full_offline: 0 });
	t.done();
	assert.equal(asked().length, 2);
});

test("a table seated before the connection was lost is opened, added to, left, opened again and paid here", async () => {
	const t = setup(() => 0);
	const f = t.floor;
	f._kept = { "ORD-1": { order: real(), mark: "1", at: Date.now() - 300000 } };
	f.close_order = function () {
		if (this.offline) this.keep_order(this.order);
		this.order = null;
	};
	await f.load_order("ORD-1");
	assert.equal(f.order.name, "ORD-1");
	assert.ok(t.seen.alerts.some((a) => /5 min ago/.test(a)));
	f.order.items.push(dish({ name: "__new_1", amount: 50, qty: 1 }));
	await f.sync_call("add_items", { order: "ORD-1", items: [{ item_code: "SOUP", qty: 1 }] });
	f.close_order();
	await f.load_order("ORD-1");
	assert.equal(f.order.items.length, 2, "what was added here is still on it");
	pay_with(f, 150);
	await f.action("pay");
	t.done();
	assert.equal(f._bill.payable, 150);
	assert.equal(f._kept["ORD-1"], undefined);
	assert.equal(t.outbox().at(-1).args.expected, 150);
});

test("no answer to opening an order, before the screen knew: the kept one opens; none kept, the error stands", async () => {
	const t = setup(() => 0);
	const f = t.floor;
	f.offline = false;
	f._kept = { "ORD-1": { order: real(), mark: "1", at: Date.now() } };
	await f.load_order("ORD-1");
	assert.equal(f.order.name, "ORD-1");
	f.order = null;
	await assert.rejects(f.load_order("ORD-7"));
	t.done();
});

test("the shift is not closed over payments not billed yet", async () => {
	const t = setup(() => 0);
	const f = t.floor;
	f.order = real();
	pay_with(f, 100);
	await f.action("pay");
	await f.close_shift();
	t.done();
	assert.ok(t.seen.msgs.some((m) => /close the shift once they are/.test(m)));
});
