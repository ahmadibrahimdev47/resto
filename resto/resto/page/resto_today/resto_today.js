// «لوحة اليوم» (D-305): how the day is going, for a manager. Each figure opens the report it comes
// from, already filtered to the same company and dates.

frappe.pages["resto-today"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Today's Overview"), single_column: true });
	wrapper.resto_today = new RestoToday(page);
};

frappe.pages["resto-today"].on_page_show = function (wrapper) {
	wrapper.resto_today && wrapper.resto_today.load();
};

class RestoToday {
	static PERIODS = [
		["shift", () => __("Current Shift", null, "Resto Today")],
		["today", () => __("Today", null, "Resto")],
		["yesterday", () => __("Yesterday", null, "Resto")],
		["week", () => __("This Week", null, "Resto Today")],
		["month", () => __("This Month", null, "Resto")],
	];

	constructor(page) {
		this.page = page;
		this.period = "shift";
		page.add_inner_button(__("Refresh"), () => this.load());
		$(page.body).html(`<style>${RestoToday.css()}</style>
			<div class="rt-periods" role="tablist">${RestoToday.PERIODS.map(
				([v, l]) => `<button type="button" class="btn btn-default btn-sm rt-period" data-period="${v}">${frappe.utils.escape_html(l())}</button>`
			).join("")}</div>
			<div class="rt-dates text-muted"></div>
			<div class="rt-note alert alert-warning" style="display:none"></div>
			<div class="rt-att"></div>
			<div class="rt-body"></div>`);
		this.$body = $(page.body).find(".rt-body");
		this.$att = $(page.body).find(".rt-att");
		// «محتاج انتباهك» (D-326): read again every minute while the board is on screen.
		setInterval(() => $(page.body).is(":visible") && this.load_attention(), 60000);
		this.$att.on("click", "[data-att]", (e) => this.open(this.att_links[$(e.currentTarget).data("att")]));
		// A prepared ingredient that ran out (D-328): the kitchen's question.
		this.$att.on("click", "[data-prep]", (e) => this.prep_out(this.att_preps[$(e.currentTarget).data("prep")]));
		this.$att.on("keydown", "[data-att]", (e) => {
			if (e.key === "Enter" || e.key === " ") {
				e.preventDefault();
				this.open(this.att_links[$(e.currentTarget).data("att")]);
			}
		});
		this.$att.on("click", "[data-reorder-buy]", (e) => {
			e.stopPropagation();
			this.reorder_purchase();
		});
		$(page.body).on("click", ".rt-period", (e) => {
			this.period = $(e.currentTarget).data("period");
			this.load();
		});
		$(page.body).on("click", ".rt-card[data-key]", (e) => this.open(this.links[$(e.currentTarget).data("key")]));
		$(page.body).on("keydown", ".rt-card[data-key]", (e) => {
			if (e.key === "Enter" || e.key === " ") {
				e.preventDefault();
				this.open(this.links[$(e.currentTarget).data("key")]);
			}
		});
	}

	load() {
		$(this.page.body).find(".rt-period").each((_, b) => $(b).toggleClass("btn-primary", $(b).data("period") === this.period));
		frappe.call({ method: "resto.resto.today.get_overview", args: { period: this.period } }).then((r) => this.render(r.message || {}));
		this.load_attention();
	}

	load_attention() {
		frappe.call({ method: "resto.resto.today.get_attention" }).then((r) => this.render_attention(r.message));
	}

	// Minutes as «1 س 42 د», or «24 د».
	static duration(m) {
		m = Math.max(cint(m), 0);
		return m >= 60 ? __("{0} h {1} min", [Math.floor(m / 60), m % 60], "Resto Today") : __("{0} min", [m], "Resto Today");
	}

