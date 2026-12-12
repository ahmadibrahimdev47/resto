// Kitchen display: tickets of one station (or all), oldest first, with timers.

frappe.pages["resto-kitchen"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Kitchen Display"), single_column: true });
	wrapper.resto_kitchen = new RestoKitchen(page, wrapper);
};

frappe.pages["resto-kitchen"].on_page_show = function (wrapper) {
	wrapper.resto_kitchen && wrapper.resto_kitchen.refresh();
};

class RestoKitchen {
	constructor(page, wrapper) {
		this.page = page;
		this.wrapper = wrapper;
		this.station = localStorage.getItem("resto_kds_station") || "";
		this.known = null;
		this.print_methods = {};
		// The stations this screen prints new tickets for by itself (stations set to print
		// automatically from the browser): kept per browser, so only the computer with the kitchen
		// printer turns it on, and apart from the station shown.
		this.print_stations = [];
		try {
			this.print_stations = JSON.parse(localStorage.getItem("resto_kds_print_stations") || "[]") || [];
		} catch (e) {
			this.print_stations = [];
		}
		this.print_alerts = {};
		// Paused when a print window opened (Chrome not started from the printing shortcut).
		this.paused = false;
		// Printing goes on while another page of the system is shown on this computer.
		this._claim_poll = setInterval(() => this.print_stations.length && !this.paused && this.claim_prints(), 10000);
		this.$refresh = this.page.add_inner_button(__("Refresh"), () => this.refresh_now());
		// Only a kitchen user prints automatically (the server takes the tickets for that role only).
		this.can_autoprint = frappe.user.has_role("Resto Kitchen") || frappe.user.has_role("Resto Manager") || frappe.session.user === "Administrator";
		// Waste for a cancelled dish already made, from its void ticket.
		this.can_post_waste = ["Resto Kitchen", "Resto Cashier", "Resto Manager", "System Manager"].some((r) => frappe.user.has_role(r));
		if (!this.can_autoprint) this.print_stations = [];
		if (this.can_autoprint) {
			this.$autoprint = this.page.add_inner_button(__("Auto Printing: Off"), () => this.toggle_autoprint());
			this.show_autoprint();
		}
		this.page.add_inner_button(__("Today's Tickets"), () => this.day_tickets());
		this.page.add_inner_button(__("Full Screen"), () => document.documentElement.requestFullscreen && document.documentElement.requestFullscreen());
		this.station_field = this.page.add_field({
			fieldname: "station",
			label: __("Station"),
			fieldtype: "Link",
			options: "Resto Kitchen Station",
			default: this.station,
			change: () => {
				this.station = this.station_field.get_value() || "";
				localStorage.setItem("resto_kds_station", this.station);
				this.known = null;
				this.refresh();
			},
		});
		// resto's look (D-344): the tokens on the whole page, its header included; the sold-out strip
		// at the foot of the board.
		$(this.wrapper).addClass("rs rk-page");
		$(this.page.body).html(`<style>${RestoKitchen.css()}</style><div class="rk-prepout"></div><div class="rk-alerts"></div><div class="rk-board"></div><div class="rk-soldout"></div>`);
		this.$prepout = $(this.page.body).find(".rk-prepout");
		// A prepared ingredient ran out (D-327): mark the dishes that use it, or not now.
		this.$prepout.on("click", "[data-prep-show]", () => this.prep_out_show());
		this.$prepout.on("click", "[data-prep-later]", (e) => this.prep_out_dismiss($(e.currentTarget)));
		this.$alerts = $(this.page.body).find(".rk-alerts");
		this.$soldout = $(this.page.body).find(".rk-soldout");
		this.late = 20;
		this.sold_out = { enabled: 0, items: [] };
		// «صنف نفد» (D-326): marks a dish sold out for the rest of the day; a chip puts it back.
		this.$soldout.on("click", "[data-out-add]", () => this.mark_sold_out());
		this.$soldout.on("click", "[data-out]", (e) => this.unmark_sold_out($(e.currentTarget).attr("data-out")));
		this.$board = $(this.page.body).find(".rk-board");
		frappe.realtime.on("resto_update", (d) => {
			if (d && (d.kind === "ticket" || d.kind === "order" || d.kind === "sold_out")) {
				clearTimeout(this._t);
				this._t = setTimeout(() => this.refresh(), 300);
			}
		});
		setInterval(() => this.tick(), 15000);
		// Browsers keep sound off until the screen is touched once; one shared context is resumed then.
		$(document).one("click touchstart keydown", () => this.audio());
		this.poll_seconds = 15;
		this._poll = setInterval(() => this.refresh(), this.poll_seconds * 1000);
		this.refresh();
	}

	// The Refresh button: busy while the tickets are read again, then a short "Updated".
	async refresh_now() {
		const $b = this.$refresh;
		if ($b && $b.prop("disabled")) return;
		if ($b) $b.prop("disabled", true).addClass("rk-busy");
		try {
			await this.refresh();
			frappe.show_alert({ message: __("Updated"), indicator: "green" }, 2);
		} catch (e) {
			// the usual message says why
		} finally {
			if ($b) $b.prop("disabled", false).removeClass("rk-busy");
		}
	}

