// Full offline mode (D-360): the cashier's floor screen opens even while the server cannot be
// reached (the server machine restarting, hung or being updated). Served from
// /api/method/resto.resto.offline.service_worker with Service-Worker-Allowed: / and registered by
// the floor screen only while Resto Settings has Full Offline Mode on.
//
// Network first, always: while the server answers, nothing is served from here. A page of the
// desk (/desk/…), and the files it loads (/assets/…, /files/…), are kept as they came; when the
// server gives no answer (or 502/503/504, a server that is down behind its proxy), the copy kept
// is served. API calls are never kept: the floor screen keeps its own data (IndexedDB).
//
// The desk is at /desk (Frappe v16); the server sends its older address /app/… there. A navigation's
// redirect comes back unfollowed here: it goes to the browser as it is, and the browser asks for the
// page itself next. With no answer, /app/… is sent to the same page under /desk, and the addresses a
// device is usually opened on (/ and /restaurant, which only lead to the desk) to the floor.

const CACHE = "resto-offline-v2";
const SHELL = "/desk";
const FLOOR = "/desk/resto-floor";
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

const under = (path, root) => path === root || path.startsWith(`${root}/`);

// The desk page that stands for a navigation while the server gives no answer: itself for one of the
// desk's own, another address to go to, or null for a page this worker leaves alone.
function offline_path(path) {
	if (under(path, "/desk")) return path;
	if (under(path, "/app")) return `/desk${path.slice(4)}`;
	if (["/", "/restaurant", "/apps"].includes(path)) return FLOOR;
	return null;
}

// A page always comes from the server, never from the browser's own cache: Frappe lets it keep a website
// page (such as /) for hours, and with no connection that old page would open in place of the floor.
const FRESH = { cache: "no-store" };

const down = (res) => !res || [502, 503, 504].includes(res.status);

// The server's answer. One slower than WAIT_MS is given up for the copy kept; with none kept (a new
// device, or new files after an update) the server is waited for, as the browser itself would.
function timed(request, init, copy) {
	return new Promise((resolve, reject) => {
		const t = setTimeout(() => {
			kept(copy).then((found) => found && reject(new Error("timeout")), () => {});
		}, WAIT_MS);
		fetch(request, init).then(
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

async function kept(request) {
	const cache = await caches.open(CACHE);
	return cache.match(request, { ignoreVary: true });
}

async function page(request) {
	const url = new URL(request.url);
	const at = offline_path(url.pathname);
	let res;
	try {
		res = await timed(request, FRESH, SHELL);
		if (down(res)) throw new Error("down");
		// The desk as it really came (not a redirect to the login): every one of its pages is the same
		// page, the address decides what it shows, so one copy does for all.
		if (at === url.pathname && res.ok && !res.redirected && (res.headers.get("content-type") || "").includes("text/html")) {
			const cache = await caches.open(CACHE);
			await cache.put(SHELL, res.clone());
		}
		return res;
	} catch (err) {
		const copy = await kept(SHELL);
		if (copy) return at === url.pathname ? copy : Response.redirect(url.origin + at + url.search, 302);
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
		const res = await timed(request, undefined, request);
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
	if (req.mode === "navigate" && offline_path(url.pathname)) {
		e.respondWith(page(req));
	} else if (url.pathname.startsWith("/assets/") || url.pathname.startsWith("/files/")) {
		e.respondWith(file(req));
	}
});