	render_attention(a) {
		const esc = frappe.utils.escape_html;
		this.att_links = {};
		this.att_preps = {};
		if (!a) return this.$att.empty();
		const rows = a.rows || [];
		const reorder = a.reorder;
		const short = reorder ? reorder.rows : [];
		const count = rows.length + short.length;
		const list = rows
			.map((r, i) => {
				if (r.kind === "prep") {
					this.att_preps[`p${i}`] = r.prep;
					return `<div class="rt-att-row" data-prep="p${i}" role="button" tabindex="0">
						<span><b>${esc(r.title)}</b> · ${esc(r.note)}</span><span class="rt-att-time">${__("Sold Out Today")}?</span></div>`;
				}
				this.att_links[`r${i}`] = r.link;
				// No time on the row of tickets left from an earlier day: how many says it.
				const time = r.minutes == null ? "" : RestoToday.duration(r.minutes);
				return `<div class="rt-att-row" data-att="r${i}" role="link" tabindex="0">
					<span><b>${esc(r.title)}</b> · ${esc(r.note)}</span>
					<span class="rt-att-time ${r.since ? "muted" : ""}">${r.since ? __("for {0}", [time], "Resto Today") : time}</span></div>`;
			})
			.join("");
		let stock = "";
		if (reorder && short.length) {
			this.att_links.stock = reorder.link;
			// No trailing zeros: 6 Kg, 1.5 Kg.
			const qty = (v, uom) => {
				const n = flt(v, 3);
				return `${format_number(n, null, (String(n).split(".")[1] || "").length)} ${esc(__(uom || ""))}`;
			};
			const many = new Set(short.map((r) => r.warehouse)).size > 1;
			stock = `<div class="rt-reorder">
				<div class="rt-reorder-head"><b data-att="stock" role="link" tabindex="0">${__("Items to Reorder", null, "Resto Today")} · ${short.length}</b>
					<a href="#" data-reorder-buy="1">${__("Purchase Invoice", null, "Resto Today")} ←</a></div>
				<div class="rt-reorder-grid" data-att="stock" role="link" tabindex="0">
					<span class="muted">${__("Item")}</span><span class="muted">${__("Available", null, "Resto Today")}</span><span class="muted">${__("Reorder Level", null, "Resto Current Stock")}</span>
					${short
						.map(
							(r) => `<span>${esc(r.item_name || r.item_code)}${many ? ` <small class="muted">${esc(r.warehouse)}</small>` : ""}</span>
							<span class="rt-low">${qty(r.qty, r.uom)}</span><span>${qty(r.level, r.uom)}</span>`
						)
						.join("")}
				</div></div>`;
		}
		this.$att.html(`<section class="rt-att-box">
			<div class="rt-att-head"><h5>${__("Needs Your Attention", null, "Resto Today")}</h5>
				${count ? `<span class="rt-att-count">${count}</span>` : ""}<span class="rt-att-every">${__("Refreshed every minute", null, "Resto Today")}</span></div>
			${list || (stock ? "" : `<div class="rt-att-none">✓ ${__("Nothing needs your attention now", null, "Resto Today")}</div>`)}
			${stock}
		</section>`);
	}

	prep_out(p) {
		if (!p) return;
		const esc = frappe.utils.escape_html;
		const d = new frappe.ui.Dialog({
			title: __('"{0}" ran out of prep.', [esc(p.prep_name || p.prep_item)], "Resto Sold Out"),
			fields: [
				{
					fieldname: "html",
					fieldtype: "HTML",
					options: `<p>${__("The dishes that use it: {0}. Make them «Sold Out Today»?", [p.dishes.map((x) => esc(x.item_name)).join("، ")], "Resto Sold Out")}</p>`,
				},
			],
			primary_action_label: __("Sold Out Today"),
			primary_action: () => this.prep_answer(d, "suggestion_mark", p.prep_item),
			secondary_action_label: __("Not Now", null, "Resto Sold Out"),
			secondary_action: () => this.prep_answer(d, "suggestion_dismiss", p.prep_item),
		});
		d.show();
	}

	async prep_answer(d, method, prep_item) {
		d.disable_primary_action();
		try {
			await frappe.xcall(`resto.resto.sold_out.${method}`, { prep_item });
			d.hide();
			this.load_attention();
		} finally {
			d.enable_primary_action();
		}
	}

