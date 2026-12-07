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
			<div class="rt-body"></div>`);
		this.$body = $(page.body).find(".rt-body");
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
		`;
	}
}
