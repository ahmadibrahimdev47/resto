// The lock screen while the server is away (D-379): opened by the PIN that last opened it through the
// server, kept on this device as a salted digest; a server that answers always decides.
//   node apps/resto/resto/tests/js/test_floor_offline_lock.js
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./floor_harness");

function setup(server, floor) {
	const t = load(server);
	t.floor.floor = { full_offline: 1, screen_lock: 1, has_pin: 1, roles: { cashier: 1 }, ...floor };
	return t;
}
const PIN = "4321";

test("the PIN that opened the screen opens it with no connection, never kept as typed", async () => {
	let online = true;
	const t = setup((m, args) => (!online ? 0 : { message: { ok: args.pin === PIN ? 1 : 0, message: "wrong" } }));
	const f = t.floor;
	assert.equal((await f.check_lock_pin("1111")).ok, 0);
	assert.equal(f.can_unlock_here(), false, "a wrong PIN is not kept");
	assert.equal((await f.check_lock_pin(PIN)).ok, 1);
	assert.equal(f.can_unlock_here(), true);
	assert.doesNotMatch(t.stored("resto_lock_pin|waiter@example.com"), /4321/);

	online = false;
	// Before the screen knew, then once it does.
	for (const offline of [false, true]) {
		f.offline = offline;
		assert.equal((await f.check_lock_pin("9999")).ok, 0);
		assert.equal((await f.check_lock_pin(PIN)).ok, 1);
	}
	t.done();
});

test("five wrong tries with no connection: a wait, the right PIN too", async () => {
	let online = true;
	const t = setup(() => (online ? { message: { ok: 1 } } : 0));
	const f = t.floor;
	await f.check_lock_pin(PIN);
	online = false;
	f.offline = true;
	for (let i = 0; i < 5; i++) assert.equal((await f.check_lock_pin("0000")).ok, 0);
	const r = await f.check_lock_pin(PIN);
	assert.equal(r.ok, 0);
	assert.match(r.message, /Too many wrong tries/);
	t.done();
});

test("a session that ended, or a refusal, is not got round on the device", async () => {
	let answer = { message: { ok: 1 } };
	const t = setup(() => answer);
	const f = t.floor;
	await f.check_lock_pin(PIN);
	for (const status of [401, 403, "refuse"]) {
		answer = status;
		await assert.rejects(f.check_lock_pin(PIN));
	}
	answer = { message: { ok: 0, logout: 1, message: "locked" } };
	assert.equal((await f.check_lock_pin(PIN)).logout, 1);
	assert.equal(f.can_unlock_here(), false, "dropped with the sign-out");
	t.done();
});

test("full offline mode off: nothing kept, the server only", async () => {
	let online = true;
	const t = setup(() => (online ? { message: { ok: 1 } } : 0), { full_offline: 0 });
	const f = t.floor;
	await f.check_lock_pin(PIN);
	assert.equal(t.stored("resto_lock_pin|waiter@example.com"), null);
	online = false;
	await assert.rejects(f.check_lock_pin(PIN));
	f.offline = true;
	let shown = 0;
	f.show_lock = () => shown++;
	await f.lock();
	t.done();
	assert.equal(shown, 0, "not locked: it could not be opened again");
	assert.ok(t.seen.msgs.some((m) => /the screen locks when the connection is back/.test(m)));
});

test("locked with no connection, the changes waiting stay on the device", async () => {
	let online = true;
	const t = setup(() => (online ? { message: { ok: 1 } } : 0));
	const f = t.floor;
	await f.check_lock_pin(PIN);
	online = false;
	f.offline = true;
	t.set_outbox([{ op: "x", method: "update_line", args: { order: "ORD-1" }, at: Date.now() }]);
	let shown = 0;
	f.show_lock = () => shown++;
	await f.lock();
	t.done();
	assert.equal(shown, 1);
	assert.equal(t.outbox().length, 1);
});