	refresh() {
		if (!$(this.wrapper).is(":visible")) return Promise.resolve();
		return frappe.call({
			method: "resto.resto.kitchen.kds_data",
			args: { station: this.station },
			callback: (r) => {
				const data = r.message;
				this.offset = frappe.datetime.str_to_obj(data.now) - new Date();
				const names = new Set(data.tickets.filter((t) => t.status === "New").map((t) => t.name));
				if (this.known && [...names].some((n) => !this.known.has(n))) this.beep();
				this.known = names;
				this.tickets = data.tickets;
				this.print_methods = data.print_methods || {};
				this.print_alerts = data.print_alerts || {};
				this.late = data.late_minutes || 20;
				this.sold_out = data.sold_out || { enabled: 0, items: [] };
				this.prep_out = data.prep_out || [];
				this.render_sold_out();
				this.render_prep_out();
				this.drop_stations_not_automatic();
				this.render();
				// On every refresh: it prints what is new and tells the other screens this one prints.
				if (this.print_stations.length && !this.paused) this.claim_prints();
				const seconds = data.refresh_seconds || 15;
				if (seconds !== this.poll_seconds) {
					this.poll_seconds = seconds;
					clearInterval(this._poll);
					this._poll = setInterval(() => this.refresh(), seconds * 1000);
				}
			},
		});
	}

	minutes(since) {
		if (!since) return 0;
		const now = new Date(Date.now() + (this.offset || 0));
		return Math.max(0, Math.floor((now - frappe.datetime.str_to_obj(since)) / 60000));
	}

	tick() {
		this.$board.find("[data-since]").each((i, el) => {
			const m = this.minutes($(el).attr("data-since"));
			$(el).text(this.time_text(m)).closest(".rk-ticket").toggleClass("late", m >= this.late).toggleClass("warn", m >= this.late / 2 && m < this.late);
		});
	}

	// A ticket's age: «late» once past the late minutes of Resto Settings.
	// Past an hour in hours, past a day in days, as the floor shows it.
	time_text(m) {
		const h = Math.floor(m / 60);
		const age = h >= 24 ? __("{0} d {1} h", [Math.floor(h / 24), h % 24]) : h ? __("{0} h {1} min", [h, m % 60]) : __("{0} min", [m]);
		return m >= this.late ? __("Late · {0}", [age], "Resto Kitchen") : age;
	}

	// The order's number of the day, the same on every ticket of the order and on its bill (D-221), and
	// which addition this is ("Addition 2" for the second send); older tickets keep the station number.
	number(t) {
		if (!t.order_no) return t.daily_no ? `<span class="rk-no">#${t.daily_no}</span> ` : "";
		// Its paper, printed on a device with no connection, carries the temporary number (D-362).
		const temp = t.offline_no ? ` <span class="rk-round">${__("Temporary {0}", [frappe.utils.escape_html(t.offline_no)], "Resto Offline")}</span>` : "";
		const round = cint(t.send_round) > 1 ? ` <span class="rk-round">${__("Addition {0}", [t.send_round])}</span>` : "";
		return `<span class="rk-no">${__("Order {0}", [t.order_no], "Resto")}</span>${temp}${round} `;
	}

