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
	const ctx = { frappe: { pages: { "resto-prices": {} } }, flt: (v) => Number(v) || 0, cint: (v) => parseInt(v, 10) || 0 };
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