	// The items to reorder in a new Purchase Invoice, not saved (D-326): the supplier, the prices, then save.
	async reorder_purchase() {
		const doc = await frappe.xcall("resto.resto.today.reorder_purchase");
		frappe.model.sync(doc);
		frappe.set_route("Form", doc.doctype, doc.name);
	}

	render(d) {
		this.links = {};
		const cur = (v) => format_currency(v, d.currency);
		const card = (key, label, figure, text, tone) => {
			if (!figure) return "";
			this.links[key] = figure.link;
			return `<div class="rt-card ${tone || ""}" data-key="${key}" role="link" tabindex="0">
				<div class="rt-label">${frappe.utils.escape_html(label)}</div>
				<div class="rt-value">${text}</div>
			</div>`;
		};
		const group = (title, cards) => {
			const body = cards.filter(Boolean).join("");
			return body ? `<h5 class="rt-title">${frappe.utils.escape_html(title)}</h5><div class="rt-grid">${body}</div>` : "";
		};
		const range = d.from_date === d.to_date ? frappe.datetime.str_to_user(d.from_date) : `${frappe.datetime.str_to_user(d.from_date)} – ${frappe.datetime.str_to_user(d.to_date)}`;
		$(this.page.body).find(".rt-dates").text(range);
		// «تسجيل إهلاك» (D-319), where asset purchases are on.
		if (d.depreciation && !this.depreciation_btn) {
			this.depreciation_btn = this.page.add_inner_button(__("Record Depreciation", null, "Resto Today"), () => this.record_depreciation());
		}
		// No shift open: the board shows the day, and says so.
		$(this.page.body)
			.find(".rt-note")
			.toggle(!!d.no_open_shift)
			.text(__("No shift is open now: these are the figures of the day.", null, "Resto Today"));
		$(this.page.body).find(".rt-period").each((_, b) => $(b).toggleClass("btn-primary", $(b).data("period") === (d.no_open_shift ? "today" : this.period)));
		this.$body.html(
			[
				group(__("Sales"), [
					card("net_sales", __("Net Sales"), d.net_sales, cur(d.net_sales.value), "rt-main"),
					card("orders", __("Orders", null, "Resto Daily Reports"), d.orders, d.orders.value),
					card("bills", __("Bills"), d.bills, d.bills.value),
					card("discount", __("Discounts"), d.discount, cur(d.discount.value)),
					card("food_cost", __("Total Food Cost %"), d.food_cost, d.food_cost && `${flt(d.food_cost.value, 1)}%`),
				]),
				group(__("Collected", null, "Resto Today"), [
					card("collected", __("Total Collected"), d.collected, cur(d.collected.value), "rt-main"),
					...(d.payments || []).map((p, i) => card(`pay_${i}`, p.mode, p, cur(p.value))),
					card("drawer", __("Cash in the Open Drawers", null, "Resto Today"), d.drawer, cur(d.drawer.value)),
				]),
				group(__("Money", null, "Resto Today"), [
					card("safe", __("Main Safe", null, "Resto Today"), d.safe, d.safe && cur(d.safe.value)),
					card("cash_and_bank", __("Cash and Bank", null, "Resto Main Accounts"), d.cash_and_bank, cur(d.cash_and_bank.value)),
					card("supplier_dues", __("Supplier Dues", null, "Resto Main Accounts"), d.supplier_dues, cur(d.supplier_dues.value)),
					card("stock_value", __("Stock Value", null, "Resto Today"), d.stock_value, d.stock_value && cur(d.stock_value.value)),
					// D-319: shown where asset purchases are on.
					card(
						"depreciation",
						__("This Month's Depreciation", null, "Resto Today"),
						d.depreciation,
						d.depreciation && (d.depreciation.posted ? `${cur(d.depreciation.value)} ✓` : __("Not recorded yet", null, "Resto Today")),
						d.depreciation && !d.depreciation.posted ? "rt-warn" : ""
					),
				]),
				group(__("Purchases and Expenses", null, "Resto Today"), [
					card("purchases", __("Purchases (before Taxes)"), d.purchases, cur(d.purchases.value)),
					card("drawer_purchases", __("Paid from the Drawer"), d.drawer_purchases, cur(d.drawer_purchases.value)),
					card("expenses", __("Shift Expenses", null, "Resto Today"), d.expenses, cur(d.expenses.value)),
				]),
				// Looked at after the fact, above all when the PIN or the reasons are off (D-312).
				group(__("Voids, Cancellations and Discounts", null, "Resto Today"), [
					card("voided", __("Voided Items"), d.voided, d.voided && `${cur(d.voided.value)} · ${d.voided.count}`, d.voided && d.voided.count ? "rt-warn" : ""),
					card("cancelled_orders", __("Cancelled Orders"), d.cancelled_orders, d.cancelled_orders && d.cancelled_orders.value, d.cancelled_orders && d.cancelled_orders.value ? "rt-warn" : ""),
					card("cancelled_bills", __("Cancelled Invoices"), d.cancelled_bills, d.cancelled_bills && d.cancelled_bills.value, d.cancelled_bills && d.cancelled_bills.value ? "rt-alert" : ""),
					card("discount_review", __("Discounts"), d.discount, cur(d.discount.value)),
				]),
				group(__("Now", null, "Resto Today"), [
					card("open_tables", __("Tables Taken", null, "Resto Today"), d.open_tables, d.open_tables.value),
					card("open_orders", __("Open Orders", null, "Resto Today"), d.open_orders, d.open_orders.value),
					card("bill_requested", __("Bills Requested", null, "Resto Today"), d.bill_requested, d.bill_requested.value, d.bill_requested.value ? "rt-warn" : ""),
					card("short_items", __("Short Items"), d.short_items, d.short_items && d.short_items.value, d.short_items && d.short_items.value ? "rt-alert" : ""),
					// Waste recorded by the kitchen, not approved yet (D-326).
					card(
						"waste_drafts",
						__("Waste Awaiting Your Approval", null, "Resto Today"),
						d.waste_drafts,
						d.waste_drafts && (d.waste_drafts.value ? `${d.waste_drafts.value} · ${cur(d.waste_drafts.amount)}` : 0),
						d.waste_drafts && d.waste_drafts.value ? "rt-warn" : ""
					),
				]),
			].join("")
		);
	}