	render() {
		const esc = frappe.utils.escape_html;
		this.render_alerts();
		if (!this.tickets.length) {
			this.$board.html(`<div class="rk-empty">${__("No tickets")}</div>`);
			return;
		}
		const next = { New: "In Progress", "In Progress": "Ready", Ready: "Served" };
		const label = { New: __("Start", null, "Resto"), "In Progress": __("Ready"), Ready: __("Served") };
		this.$board.html(
			this.tickets
				.map((t) => {
					// The order's number says which order; its name only where there is no number.
					const where = t.table
						? __("Table {0}", [esc(t.table)], "Resto")
						: t.order_no
							? __(t.order_type, null, "Resto")
							: `${__(t.order_type, null, "Resto")} · ${esc(t.order || "")}`;
					const since = t.recalled_at || t.sent_at; // brought back: timed from then
					const m = this.minutes(since);
					const items = t.items
						.map(
							(d) => `<div class="rk-line ${d.voided ? "rk-voided" : ""}"><span class="rk-q rs-num">${d.qty}×</span><div class="rk-ld">
							<span class="rk-iname">${esc(d.item_name)}</span>${d.voided ? ` <span class="rk-vtag">${__("VOID")}</span>` : ""}
							${d.course ? `<span class="rk-course">${__(d.course)}</span>` : ""}
							${d.modifiers_text ? `<div class="rk-mod">${esc(d.modifiers_text)}</div>` : ""}
							${d.sides_text ? `<div class="rk-sides">${d.sides_html || esc(d.sides_text)}</div>` : ""}
							${d.notes ? `<div class="rk-note">✎ ${esc(d.notes)}</div>` : ""}</div></div>`
						)
						.join("");
					const isVoid = t.ticket_type === "Void";
					const method = this.print_methods[t.station];
					const prints = method && method !== "No Printing";
					// Red only where tickets print by themselves; a Print button station often stays on screen.
					const missed = method === "Browser Automatic" || method === "Server Printer" ? "rk-unprinted" : "rk-unprinted-muted";
					const paper = prints
						? `<span class="${t.printed ? "rk-printed" : missed}">${t.printed ? "🖨 " + __("Sent to printer") : "🖨 " + __("Not Printed")}</span>`
						: "";
					const btn =
						t.status === "Served"
							? `<button class="rk-btn" data-s="Ready">${__("Recall")}</button>`
							: isVoid
								? `<button class="rk-btn rk-btn-d" data-s="Served">${__("Seen", null, "Resto")}</button>`
								: `<button class="rk-btn rk-btn-p" data-s="${next[t.status]}">${label[t.status]}</button>`;
					// Recorded only once the connection was back: the kitchen had its paper then (D-382).
					const paper_note =
						t.printed_offline && t.status === "New" && !isVoid && !t.recalled_at
							? `<div class="rk-offline">${__("Its paper was printed with no connection at {0}: check it is not made already.", [esc((frappe.datetime.str_to_user(t.sent_at) || "").split(" ").slice(1).join(" "))], "Resto Offline")}</div>`
							: "";
					const chip = { New: "busy", "In Progress": "busy", Ready: "ready" }[t.status] || "plain";
					return `<div class="rk-ticket s-${t.status.replace(/ /g, "")} ${isVoid ? "void" : ""} ${m >= this.late ? "late" : m >= this.late / 2 ? "warn" : ""}" data-name="${esc(t.name)}">
						<div class="rk-head"><span class="rk-tno">${this.number(t)}<bdi>${where}</bdi></span><span class="rk-time" data-since="${since}">${this.time_text(m)}</span></div>
						<div class="rk-sub">${isVoid ? `<span class="rs-chip rs-chip--void">${__("VOID")}</span>` : `<span class="rs-chip rs-chip--${chip}">${__(t.status, null, "Resto")}</span>`}
							<span>${esc(t.station || "")}${t.waiter ? ` · ${esc(t.waiter)}` : ""}</span> ${paper}</div>
						${paper_note}<div class="rk-lines">${items}</div>
						<div class="rk-actions">${btn}
							${isVoid && this.can_post_waste && (t.items || []).some((d) => d.waste_open) ? `<button class="rk-btn rk-btn-w" data-waste="1">${__("Cooked: Post as Waste")}</button>` : ""}
							<button class="rk-btn" data-print="1">${t.printed ? __("Reprint") : __("Print", null, "Resto")}</button></div>
					</div>`;
				})
				.join("")
		);
		// Start, Ready, Served: the card moves at once and its buttons wait for the server; a refusal
		// puts it back as it was.
		this.$board.find("[data-s]").on("click", (e) => {
			const $btn = $(e.currentTarget);
			if ($btn.prop("disabled")) return;
			const name = $btn.closest(".rk-ticket").attr("data-name");
			const status = $btn.attr("data-s");
			const t = (this.tickets || []).find((x) => x.name === name);
			const was = t && t.status;
			if (t) {
				t.status = status;
				this.render();
			}
			const $card = this.$board.find(`.rk-ticket[data-name="${CSS.escape(name)}"]`).addClass("rk-saving");
			$card.find("button").prop("disabled", true);
			$card.find(".rk-actions").prepend(`<span class="rk-wait">${__("Saving…")}</span>`);
			frappe
				.xcall("resto.resto.kitchen.kds_set_status", { ticket: name, status, seen: was })
				.then(() => this.refresh())
				.catch(() => {
					if (t && t.status === status) t.status = was;
					this.render();
					// Moved meanwhile from the floor (D-295): the server said so; the board shows it now.
					this.refresh();
				});
		});
		this.$board.find("[data-waste]").on("click", (e) => {
			const name = $(e.currentTarget).closest(".rk-ticket").attr("data-name");
			const t = (this.tickets || []).find((x) => x.name === name);
			if (t) this.post_waste(t);
		});
		this.$board.find("[data-print]").on("click", (e) => {
			const btn = $(e.currentTarget);
			this.print_ticket(btn.closest(".rk-ticket").attr("data-name"), 0, btn);
		});
	}

	// A ticket printed on the station's printer, or by this browser. copy: marked as a copy (Today's
	// Tickets), as a ticket printed before always is.
	async print_ticket(name, copy, btn) {
		if (btn && btn.prop("disabled")) return;
		if (btn) btn.prop("disabled", true);
		try {
			const res = (await frappe.xcall("resto.resto.kitchen.kds_print", { ticket: name, copy: copy ? 1 : 0 })) || {};
			if (res.server) return frappe.show_alert({ message: __("Sent to printer"), indicator: "green" });
			resto.print_window_seen = resto.print_slow = false;
			if (!(await resto.print_pages(res.pages || []))) return;
			if (res.copy) return; // a copy leaves the ticket's own printing as it is
			const confirm = () => frappe.xcall("resto.resto.kitchen.kds_printed", { ticket: name }).then(() => this.refresh());
			// A print window can be cancelled: only the cook knows whether the paper came out.
			if (resto.print_slow || resto.print_window_seen) frappe.confirm(__("Did the ticket come out of the printer?"), confirm);
			else confirm();
		} finally {
			if (btn) btn.prop("disabled", false);
		}
	}

