// A price typed or pasted in the price grid (D-299): Arabic digits and separators read as numbers,
// an empty cell is no price, anything else is not a price.
//   node apps/resto/resto/tests/js/test_price_grid_parse.js
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

function grid() {
	const src = fs.readFileSync(path.join(__dirname, "../../resto/page/resto_prices/resto_prices.js"), "utf8");
	const ctx = { frappe: { pages: { "resto-prices": {} } }, flt: (v) => Number(v) || 0, cint: (v) => parseInt(v, 10) || 0, __: (s) => s };
	vm.createContext(ctx);
	vm.runInContext(`${src}\nthis.RestoPrices = RestoPrices;`, ctx);
	return ctx.RestoPrices;
}

test("numbers in either digits; empty is no price; words are not a price", () => {
	const G = grid();
	assert.equal(G.parse("45"), 45);
	assert.equal(G.parse(" 1,250.50 "), 1250.5);
	assert.equal(G.parse("٤٥"), 45);
	assert.equal(G.parse("١٢٫٥"), 12.5);
	assert.equal(G.parse(""), null);
	assert.equal(G.parse("  "), null);
	assert.ok(Number.isNaN(G.parse("بطاطس")));
	assert.ok(Number.isNaN(G.parse("-5")));
	assert.ok(Number.isNaN(G.parse("12abc")));
	assert.ok(G.same(10, 10.001) && !G.same(10, null) && G.same(null, null));
	assert.equal(G.show(12.5), "12.5");
});

// jQuery's toggleClass(name, state) flips the class when state is not a boolean.
function cell() {
	const classes = new Set();
	const td = {
		toggleClass(name, state) {
			const on = typeof state === "boolean" ? state : !classes.has(name);
			on ? classes.add(name) : classes.delete(name);
			return td;
		},
		removeClass: () => td,
		removeAttr: () => td,
	};
	let value = "";
	let title = "";
	const input = {
		attr(name, v) {
			if (name === "data-r" || name === "data-c") return "0";
			if (v === undefined) return title;
			title = v;
			return input;
		},
		val(v) {
			if (v === undefined) return value;
			value = v;
			return input;
		},
		closest: () => td,
	};
	return { input, classes, title: () => title };
}

function page(G, col, was) {
	const p = Object.create(G.prototype);
	p.cols = [{ type: "price", ...col }];
	p.items = [{ prices: { [col.price_list]: was } }];
	p.state = () => {};
	return p;
}

test("typing in a list of an order type never marks a good price red", () => {
	const G = grid();
	for (const base of [0, undefined, false]) {
		const c = cell();
		const p = page(G, { price_list: "Delivery", base }, null);
		for (const typed of ["9", "99", "999", "5", "", "45.5", "٣٠"]) {
			c.input.val(typed);
			p.changed(c.input);
			assert.equal(c.classes.has("rp-bad"), false, `"${typed}" with base=${base}`);
			assert.equal(c.classes.has("rp-dirty"), typed !== "", `"${typed}" dirty`);
		}
		c.input.val("abc");
		p.changed(c.input);
		assert.ok(c.classes.has("rp-bad") && !c.classes.has("rp-dirty"));
		c.input.val("12");
		p.changed(c.input);
		assert.ok(!c.classes.has("rp-bad") && c.classes.has("rp-dirty"));
	}
});

test("the base list cannot be emptied; its saved price typed again is not a change", () => {
	const G = grid();
	const c = cell();
	const p = page(G, { price_list: "Base", base: 1 }, 40);
	c.input.val("");
	p.changed(c.input);
	assert.ok(c.classes.has("rp-bad"));
	assert.equal(c.title(), "The base list needs a price");
	c.input.val("40");
	p.changed(c.input);
	assert.ok(!c.classes.has("rp-bad") && !c.classes.has("rp-dirty"));
	assert.equal(c.title(), "");
});