	// Depreciation as an amount, with no Asset document (D-319).
	async record_depreciation() {
		const data = await frappe.xcall("resto.resto.depreciation.depreciation_data");
		const request_id = frappe.utils.get_random(20);
		const d = new frappe.ui.Dialog({
			title: __("Record Depreciation", null, "Resto Today"),
			fields: [
				{ fieldname: "amount", fieldtype: "Currency", label: __("Amount"), reqd: 1 },
				{ fieldname: "posting_date", fieldtype: "Date", label: __("Posting Date"), default: data.posting_date, reqd: 1 },
				{
					fieldname: "asset_account",
					fieldtype: "Select",
					label: __("Asset Account"),
					options: data.accounts.map((a) => ({ value: a.name, label: a.account_name })),
					default: data.accounts.length === 1 ? data.accounts[0].name : "",
					reqd: data.accounts.length ? 1 : 0,
					hidden: data.accounts.length ? 0 : 1,
				},
				{ fieldname: "remarks", fieldtype: "Data", label: __("Note") },
				{
					fieldname: "how",
					fieldtype: "HTML",
					options: `<p class="text-muted">${__("Debit {0}, credit {1}: the company's depreciation accounts. No Asset document is made.", [
						frappe.utils.escape_html(data.expense_account),
						frappe.utils.escape_html(data.accumulated_account),
					])}</p>`,
				},
			],
			primary_action_label: __("Save and Post"),
			primary_action: async (v) => {
				d.disable_primary_action();
				try {
					const je = await frappe.xcall("resto.resto.depreciation.record", { ...v, request_id });
					d.hide();
					frappe.show_alert({ message: __("Recorded: {0}", [je]), indicator: "green" });
					this.load();
				} finally {
					d.enable_primary_action();
				}
			},
		});
		d.show();
	}