	// Today's Tickets: every ticket of the business day of the station shown (or all), newest first,
	// found by the order's number or the table; a copy printed, or brought back to the board.
	day_tickets() {
		const esc = frappe.utils.escape_html;
		const statuses = ["New", "In Progress", "Ready", "Served", "Cancelled"];
		const d = new frappe.ui.Dialog({
			title: __("Today's Tickets"),
			size: "large",
			fields: [
				{ fieldname: "search", fieldtype: "Data", label: __("Order No. or Table"), change: () => load(true) },
				{ fieldtype: "Column Break" },
				{
					fieldname: "status",
					fieldtype: "Select",
					label: __("Status"),
					options: [{ value: "", label: __("All") }, ...statuses.map((v) => ({ value: v, label: __(v, null, "Resto") }))],
					change: () => load(true),
				},
				{ fieldtype: "Section Break" },
				{ fieldname: "list", fieldtype: "HTML" },
			],
		});
		d.$wrapper.find(".modal-content").addClass("rs");
		const $list = d.fields_dict.list.$wrapper;
		let rows = [];
		let seq = 0;
		const draw = (more) => {
			if (!rows.length) return $list.html(`<div class="rk-empty">${__("No tickets")}</div>`);
			const top = $list.find(".rk-day").scrollTop() || 0; // More keeps the place in the list
			$list.html(
				`<div class="rk-day">${rows
					.map((t) => {
						const where = t.table ? __("Table {0}", [esc(t.table)], "Resto") : `${__(t.order_type, null, "Resto")} · ${esc(t.order || "")}`;
						const back = t.ticket_type === "Order" && !["New", "Cancelled"].includes(t.status);
						return `<div class="rk-dayrow s-${t.status.replace(/ /g, "")}" data-name="${esc(t.name)}">
							<div class="rk-daymain"><b>${this.number(t)}${where}</b>
								<div class="rk-sub">${t.ticket_type === "Void" ? `<b>${__("VOID")}</b> · ` : ""}${esc(t.station || "")} · ${__(t.status, null, "Resto")} · ${esc(frappe.datetime.str_to_user(t.sent_at).split(" ").pop() || "")}</div>
								<div class="rk-daydish">${esc((t.dishes || []).join("، "))}</div></div>
							<div class="rk-dayact"><button class="rk-btn rk-sm" data-dprint>${__("Print", null, "Resto")}</button>
								${t.ticket_type === "Order" && t.status === "Ready" ? `<button class="rk-btn rk-sm rk-btn-ok" data-dserve>${__("Served")}</button>` : ""}
								${back ? `<button class="rk-btn rk-sm" data-dback>${__("Recall")}</button>` : ""}</div>
						</div>`;
					})
					.join("")}</div>${more ? `<div class="text-center"><button class="rk-btn rk-sm" data-dmore>${__("More")}</button></div>` : ""}`
			);
			$list.find(".rk-day").scrollTop(top);
			$list.find("[data-dprint]").on("click", (e) => {
				const btn = $(e.currentTarget);
				this.print_ticket(btn.closest(".rk-dayrow").attr("data-name"), 1, btn);
			});
			$list.find("[data-dback]").on("click", (e) => {
				const btn = $(e.currentTarget).prop("disabled", true);
				frappe
					.xcall("resto.resto.kitchen.kds_recall", { ticket: btn.closest(".rk-dayrow").attr("data-name") })
					.then(() => {
						frappe.show_alert({ message: __("Back on the board"), indicator: "green" });
						this.refresh();
						load(true);
					})
					.catch(() => btn.prop("disabled", false));
			});
			// A ready ticket nobody marked served leaves the board after two hours; it is served here (D-277).
			$list.find("[data-dserve]").on("click", (e) => {
				const btn = $(e.currentTarget).prop("disabled", true);
				frappe
					.xcall("resto.resto.kitchen.kds_set_status", { ticket: btn.closest(".rk-dayrow").attr("data-name"), status: "Served" })
					.then(() => {
						frappe.show_alert({ message: __("Served"), indicator: "green" });
						this.refresh();
						load(true);
					})
					.catch(() => btn.prop("disabled", false));
			});
			$list.find("[data-dmore]").on("click", () => load(false));
		};
		const load = (fresh) => {
			const mine = ++seq;
			if (fresh) rows = [];
			const last = rows[rows.length - 1];
			frappe
				.xcall("resto.resto.kitchen.kds_day_tickets", {
					station: this.station || null,
					search: d.get_value("search") || "",
					status: d.get_value("status") || "",
					// The next page: before the last one shown (new tickets do not shift it).
					before_at: last ? last.sent_at : null,
					before_name: last ? last.name : null,
				})
				.then((r) => {
					if (mine !== seq) return; // a newer search answered first
					rows = rows.concat(r.tickets || []);
					draw(r.more);
				});
		};
		d.show();
		load(true);
	}

	show_autoprint() {
		if (!this.$autoprint) return;
		const on = this.print_stations.length > 0 && !this.paused;
		const names = frappe.utils.escape_html(this.print_stations.join("، "));
		this.$autoprint
			.html(
				this.paused
					? `🖨 ${__("Auto Printing: Paused")} (${names})`
					: on
						? `🖨 ${__("Auto Printing: On")} (${names})`
						: `🖨 ${__("Auto Printing: Off")}`
			)
			.toggleClass("rk-autoprint-on", on)
			.toggleClass("rk-autoprint-off", !on);
	}

