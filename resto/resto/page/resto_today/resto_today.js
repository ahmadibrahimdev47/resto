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
		// resto's look (D-345): the period on top, eight figures that each open their report, then what
		// was collected, the floor now and «محتاج انتباهك»; every other figure below them.
		$(page.wrapper).addClass("rs rt-page");
		$(page.body).html(`<style>${RestoToday.css()}</style>
			<div class="rt-top"><div class="rt-dates"></div>
				<div class="rt-periods" role="group" aria-label="${__("Period", null, "Resto Today")}">${RestoToday.PERIODS.map(
					([v, l]) => `<button type="button" class="rt-period" data-period="${v}" aria-pressed="false">${frappe.utils.escape_html(l())}</button>`
				).join("")}</div></div>
			<div class="rt-note rs-banner rs-banner--warn" style="display:none"></div>
			<div class="rt-kpis"></div>
			<div class="rt-lower"><section class="rt-box rt-col"></section><section class="rt-box rt-now"></section><div class="rt-att"></div></div>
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
		$(page.body).on("click", "[data-key]", (e) => this.open(this.links[$(e.currentTarget).data("key")]));
		$(page.body).on("keydown", "[data-key]", (e) => {
			if (e.key === "Enter" || e.key === " ") {
				e.preventDefault();
				this.open(this.links[$(e.currentTarget).data("key")]);
			}
		});
	}

	load() {
		$(this.page.body).find(".rt-period").each((_, b) => $(b).attr("aria-pressed", String($(b).data("period") === this.period)));
		frappe.call({ method: "resto.resto.today.get_overview", args: { period: this.period } }).then((r) => this.render(r.message || {}));
		this.load_attention();
	}

	load_attention() {
		frappe.call({ method: "resto.resto.today.get_attention" }).then((r) => this.render_attention(r.message));
	}

	// Minutes as «1 س 42 د», or «24 د».
	static duration(m) {
		m = Math.max(cint(m), 0);
		if (m >= 1440) return __("{0} d {1} h", [Math.floor(m / 1440), Math.floor(m / 60) % 24], "Resto Today");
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
						<span><b>${esc(r.title)}</b> · ${esc(r.note)}</span><span class="rt-att-time">${__("Sold Out Today")}؟</span></div>`;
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
		resto.prep_out.dialog([p], { can_mark: 1, on_answer: () => this.load_attention() });
	}

	// The items to reorder in a new Purchase Invoice, not saved (D-326): the supplier, the prices, then save.
	async reorder_purchase() {
		const doc = await frappe.xcall("resto.resto.today.reorder_purchase");
		frappe.model.sync(doc);
		frappe.set_route("Form", doc.doctype, doc.name);
	}

	render(d) {
		this.links = {};
		const esc = frappe.utils.escape_html;
		const cur = (v) => format_currency(v, d.currency);
		const card = (key, label, figure, text, tone) => {
			if (!figure) return "";
			this.links[key] = figure.link;
			return `<div class="rt-card ${tone || ""}" data-key="${key}" role="link" tabindex="0">
				<div class="rt-label">${esc(label)}</div>
				<div class="rt-value rs-num">${text}</div>
			</div>`;
		};
		const group = (title, cards) => {
			const body = cards.filter(Boolean).join("");
			return body ? `<h5 class="rt-title">${esc(title)}</h5><div class="rt-grid">${body}</div>` : "";
		};
		// A figure that is off (null) shows nothing (D-345).
		const kpi = (key, label, figure, value, foot, go, warn) => {
			if (!figure) return "";
			this.links[key] = figure.link;
			return `<div class="rt-kpi ${warn ? "rt-kpi-warn" : ""}" data-key="${key}" role="link" tabindex="0">
				<span class="rt-kpi-l">${esc(label)}</span><span class="rt-kpi-v rs-num">${value}</span>
				<span class="rt-kpi-f"><span>${foot || ""}</span><span class="rt-kpi-go">${esc(go)} ←</span></span></div>`;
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
		$(this.page.body).find(".rt-period").each((_, b) => $(b).attr("aria-pressed", String($(b).data("period") === (d.no_open_shift ? "today" : this.period))));
		const details = __("Details", null, "Resto Today");
		const bills = cint(d.bills && d.bills.value);
		const voids = d.voided || d.discount ? { link: (d.voided || d.discount).link } : null;
		const waste = d.waste_drafts;
		$(this.page.body)
			.find(".rt-kpis")
			.html(
				[
					kpi("k_net", __("Net Sales"), d.net_sales, cur(d.net_sales.value), __("{0} invoices · {1} orders", [bills, cint(d.orders && d.orders.value)], "Resto Today"), details),
					kpi("k_avg", __("Average Bill", null, "Resto Today"), d.bills, cur(bills ? flt(d.net_sales.value) / bills : 0), __("{0} invoices", [bills], "Resto Today"), details),
					kpi(
						"k_buy",
						__("Purchases (before Taxes)"),
						d.purchases,
						cur(d.purchases.value),
						flt(d.drawer_purchases && d.drawer_purchases.value) > 0.005 ? __("{0} of it from the drawer", [cur(d.drawer_purchases.value)], "Resto Today") : "",
						details
					),
					kpi("k_food", __("Food Cost Ratio", null, "Resto Today"), d.food_cost, d.food_cost && `${flt(d.food_cost.value, 1)}%`, __("of sales", null, "Resto Today"), details),
					kpi(
						"k_drawer",
						__("Cash in the Open Drawers", null, "Resto Today"),
						d.drawer,
						cur(d.drawer.value),
						__("{0} open shifts", [cint(d.drawer.count)], "Resto Today"),
						__("Shifts", null, "Resto Today")
					),
					kpi("k_safe", __("Main Safe", null, "Resto Today"), d.safe, d.safe && cur(d.safe.value), "", __("Accounts", null, "Resto Today")),
					kpi(
						"k_voids",
						__("Voids and Discounts", null, "Resto Today"),
						voids,
						cur(flt(d.voided && d.voided.value) + flt(d.discount && d.discount.value)),
						__("{0} voided items · discounts {1}", [cint(d.voided && d.voided.count), cur(d.discount ? d.discount.value : 0)], "Resto Today"),
						__("Who and Why", null, "Resto Today"),
						d.voided && d.voided.count
					),
					kpi(
						"k_waste",
						__("Waste Awaiting Your Approval", null, "Resto Today"),
						waste,
						waste && cint(waste.value),
						waste && waste.value ? __("worth {0}", [cur(waste.amount)], "Resto Today") : "",
						__("Approve", null, "Resto Today"),
						waste && waste.value
					),
				].join("")
			);
		// What was collected, by payment source, with bars against the largest.
		const pays = (d.payments || []).filter((p) => Math.abs(flt(p.value)) >= 0.005);
		const top = Math.max(...pays.map((p) => flt(p.value)), 0.01);
		$(this.page.body)
			.find(".rt-col")
			.toggle(!!d.collected)
			.html(
				d.collected
					? `<div class="rt-box-h"><h3>${__("Collected by Payment Source", null, "Resto Today")}</h3>
					<span class="rs-num rt-link" data-key="collected" role="link" tabindex="0">${cur(d.collected.value)}</span></div>
				${
					pays
						.map((p, i) => {
							this.links[`pay_${i}`] = p.link;
							return `<div class="rt-src" data-key="pay_${i}" role="link" tabindex="0"><div class="rt-src-h"><span>${esc(__(p.mode))}</span><span class="rs-num">${cur(p.value)}</span></div>
							<div class="rt-bar"><span style="width:${Math.max(2, Math.round((100 * flt(p.value)) / top))}%"></span></div></div>`;
						})
						.join("") || `<p class="rt-none">${__("Nothing collected yet", null, "Resto Today")}</p>`
				}`
					: ""
			);
		if (d.collected) this.links.collected = d.collected.link;
		// The floor now.
		const now = (key, label, figure, tone) => {
			if (!figure) return "";
			this.links[key] = figure.link;
			return `<div class="rt-nrow ${tone || ""}" data-key="${key}" role="link" tabindex="0"><span>${esc(label)}</span><span class="rs-num">${cint(figure.value)}</span></div>`;
		};
		$(this.page.body)
			.find(".rt-now")
			.html(
				`<div class="rt-box-h"><h3>${__("Now in the Restaurant", null, "Resto Today")}</h3></div>
				${now("open_tables", __("Tables Taken", null, "Resto Today"), d.open_tables)}
				${now("bill_requested", __("Bills Requested", null, "Resto Today"), d.bill_requested, d.bill_requested.value ? "warn" : "")}
				${now("open_orders", __("Open Orders", null, "Resto Today"), d.open_orders)}
				${now("short_items", __("Short Items"), d.short_items, d.short_items && d.short_items.value ? "alert" : "")}`
			);
		// Every other figure, as before.
		this.$body.html(
			[
				group(__("Sales"), [
					card("orders", __("Orders", null, "Resto Daily Reports"), d.orders, d.orders.value),
					card("bills", __("Bills"), d.bills, d.bills.value),
					card("discount", __("Discounts"), d.discount, cur(d.discount.value)),
				]),
				group(__("Money", null, "Resto Today"), [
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
					card("drawer_purchases", __("Paid from the Drawer"), d.drawer_purchases, cur(d.drawer_purchases.value)),
					card("expenses", __("Shift Expenses", null, "Resto Today"), d.expenses, cur(d.expenses.value)),
				]),
				// Looked at after the fact, above all when the PIN or the reasons are off (D-312).
				group(__("Voids, Cancellations and Discounts", null, "Resto Today"), [
					card("voided", __("Voided Items"), d.voided, d.voided && `${cur(d.voided.value)} · ${d.voided.count}`, d.voided && d.voided.count ? "rt-warn" : ""),
					// Only where a fee was changed (D-365): a restaurant with no delivery never sees it.
					d.delivery_fees && d.delivery_fees.count ? card("delivery_fees", __("Delivery Fees Changed"), d.delivery_fees, `${cur(d.delivery_fees.value)} · ${d.delivery_fees.count}`, "rt-warn") : "",
					card("cancelled_orders", __("Cancelled Orders"), d.cancelled_orders, d.cancelled_orders && d.cancelled_orders.value, d.cancelled_orders && d.cancelled_orders.value ? "rt-warn" : ""),
					card("cancelled_bills", __("Cancelled Invoices"), d.cancelled_bills, d.cancelled_bills && d.cancelled_bills.value, d.cancelled_bills && d.cancelled_bills.value ? "rt-alert" : ""),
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
		} else if (link.new) {
			// A new document, as a purchase for the items below zero (D-356).
			frappe.new_doc(link.new, link.values || {});
		} else if (link.page) {
			// One order of the floor opens on it (D-326).
			if (link.order) frappe.route_options = { resto_order: link.order };
			frappe.set_route(link.page);
		}
	}

	static css() {
		return `
			.rt-page { background: var(--rs-bg); }
			.rt-page .layout-main-section { background: transparent; }
			.rt-top { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px 16px; margin: 8px 0 12px; }
			.rt-dates { color: var(--rs-muted); font-size: 14px; font-weight: 700; }
			.rt-periods { display: inline-flex; flex-wrap: wrap; padding: 3px; gap: 2px; border-radius: var(--rs-radius-pill); background: var(--rs-surface-2); border: 1px solid var(--rs-line); }
			.rt-period { min-height: 40px; padding-inline: 16px; border-radius: var(--rs-radius-pill); border: 0; background: transparent; color: var(--rs-ink-2); font: inherit; font-weight: 700; cursor: pointer; }
			.rt-period[aria-pressed="true"] { background: var(--rs-surface); color: var(--rs-ink); box-shadow: var(--rs-shadow-1), inset 0 0 0 1px var(--rs-saffron); }
			.rt-kpis { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
			.rt-kpi { display: flex; flex-direction: column; gap: 4px; padding: 16px; border-radius: var(--rs-radius-lg); background: var(--rs-surface); border: 1px solid var(--rs-line); cursor: pointer; min-width: 0; }
			.rt-kpi:hover, .rt-kpi:focus-visible { box-shadow: var(--rs-shadow-hover); }
			.rt-kpi-l { font-size: 13px; font-weight: 700; color: var(--rs-muted); }
			.rt-kpi-v { font-size: 28px; line-height: 36px; font-weight: 800; color: var(--rs-ink); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; text-align: start; }
			.rt-kpi-f { display: flex; justify-content: space-between; gap: 8px; font-size: 12px; color: var(--rs-muted); }
			.rt-kpi-go { font-weight: 700; color: var(--rs-ink-2); white-space: nowrap; }
			.rt-kpi-warn { border-color: var(--rs-held); box-shadow: inset 0 0 0 1px var(--rs-held); }
			.rt-kpi-warn .rt-kpi-v { color: var(--rs-held-ink); }
			.rt-lower { display: grid; grid-template-columns: 1fr 1fr 1.4fr; gap: 12px; margin-top: 16px; align-items: start; }
			.rt-box, .rt-att-box { background: var(--rs-surface); border: 1px solid var(--rs-line); border-radius: var(--rs-radius-lg); padding: 16px; min-width: 0; }
			.rt-box:empty { display: none; }
			.rt-box-h { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; margin-bottom: 8px; }
			.rt-box h3, .rt-att-head h5 { margin: 0; font-size: 15px; font-weight: 800; color: var(--rs-ink); }
			.rt-box-h .rs-num { font-weight: 800; }
			.rt-link { cursor: pointer; }
			.rt-src { padding: 6px 0; cursor: pointer; }
			.rt-src-h { display: flex; justify-content: space-between; gap: 8px; font-size: 14px; margin-bottom: 4px; }
			.rt-src-h .rs-num { font-weight: 700; }
			.rt-bar { height: 10px; border-radius: var(--rs-radius-pill); background: var(--rs-surface-2); overflow: hidden; }
			.rt-bar span { display: block; height: 100%; border-radius: var(--rs-radius-pill); background: var(--rs-busy); }
			.rt-src:hover .rt-src-h span:first-child, .rt-nrow:hover span:first-child { text-decoration: underline; }
			.rt-none { color: var(--rs-muted); margin: 0; }
			.rt-nrow { display: flex; justify-content: space-between; gap: 8px; padding: 10px 0; border-bottom: 1px solid var(--rs-line); font-size: 14px; cursor: pointer; }
			.rt-nrow:last-child { border-bottom: 0; }
			.rt-nrow .rs-num { font-weight: 800; font-size: 16px; }
			.rt-nrow.warn .rs-num { color: var(--rs-held-ink); }
			.rt-nrow.alert .rs-num { color: var(--rs-danger-ink); }
			.rt-title { margin: 24px 0 8px; color: var(--rs-muted); font-size: 13px; font-weight: 800; }
			.rt-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(170px, 1fr)); gap: 10px; }
			.rt-card { background: var(--rs-surface); border: 1px solid var(--rs-line); border-radius: var(--rs-radius-md); padding: 12px 14px; cursor: pointer; }
			.rt-card:hover, .rt-card:focus-visible { box-shadow: var(--rs-shadow-hover); }
			.rt-label { color: var(--rs-muted); font-size: 13px; font-weight: 700; }
			.rt-value { font-size: 20px; font-weight: 800; margin-top: 4px; color: var(--rs-ink); text-align: start; }
			.rt-warn .rt-value { color: var(--rs-held-ink); }
			.rt-alert .rt-value { color: var(--rs-danger-ink); }
			.rt-att:empty { display: none; }
			.rt-att-box { border-color: var(--rs-held); box-shadow: inset 0 3px 0 var(--rs-held); }
			.rt-att-head { display: flex; align-items: center; gap: 8px; margin-bottom: 4px; }
			.rt-att-count { background: var(--rs-held-soft); color: var(--rs-held-ink); border-radius: var(--rs-radius-pill); padding: 0 10px; font-weight: 800; }
			.rt-att-every { margin-inline-start: auto; color: var(--rs-muted); font-size: 12px; }
			.rt-att-row { display: flex; justify-content: space-between; gap: 8px; padding: 10px 0; border-bottom: 1px solid var(--rs-line); cursor: pointer; font-size: 14px; }
			.rt-att-row:last-child { border-bottom: 0; }
			.rt-att-row:hover > span:first-child { text-decoration: underline; }
			.rt-att-time { font-variant-numeric: tabular-nums; font-weight: 800; color: var(--rs-held-ink); white-space: nowrap; }
			.rt-att-time.muted, .rt-reorder .muted { color: var(--rs-muted); font-weight: 400; }
			.rt-att-none { color: var(--rs-ready-ink); padding: 6px 0; }
			.rt-reorder { background: var(--rs-held-soft); border-radius: var(--rs-radius-md); padding: 10px 12px; margin-top: 8px; color: var(--rs-ink); }
			.rt-reorder-head { display: flex; justify-content: space-between; gap: 8px; margin-bottom: 6px; }
			.rt-reorder-head b { color: var(--rs-held-ink); cursor: pointer; }
			.rt-reorder-head a { font-weight: 700; color: var(--rs-ink); }
			.rt-reorder-grid { display: grid; grid-template-columns: 1fr auto auto; gap: 4px 14px; font-size: 13px; cursor: pointer; }
			.rt-reorder-grid span:nth-child(3n + 2), .rt-reorder-grid span:nth-child(3n) { font-variant-numeric: tabular-nums; text-align: end; }
			.rt-low { font-weight: 800; color: var(--rs-danger-ink); }
			@media (max-width: 1200px) { .rt-lower { grid-template-columns: 1fr 1fr; } .rt-att { grid-column: 1 / -1; } }
			@media (max-width: 991px) { .rt-kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
			@media (max-width: 575px) { .rt-lower { grid-template-columns: 1fr; } .rt-kpi-v { font-size: 22px; line-height: 30px; } }
		`;
	}
}
