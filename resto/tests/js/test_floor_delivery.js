// Delivery areas on the floor screen (D-365): an order made with no connection has its area's fee.
//   node apps/resto/resto/tests/js/test_floor_delivery.js
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./floor_harness");

const FLOOR = { can_order: 1, delivery_fee: 20, delivery_zones: [{ zone: "Near", fee: 15 }, { zone: "Far", fee: 50 }] };

test("the area's fee, else the default one", () => {
	const t = load(() => "silent");
	t.floor.floor = FLOOR;
	assert.equal(t.floor.usual_fee("Far"), 50);
	assert.equal(t.floor.usual_fee(""), 20);
	assert.equal(t.floor.usual_fee("Gone"), 20);
	t.done();
});

test("no areas: no field; an area taken off the list stays on its order", () => {
	const t = load(() => "silent");
	t.floor.floor = { ...FLOOR, delivery_zones: [] };
	assert.equal(t.floor.zone_fields({}).length, 0);
	t.floor.floor = FLOOR;
	assert.deepEqual(Array.from(t.floor.zone_fields({ delivery_zone: "Old" })[0].options, (o) => o.value), ["", "Near", "Far", "Old"]);
	t.done();
});

test("a temporary order takes its area's fee and sends the area", () => {
	const t = load(() => "silent");
	const f = t.floor;
	f.floor = FLOOR;
	f.offline = true;
	f.drain = () => Promise.resolve();
	f.apply_temps = () => {};
	f.open_temp = () => {};
	f.new_temp({ order_type: "Delivery", address: "Street 1", delivery_zone: "Far" });
	const o = Object.values(f._temps)[0];
	assert.equal(o.delivery_fee, 50);
	assert.equal(t.outbox()[0].args.delivery_zone, "Far");
	t.done();
});