	drop_stations_not_automatic() {
		// A station renamed, made inactive or set to another printing method is no longer printed here.
		if (!this.print_stations.length || !Object.keys(this.print_methods).length) return;
		const gone = this.print_stations.filter((s) => this.print_methods[s] !== "Browser Automatic");
		if (!gone.length) return;
		this.set_print_stations(this.print_stations.filter((s) => !gone.includes(s)));
		frappe.show_alert({ message: __("This screen no longer prints for: {0}", [frappe.utils.escape_html(gone.join("، "))]), indicator: "orange" }, 10);
	}

	set_print_stations(stations) {
		this.print_stations = stations;
		localStorage.setItem("resto_kds_print_stations", JSON.stringify(stations));
		this.show_autoprint();
	}

	toggle_autoprint() {
		if (this.paused) {
			this.paused = false;
			this.show_autoprint();
			frappe.show_alert({ message: __("Auto Printing resumed"), indicator: "green" });
			this.claim_prints();
			return;
		}
		if (this.print_stations.length) {
			frappe.confirm(__("Stop printing new tickets on this screen? Tickets of these stations will then wait unprinted: {0}", [frappe.utils.escape_html(this.print_stations.join("، "))]), () => {
				this.set_print_stations([]);
				frappe.show_alert({ message: __("This screen no longer prints tickets by itself"), indicator: "orange" });
			});
			return;
		}
		const auto = Object.keys(this.print_methods).filter((s) => this.print_methods[s] === "Browser Automatic");
		if (!auto.length) {
			frappe.msgprint(__("No kitchen station prints automatically from the screen. Set a station's Printing Method to Browser Automatic first."));
			return;
		}
		const d = new frappe.ui.Dialog({
			title: __("This screen prints the tickets of"),
			fields: [
				{
					fieldname: "stations",
					fieldtype: "MultiCheck",
					options: auto.map((s) => ({ label: s, value: s, checked: auto.length === 1 || s === this.station })),
				},
			],
			primary_action_label: __("Start Printing"),
			primary_action: (v) => {
				const chosen = (v.stations || []).filter(Boolean);
				if (!chosen.length) return frappe.msgprint(__("Choose at least one station"));
				d.hide();
				this.set_print_stations(chosen);
				frappe.show_alert({ message: __("This screen now prints the new tickets of: {0}", [frappe.utils.escape_html(chosen.join("، "))]), indicator: "green" });
				this.refresh();
			},
		});
		d.show();
	}

	render_alerts() {
		const esc = frappe.utils.escape_html;
		const al = this.print_alerts || {};
		const parts = [];
		const count = (al.unprinted || []).length;
		// A beep when a ticket newly fails to print: the cook may not be looking at the screen.
		if (count > (this._unprinted || 0)) this.beep();
		this._unprinted = count;
		if (count) {
			const list = al.unprinted
				.map((t) => {
					const where = t.resto_table ? __("Table {0}", [esc(t.resto_table)], "Resto") : `${__(t.order_type, null, "Resto")} ${esc(t.resto_order || "")}`;
					return `${esc(t.station)} ${t.order_no ? __("Order {0}", [t.order_no], "Resto") : t.daily_no ? "#" + t.daily_no : ""} (${where}${t.ticket_type === "Void" ? " · " + __("VOID") : ""})`;
				})
				.join("، ");
			parts.push(
				`<div class="rs-banner rs-banner--err rk-alert" role="alert">⚠ ${__("{0} tickets are not printed", [al.unprinted.length])} — ${list}. ${__("Check the printer and the printing screen, or press Print on the ticket.")}</div>`
			);
		}
		if ((al.no_screen || []).length) {
			parts.push(
				`<div class="rs-banner rs-banner--warn rk-alert" role="status">⚠ ${__("No screen is printing automatically for: {0}. Turn on Auto Printing on the computer with the printer.", [esc(al.no_screen.join("، "))])}</div>`
			);
		}
		this.$alerts.html(parts.join(""));
	}

	post_waste(t) {
		// A cancelled dish the kitchen had already made: its ingredients are posted as waste.
		const open = (t.items || []).filter((d) => d.waste_open && d.order_item);
		const d = new frappe.ui.Dialog({
			title: __("Cooked: Post as Waste"),
			fields: [
				{ fieldname: "help", fieldtype: "HTML", options: `<p class="text-muted">${__("Tick the dishes the kitchen already made: their ingredients are posted as waste.")}</p>` },
				// Nothing ticked by itself: the cook says what was made.
				...resto.cooked_fields(open, (r) => `${frappe.utils.escape_html(r.item_name)} × ${r.qty}`, () => false),
			],
			primary_action_label: __("Post Waste"),
			primary_action: async (v) => {
				const lines = resto.cooked_values(open, v, (r) => r.order_item);
				if (!Object.keys(lines).length) return frappe.msgprint(__("Choose the dishes that were cooked"));
				d.hide();
				try {
					const posted = await frappe.xcall("resto.resto.floor.post_cooked_waste", { order: t.order, lines: JSON.stringify(lines) });
					// A waste that could not be posted was already shown in orange.
					if (Object.values(posted || {}).every(Boolean)) frappe.show_alert({ message: __("Waste posted"), indicator: "green" });
				} finally {
					this.refresh();
				}
			},
		});
		d.show();
	}