	open(link) {
		if (!link) return;
		if (link.report) {
			frappe.set_route("query-report", link.report, link.filters);
		} else if (link.list) {
			frappe.route_options = link.filters;
			frappe.set_route("List", link.list);
		} else if (link.page) {
			// One order of the floor opens on it (D-326).
			if (link.order) frappe.route_options = { resto_order: link.order };
			frappe.set_route(link.page);
		}
	}

	static css() {
		return `
			.rt-periods { display: flex; gap: 6px; flex-wrap: wrap; margin: 10px 0 4px; }
			.rt-dates { margin-bottom: 8px; }
			.rt-title { margin: 18px 0 8px; color: var(--text-muted); font-weight: 600; }
			.rt-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(170px, 1fr)); gap: 10px; }
			.rt-card { background: var(--card-bg); border: 1px solid var(--border-color); border-radius: 10px; padding: 12px 14px; cursor: pointer; }
			.rt-card:hover, .rt-card:focus { border-color: var(--primary); outline: none; }
			.rt-label { color: var(--text-muted); font-size: var(--text-sm); }
			.rt-value { font-size: 1.4rem; font-weight: 700; margin-top: 4px; }
			.rt-main .rt-value { color: var(--primary); }
			.rt-warn .rt-value { color: var(--orange-600, #c05621); }
			.rt-alert .rt-value { color: var(--red-600, #c53030); }
			.rt-att-box { background: var(--card-bg); border: 1px solid var(--orange-300, #f6ad55); box-shadow: inset 0 3px 0 var(--orange-400, #ed8936); border-radius: 12px; padding: 12px 16px; margin: 10px 0 4px; }
			.rt-att-head { display: flex; align-items: center; gap: 8px; margin-bottom: 4px; }
			.rt-att-head h5 { margin: 0; font-weight: 700; }
			.rt-att-count { background: var(--orange-100, #feebc8); color: var(--orange-800, #9c4221); border-radius: 999px; padding: 0 10px; font-weight: 700; }
			.rt-att-every { margin-inline-start: auto; color: var(--text-muted); font-size: var(--text-sm); }
			.rt-att-row { display: flex; justify-content: space-between; gap: 8px; padding: 8px 0; border-bottom: 1px solid var(--border-color); cursor: pointer; }
			.rt-att-row:last-child { border-bottom: 0; }
			.rt-att-row:hover, .rt-att-row:focus { color: var(--primary); outline: none; }
			.rt-att-time { font-variant-numeric: tabular-nums; font-weight: 700; color: var(--orange-700, #c05621); white-space: nowrap; }
			.rt-att-time.muted, .rt-reorder .muted { color: var(--text-muted); font-weight: 400; }
			.rt-att-none { color: var(--green-700, #2f855a); padding: 6px 0; }
			.rt-reorder { background: var(--orange-50, #fffaf0); border-radius: 10px; padding: 10px 12px; margin-top: 8px; }
			.rt-reorder-head { display: flex; justify-content: space-between; gap: 8px; margin-bottom: 6px; }
			.rt-reorder-head b { color: var(--orange-800, #9c4221); cursor: pointer; }
			.rt-reorder-head a { font-weight: 700; }
			.rt-reorder-grid { display: grid; grid-template-columns: 1fr auto auto; gap: 2px 14px; font-size: var(--text-sm); cursor: pointer; }
			.rt-reorder-grid span:nth-child(3n + 2), .rt-reorder-grid span:nth-child(3n) { font-variant-numeric: tabular-nums; text-align: end; }
			.rt-low { font-weight: 700; color: var(--red-600, #c53030); }
		`;
	}
}
