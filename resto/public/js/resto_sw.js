// Full offline mode (D-360): the cashier's floor screen opens even while the server cannot be
// reached (the server machine restarting, hung or being updated). Served from
// /api/method/resto.resto.offline.service_worker with Service-Worker-Allowed: / and registered by
// the floor screen only while Resto Settings has Full Offline Mode on.
//
// Network first, always: while the server answers, nothing is served from here. A page of the
// desk (/app/…), and the files it loads (/assets/…, /files/…), are kept as they came; when the
// server gives no answer (or 502/503/504, a server that is down behind its proxy), the copy kept
// is served. API calls are never kept: the floor screen keeps its own data (IndexedDB).

const CACHE = "resto-offline-v1";
const SHELL = "/app";
const WAIT_MS = 8000;

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) =>
	e.waitUntil(
		caches
			.keys()
			.then((keys) => Promise.all(keys.filter((k) => k.startsWith("resto-offline-") && k !== CACHE).map((k) => caches.delete(k))))
			.then(() => self.clients.claim())
	)
);

// Signed out on the floor screen: the copies kept for that user go.
self.addEventListener("message", (e) => {
	if (e.data && e.data.type === "resto-offline-clear") e.waitUntil(caches.delete(CACHE));
});

const down = (res) => !res || [502, 503, 504].includes(res.status);

function timed(request) {
	return new Promise((resolve, reject) => {
		const t = setTimeout(() => reject(new Error("timeout")), WAIT_MS);
		fetch(request).then(
			(r) => {
				clearTimeout(t);
				resolve(r);
			},
			(err) => {
				clearTimeout(t);
				reject(err);
			}
		);
	});
}

async function kept(request, fallback) {
	const cache = await caches.open(CACHE);
	return (await cache.match(request, { ignoreVary: true })) || (fallback ? await cache.match(fallback) : undefined);
}

async function page(request) {
	let res;
	try {
		res = await timed(request);
		if (down(res)) throw new Error("down");
		// A page as it really came (not a redirect to the login): kept, and kept as the desk itself.
		if (res.ok && !res.redirected && (res.headers.get("content-type") || "").includes("text/html")) {
			// Every desk page is the same page: one copy, plus the floor's own address.
			const cache = await caches.open(CACHE);
			if (new URL(request.url).pathname.startsWith("/app/resto-floor")) cache.put(request, res.clone());
			cache.put(SHELL, res.clone());
		}
		return res;
	} catch (err) {
		const copy = await kept(request, SHELL);
		if (copy) return copy;
		if (res) return res; // the proxy's own page says the server is down
		throw err;
	}
}

// Each build of the site brings new file names: the oldest copies go past a limit.
const LIMIT = 800;
async function trim(cache) {
	const keys = await cache.keys();
	if (keys.length <= LIMIT) return;
	const keep = new Set([SHELL]);
	await Promise.all(
		keys
			.slice(0, keys.length - Math.floor(LIMIT * 0.75))
			.filter((k) => !keep.has(new URL(k.url).pathname))
			.map((k) => cache.delete(k))
	);
}

async function file(request) {
	try {
		const res = await timed(request);
		if (down(res)) throw new Error("down");
		if (res.ok && res.type === "basic") {
			const cache = await caches.open(CACHE);
			await cache.put(request, res.clone());
			trim(cache);
		}
		return res;
	} catch (err) {
		const copy = await kept(request);
		if (copy) return copy;
		throw err;
	}
}

self.addEventListener("fetch", (e) => {
	const req = e.request;
	if (req.method !== "GET") return;
	const url = new URL(req.url);
	if (url.origin !== self.location.origin) return;
	if (req.mode === "navigate" && (url.pathname === "/app" || url.pathname.startsWith("/app/"))) {
		e.respondWith(page(req));
	} else if (url.pathname.startsWith("/assets/") || url.pathname.startsWith("/files/")) {
		e.respondWith(file(req));
	}
});