	async claim_prints() {
		// One ticket at a time: the server claims it (a second screen never prints it as well), the
		// browser prints it, then the screen confirms it. A ticket claimed but never confirmed (the
		// computer restarted, the network dropped) is offered again after a while, as a reprint.
		if (this._claiming) return;
		this._claiming = true;
		try {
			for (let i = 0; i < 30; i++) {
				const r = await frappe.call({
					method: "resto.resto.kitchen.kds_claim_print",
					args: { stations: JSON.stringify(this.print_stations) },
					freeze: false,
				});
				const t = r.message;
				if (!t) break;
				resto.print_window_seen = resto.print_slow = false;
				const ok = await resto.print_pages(t.pages || []);
				// Two unsure prints in a row, or a long wait, is a print window.
				if (resto.print_window_seen || (resto.print_slow && this._slow_prints)) {
					this._slow_prints = 0;
					// The print window opened: this Chrome was not started from the kitchen printing
					// shortcut. Each ticket would wait for a click, so automatic printing stops; the
					// ticket is not confirmed and shows unprinted on every kitchen screen.
					resto.print_window_seen = false;
					this.paused = true;
					this.show_autoprint();
					frappe.msgprint({
						title: __("Auto Printing paused"),
						indicator: "red",
						message: __("The print window opened, so this browser was not started from the kitchen printing shortcut. Close Chrome, open it from that shortcut, then press the Auto Printing button to resume."),
					});
					break;
				}
				if (!ok) break;
				if (resto.print_slow) {
					// Not sure it reached the printer: not confirmed, so it is offered again later marked
					// as a reprint, never lost.
					this._slow_prints = 1;
					continue;
				}
				this._slow_prints = 0;
				await frappe.call({ method: "resto.resto.kitchen.kds_printed", args: { ticket: t.name }, freeze: false });
			}
		} catch (e) {
			// The next refresh tries again.
		} finally {
			this._claiming = false;
		}
	}

	audio() {
		try {
			if (!this._audio) this._audio = new (window.AudioContext || window.webkitAudioContext)();
			if (this._audio.state === "suspended") this._audio.resume();
		} catch (e) {
			this._audio = null;
		}
		return this._audio;
	}

	beep() {
		try {
			const ctx = this.audio();
			if (!ctx) return;
			const osc = ctx.createOscillator();
			osc.frequency.value = 880;
			osc.connect(ctx.destination);
			osc.start();
			osc.stop(ctx.currentTime + 0.25);
		} catch (e) {
			// no sound available
		}
	}

	// The dishes sold out today (D-326): a chip each, and «صنف نفد» for whoever may mark them.
	render_sold_out() {
		const so = this.sold_out || {};
		if (!so.enabled || (!so.items.length && !so.can_mark)) return this.$soldout.empty();
		const esc = frappe.utils.escape_html;
		const chips = so.items
			.map(
				(i) => `<button class="rs-chip rs-chip--void rk-out" data-out="${esc(i.item_code)}" ${so.can_mark ? "" : "disabled"} title="${esc(__("Marked by {0}", [i.marked_by]))}">
					${esc(i.item_name)}${so.can_mark ? " ✕" : ""}</button>`
			)
			.join("");
		this.$soldout.html(`<b>${__("Sold Out Today")}</b>${chips || `<span class="rk-out-none">${__("No dish is sold out", null, "Resto Sold Out")}</span>`}
			${so.can_mark ? `<button class="rk-btn rk-sm" data-out-add="1">${__("Sold Out Today")}</button>` : ""}`);
	}

	// One short line however many ran out (D-330); «عرض» lists them.
	render_prep_out() {
		const list = this.prep_out || [];
		this.$prepout.html(
			list.length
				? `<div class="rs-banner rs-banner--warn rk-alert rk-prep" role="status"><div>${resto.prep_out.summary(list)}</div>
				<div class="rk-prep-btns"><button class="rk-btn rk-sm" data-prep-later="1">${__("Not Now", null, "Resto Sold Out")}</button>
				<button class="rk-btn rk-sm rk-btn-p" data-prep-show="1">${__("Show", null, "Resto Sold Out")}</button></div></div>`
				: ""
		);
	}

	prep_out_show() {
		resto.prep_out.dialog(this.prep_out || [], {
			can_mark: this.sold_out && this.sold_out.can_mark,
			station: this.station,
			on_answer: (prep_item, state) => {
				if (state) this.sold_out = state;
				this.prep_out = (this.prep_out || []).filter((p) => p.prep_item !== prep_item);
				this.render_sold_out();
				this.render_prep_out();
			},
		});
	}

	async prep_out_dismiss($b) {
		if ($b.prop("disabled")) return;
		$b.prop("disabled", true);
		try {
			await resto.prep_out.dismiss_all(this.prep_out || []);
			this.prep_out = [];
			this.render_prep_out();
		} finally {
			$b.prop("disabled", false);
		}
	}

