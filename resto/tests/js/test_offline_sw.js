// The service worker of full offline mode (D-360): which pages open with no connection, and from where.
//   node apps/resto/resto/tests/js/test_offline_sw.js
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const ORIGIN = "http://resto.localhost";
const SOURCE = fs.readFileSync(path.join(__dirname, "../../public/js/resto_sw.js"), "utf8");
const html = (body, status = 200) => new Response(body, { status, headers: { "content-type": "text/html; charset=utf-8" } });

// answer(path) is the server: a Response, or a throw for no connection.
function worker(answer) {
	const stores = {};
	const on = {};
	const address = (r) => new URL(typeof r === "string" ? r : r.url, ORIGIN).href;
	const sandbox = {
		URL, Response, Promise, Error, Set, Math, clearTimeout, console,
		setTimeout: (fn, ms) => setTimeout(fn, ms / 1000), // its 8 seconds are 8 ms here
		self: { location: { origin: ORIGIN }, addEventListener: (name, fn) => (on[name] = fn), skipWaiting() {}, clients: { claim() {} } },
		fetch: async (r, init) => answer(new URL(r.url).pathname, init),
		caches: {
			keys: async () => Object.keys(stores),
			delete: async (k) => delete stores[k],
			open: async (k) => {
				const kept = (stores[k] = stores[k] || new Map());
				return {
					put: async (r, res) => void kept.set(address(r), res),
					match: async (r) => kept.get(address(r)) && kept.get(address(r)).clone(),
					keys: async () => [...kept.keys()].map((url) => ({ url })),
					delete: async (r) => kept.delete(address(r)),
				};
			},
		},
	};
	vm.runInNewContext(SOURCE, sandbox);
	return {
		stores,
		on,
		kept: () => Object.values(stores).flatMap((m) => [...m.keys()].map((u) => new URL(u).pathname)),
		// What the worker answers a request with; undefined when it leaves it to the browser.
		go: (where, mode = "navigate", method = "GET") => {
			let out;
			on.fetch({ request: { url: new URL(where, ORIGIN).href, mode, method }, respondWith: (p) => (out = p) });
			return out;
		},
	};
}

function site() {
	const state = { up: true };
	const w = worker((p) => {
		if (!state.up) throw new TypeError("Failed to fetch");
		if (p === "/app" || p.startsWith("/app/")) return { status: 0, ok: false, redirected: false, type: "opaqueredirect", headers: new Headers() };
		return html(`desk`);
	});
	return { state, w };
}

test("after one visit, every address of the desk opens with no connection", async () => {
	const { state, w } = site();
	await w.go("/desk/resto-floor");
	assert.deepEqual(w.kept(), ["/desk"]);
	state.up = false;
	for (const p of ["/desk", "/desk/resto-floor", "/desk/resto/resto-floor", "/desk/resto/resto-floor?x=1"]) {
		const res = await w.go(p);
		assert.equal(res.status, 200, p);
		assert.equal(await res.text(), "desk", p);
	}
});

test("the older address and the ones a device is opened on lead to the desk", async () => {
	const { state, w } = site();
	await w.go("/desk/resto-floor");
	state.up = false;
	for (const [from, to] of [
		["/app/resto-floor", "/desk/resto-floor"],
		["/app/resto-order/ORD-1?a=b", "/desk/resto-order/ORD-1?a=b"],
		["/app", "/desk"],
		["/restaurant", "/desk/resto-floor"],
		["/", "/desk/resto-floor"],
	]) {
		const res = await w.go(from);
		assert.equal(res.status, 302, from);
		assert.equal(res.headers.get("location"), ORIGIN + to, from);
	}
});

test("a redirect goes to the browser as it came, and is never kept", async () => {
	const { w } = site();
	assert.equal((await w.go("/app/resto-floor")).type, "opaqueredirect");
	assert.deepEqual(w.kept(), []);
});

test("only the desk is kept: not the login or the site's own pages", async () => {
	const { w } = site();
	await w.go("/");
	await w.go("/restaurant");
	assert.deepEqual(w.kept(), []);
	for (const p of ["/login", "/desktop", "/application", "/api/method/ping"]) assert.equal(w.go(p), undefined, p);
	assert.equal(w.go("/desk", "navigate", "POST"), undefined);
	assert.equal(w.go("/desk/resto-floor", "cors"), undefined);
});

test("a page the browser itself kept is never taken for the server's answer", async () => {
	const state = { up: true };
	// The browser's cache: / was kept, and answers with no connection unless the request says no.
	const w = worker((p, init) => {
		if (state.up) return html(p);
		if (p === "/" && !(init && init.cache === "no-store")) return html("an old page");
		throw new TypeError("Failed to fetch");
	});
	await w.go("/desk/resto-floor");
	await w.go("/");
	state.up = false;
	const res = await w.go("/");
	assert.equal(res.status, 302);
	assert.equal(res.headers.get("location"), `${ORIGIN}/desk/resto-floor`);
});

test("nothing kept yet: the browser's own error, not a blank page", async () => {
	const { state, w } = site();
	state.up = false;
	await assert.rejects(w.go("/desk/resto-floor"));
});

test("a slow server: the copy when one is kept, else the server is waited for", async () => {
	let slow = true;
	const w = worker(async (p) => {
		if (slow) await new Promise((done) => setTimeout(done, 60));
		return html(`fresh ${p}`);
	});
	// A new device: no copy of the page or of its files.
	assert.equal(await (await w.go("/desk/resto-floor")).text(), "fresh /desk/resto-floor");
	assert.equal(await (await w.go("/assets/a.js", "no-cors")).text(), "fresh /assets/a.js");
	assert.ok(w.kept().includes("/desk"));
	// Kept now: shown at once.
	assert.equal(await (await w.go("/desk/resto-order")).text(), "fresh /desk/resto-floor");
	slow = false;
	assert.equal(await (await w.go("/desk/resto-order")).text(), "fresh /desk/resto-order");
});

test("a proxy that says the server is down gives the copy; a page's own error does not", async () => {
	let status = 200;
	const w = worker(() => html(status === 200 ? "desk" : "error", status));
	await w.go("/desk");
	status = 502;
	assert.equal(await (await w.go("/desk/resto-floor")).text(), "desk");
	status = 403;
	assert.equal((await w.go("/desk/resto-floor")).status, 403);
});

test("the copies of an older worker go when this one starts", async () => {
	const { w } = site();
	w.stores["resto-offline-v1"] = new Map();
	w.stores["another-app"] = new Map();
	let done;
	w.on.activate({ waitUntil: (p) => (done = p) });
	await done;
	assert.deepEqual(Object.keys(w.stores), ["another-app"]);
});