	async mark_sold_out() {
		const data = await frappe.xcall("resto.resto.sold_out.get_state", { station: this.station || null });
		const out = new Set((data.items || []).map((i) => i.item_code));
		const options = (data.menu || []).filter((i) => !out.has(i.item_code)).map((i) => ({ value: i.item_code, label: i.item_name }));
		const d = new frappe.ui.Dialog({
			title: __("Sold Out Today"),
			fields: [
				{ fieldname: "item_code", fieldtype: "Autocomplete", label: __("Dish"), options, reqd: 1 },
				{ fieldname: "help", fieldtype: "HTML", options: `<p class="text-muted">${__("The floor cannot add it until the next business day starts, or until it is put back.", null, "Resto Sold Out")}</p>` },
			],
			primary_action_label: __("Mark Sold Out", null, "Resto Sold Out"),
			primary_action: async (v) => {
				d.disable_primary_action();
				try {
					this.sold_out = await frappe.xcall("resto.resto.sold_out.set_sold_out", { item_code: v.item_code, out: 1 });
					d.hide();
					this.render_sold_out();
				} finally {
					d.enable_primary_action();
				}
			},
		});
		d.show();
	}

	unmark_sold_out(item_code) {
		const i = (this.sold_out.items || []).find((x) => x.item_code === item_code);
		if (!i || !this.sold_out.can_mark) return;
		frappe.confirm(__("Put {0} back on the menu?", [`<b>${frappe.utils.escape_html(i.item_name)}</b>`], "Resto Sold Out"), async () => {
			this.sold_out = await frappe.xcall("resto.resto.sold_out.set_sold_out", { item_code, out: 0 });
			this.render_sold_out();
		});
	}

	// resto's look (D-344): big ticket text, the order's number on top, a late ticket in amber, a
	// voided dish struck through in red, one charcoal button per ticket.
	static css() {
		return `
		.rk-page { background:var(--rs-bg); }
		.rk-page .layout-main-section { background:transparent; }
		.rk-prep { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px; }
		.rk-prep-btns { display:flex; gap:8px; }
		.rk-soldout { position:sticky; bottom:0; z-index:2; display:flex; flex-wrap:wrap; align-items:center; gap:8px; margin-top:16px; padding:12px 16px;
			background:var(--rs-surface); border:1px solid var(--rs-line); border-radius:var(--rs-radius-md); box-shadow:var(--rs-shadow-1); }
		.rk-soldout:empty { display:none; }
		.rk-out { border:0; font:inherit; font-size:14px; font-weight:700; min-height:36px; cursor:pointer; }
		.rk-out:disabled { cursor:default; }
		.rk-out-none { color:var(--rs-muted); }
		.rk-board { display:grid; grid-template-columns:repeat(auto-fill, minmax(280px, 1fr)); gap:14px; align-items:start; }
		/* The last ticket scrolls clear of the sticky sold-out strip. */
		.rk-board:has(~ .rk-soldout:not(:empty)) { padding-bottom:96px; }
		.rk-empty { font-size:20px; color:var(--rs-muted); padding:40px; text-align:center; grid-column:1/-1; }
		.rk-ticket { display:flex; flex-direction:column; background:var(--rs-surface); border:1px solid var(--rs-line); border-radius:var(--rs-radius-lg);
			overflow:hidden; box-shadow:var(--rs-shadow-1); }
		.rk-ticket.s-Ready { border-color:var(--rs-ready); box-shadow:inset 0 0 0 1px var(--rs-ready); }
		.rk-ticket.s-Served { opacity:.5; }
		.rk-ticket.void { border-color:var(--rs-danger); box-shadow:inset 0 0 0 1px var(--rs-danger); }
		.rk-ticket.void .rk-lines { background:var(--rs-danger-soft); }
		.rk-ticket.late { border-color:var(--rs-held); box-shadow:inset 0 0 0 1px var(--rs-held); }
		.rk-head { display:flex; justify-content:space-between; align-items:baseline; gap:8px; padding:12px; background:var(--rs-surface-2); border-bottom:1px solid var(--rs-line); }
		.rk-ticket.late .rk-head { background:var(--rs-held-soft); }
		.rk-tno { font-size:20px; font-weight:800; line-height:1.3; color:var(--rs-ink); }
		.rk-no { font-size:22px; font-weight:800; }
		.rk-round { background:var(--rs-busy-soft); color:var(--rs-busy-ink); border-radius:6px; padding:0 6px; font-size:13px; font-weight:700; vertical-align:middle; }
		.rk-time { font-size:14px; font-weight:700; color:var(--rs-muted); white-space:nowrap; }
		.rk-ticket.warn .rk-time { color:var(--rs-held-ink); }
		.rk-ticket.late .rk-time { color:var(--rs-held-ink); font-weight:800; }
		.rk-ticket .rk-sub { display:flex; flex-wrap:wrap; align-items:center; gap:4px 8px; font-size:12px; color:var(--rs-muted); padding:8px 12px 0; }
		.rk-sub { font-size:12px; color:var(--rs-muted); }
		.rk-lines { display:flex; flex-direction:column; gap:8px; padding:8px 12px 12px; }
		.rk-line { display:flex; gap:8px; font-size:18px; font-weight:700; line-height:1.35; color:var(--rs-ink); }
		.rk-q { min-width:32px; flex-shrink:0; color:var(--rs-ink-2); }
		.rk-ld { min-width:0; }
		.rk-voided { color:var(--rs-danger-ink); }
		.rk-voided .rk-iname, .rk-voided .rk-q, .rk-ticket.void .rk-iname, .rk-ticket.void .rk-q { text-decoration:line-through; }
		.rk-vtag { display:inline-block; background:var(--rs-danger); color:var(--rs-on-danger); border-radius:4px; padding:0 6px; font-size:12px; text-decoration:none; }
		.rk-mod { font-size:14px; font-weight:400; color:var(--rs-muted); }
		.rk-offline { margin:8px 12px 0; padding:8px 10px; border-radius:var(--rs-radius-md); background:var(--rs-held-soft); color:var(--rs-held-ink); font-size:13px; font-weight:700; }
		.rk-note { font-size:14px; font-weight:700; color:var(--rs-danger-ink); }
		.rk-sides { font-size:15px; font-weight:700; color:var(--rs-held-ink); }
		.rk-sides .resto-without { color:var(--rs-danger-ink); font-weight:800; font-size:18px; }
		.rk-course { font-size:12px; font-weight:700; background:var(--rs-surface-2); color:var(--rs-ink-2); border-radius:6px; padding:0 6px; margin-inline-start:4px; }
		.rk-actions { display:flex; flex-wrap:wrap; gap:8px; padding:12px; border-top:1px solid var(--rs-line); margin-top:auto; }
		.rk-actions .rk-btn-p, .rk-actions .rk-btn-d { flex:1; }
		.rk-btn { min-height:48px; padding:0 14px; border-radius:var(--rs-radius-md); border:1px solid var(--rs-line-strong); background:var(--rs-surface); color:var(--rs-ink);
			font:inherit; font-size:15px; font-weight:700; display:inline-flex; align-items:center; justify-content:center; gap:6px; cursor:pointer; white-space:nowrap; }
		.rk-btn:hover:not(:disabled) { background:var(--rs-surface-2); }
		.rk-btn:disabled { opacity:.5; cursor:not-allowed; }
		.rk-btn.rk-sm { min-height:40px; font-size:14px; }
		.rk-btn-p, .rk-btn-p:hover:not(:disabled) { background:var(--rs-charcoal); border-color:var(--rs-charcoal); color:var(--rs-on-charcoal); }
		.rk-btn-d, .rk-btn-d:hover:not(:disabled) { background:var(--rs-danger); border-color:var(--rs-danger); color:var(--rs-on-danger); }
		.rk-btn-p:hover:not(:disabled), .rk-btn-d:hover:not(:disabled) { filter:brightness(1.12); }
		.rk-btn-w, .rk-btn-w:hover:not(:disabled) { background:var(--rs-held-soft); border-color:var(--rs-held); color:var(--rs-held-ink); }
		.rk-btn-ok, .rk-btn-ok:hover:not(:disabled) { background:var(--rs-ready-soft); border-color:var(--rs-ready); color:var(--rs-ready-ink); }
		.rk-saving { opacity:.75; } .rk-wait { align-self:center; font-size:13px; color:var(--rs-muted); } .rk-busy { cursor:progress; opacity:.7; }
		.rk-day { display:flex; flex-direction:column; gap:8px; max-height:60vh; overflow:auto; margin-bottom:8px; }
		.rk-dayrow { display:flex; gap:10px; align-items:center; justify-content:space-between; border:1px solid var(--rs-line); border-inline-start:6px solid var(--rs-line-strong);
			border-radius:var(--rs-radius-md); padding:8px 10px; background:var(--rs-surface); }
		.rk-dayrow.s-New, .rk-dayrow.s-InProgress { border-inline-start-color:var(--rs-busy); }
		.rk-dayrow.s-Ready { border-inline-start-color:var(--rs-ready); } .rk-dayrow.s-Cancelled { opacity:.6; }
		.rk-daydish { font-size:14px; } .rk-dayact { display:flex; gap:6px; flex-shrink:0; }
		.rk-printed { color:var(--rs-ready-ink); margin-inline-start:4px; }
		.rk-unprinted { color:var(--rs-danger-ink); font-weight:700; margin-inline-start:4px; }
		.rk-unprinted-muted { color:var(--rs-muted); margin-inline-start:4px; }
		.rk-alerts:empty { display:none; }
		.rk-alert { font-size:15px; font-weight:700; }
		.rk-alert.rs-banner--err { border:2px solid var(--rs-danger); }
		.rk-autoprint-on { background:var(--rs-ready-soft) !important; color:var(--rs-ready-ink) !important; border-color:var(--rs-ready) !important; }
		.rk-autoprint-off { background:var(--rs-danger-soft) !important; color:var(--rs-danger-ink) !important; border-color:var(--rs-danger) !important; }
		@media (max-width: 575px) { .rk-board { grid-template-columns:1fr; } .rk-board:has(~ .rk-soldout:not(:empty)) { padding-bottom:180px; } .rk-dayrow { flex-wrap:wrap; } }`;
	}
}
