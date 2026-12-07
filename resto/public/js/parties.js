// Customers and suppliers (D-334): adding one asks first when an active one has the same name (or
// phone), and adds a supplier from anywhere it is needed (the suppliers page, «شراء بضاعة»).
frappe.provide("resto.parties");

const esc = (s) => frappe.utils.escape_html(s == null ? "" : String(s));

// «يوجد مورد/عميل بنفس الاسم: … هل تختاره؟» → the one chosen, "new" to add anyway, or null.
resto.parties.ask_same = function (kind, rows) {
	return new Promise((resolve) => {
		let answer = null;
		const label = (r) => esc(r.customer_name || r.supplier_name || r.name) + (r.mobile_no ? ` <span class="text-muted">${esc(r.mobile_no)}</span>` : "");
		const d = new frappe.ui.Dialog({
			title: kind === "Customer" ? __("Customer Already There?", null, "Resto Parties") : __("Supplier Already There?", null, "Resto Parties"),
			fields: [
				{
					fieldname: "list",
					fieldtype: "HTML",
					options: `<p>${
						kind === "Customer"
							? __("A customer with the same name is there already. Choose them?", null, "Resto Parties")
							: __("A supplier with the same name or phone is there already. Choose them?", null, "Resto Parties")
					}</p>${rows
						.map(
							(r, i) => `<div class="rp-same" style="display:flex;justify-content:space-between;align-items:center;gap:8px;padding:6px 0;border-bottom:1px solid var(--border-color)">
								<span>${label(r)}</span><button class="btn btn-primary btn-xs" data-pick="${i}">${__("Choose", null, "Resto Parties")}</button></div>`
						)
						.join("")}`,
				},
			],
			primary_action_label: __("Add New Anyway", null, "Resto Parties"),
			primary_action: () => {
				answer = "new";
				d.hide();
			},
			onhide: () => resolve(answer),
		});
		d.fields_dict.list.$wrapper.on("click", "[data-pick]", (e) => {
			answer = rows[cint($(e.currentTarget).attr("data-pick"))];
			d.hide();
		});
		d.show();
	});
};

// Calls method with args; on a same name asks, and with «إضافة جديد على أي حال» calls again with
// force. Resolves {row, picked} (picked: an existing one was chosen), or null when left.
resto.parties.save_asking = async function (kind, method, args) {
	const r = await frappe.xcall(method, args);
	if (r.same_name) {
		const answer = await resto.parties.ask_same(kind, r.same_name);
		if (!answer) return null;
		if (answer !== "new") return { row: answer, picked: 1 };
		return resto.parties.save_asking(kind, method, { ...args, force: 1 });
	}
	if (r.existing) {
		frappe.show_alert({ message: __("This phone is customer {0}'s", [r.customer.customer_name], "Resto Parties"), indicator: "blue" });
		return { row: r.customer, picked: 1 };
	}
	return { row: r.customer || r.supplier, picked: 0 };
};

// «+ مورد جديد»: name (required) and phone; resolves the supplier saved or chosen, or null.
resto.parties.new_supplier = function (name) {
	return new Promise((resolve) => {
		let done = null;
		const d = new frappe.ui.Dialog({
			title: __("New Supplier", null, "Resto Parties"),
			fields: [
				{ fieldname: "supplier_name", fieldtype: "Data", label: __("Name", null, "Resto Parties"), reqd: 1, default: name || "" },
				{ fieldname: "phone", fieldtype: "Data", options: "Phone", label: __("Mobile", null, "Resto Parties") },
			],
			primary_action_label: __("Save"),
			primary_action: async (v) => {
				d.disable_primary_action();
				try {
					const r = await resto.parties.save_asking("Supplier", "resto.resto.parties.add_supplier", v);
					if (!r) return;
					done = r.row;
					d.hide();
				} finally {
					d.enable_primary_action();
				}
			},
			onhide: () => resolve(done),
		});
		d.show();
	});
};

// «كشف حساب»: the party's entries and running balance, in a dialog.
resto.parties.statement = async function (party_type, party, title) {
	const s = await frappe.xcall("resto.resto.parties.get_statement", { party_type, party });
	const money = (v) => format_currency(v, s.currency);
	const rows = s.rows
		.map(
			(r) => `<tr><td>${frappe.datetime.str_to_user(r.posting_date)}</td><td>${esc(__(r.voucher_type))}<div class="small">
				<a href="/app/${frappe.router.slug(r.voucher_type)}/${encodeURIComponent(r.voucher_no)}">${esc(r.voucher_no)}</a></div></td>
				<td class="text-end">${flt(r.debit) ? money(r.debit) : ""}</td><td class="text-end">${flt(r.credit) ? money(r.credit) : ""}</td>
				<td class="text-end"><b>${money(r.balance)}</b></td></tr>`
		)
		.join("");
	const d = new frappe.ui.Dialog({
		title: __("Statement of {0}", [title || party], "Resto Parties"),
		size: "extra-large",
		fields: [
			{
				fieldname: "t",
				fieldtype: "HTML",
				options: `<p class="text-muted">${__("From {0}. Positive: owed to us; negative: we owe.", [frappe.datetime.str_to_user(s.from_date)], "Resto Parties")}</p>
				<div style="overflow:auto;max-height:60vh"><table class="table table-sm">
				<thead><tr><th>${__("Date")}</th><th>${__("Document", null, "Resto Parties")}</th><th class="text-end">${__("Debit", null, "Resto Parties")}</th>
				<th class="text-end">${__("Credit", null, "Resto Parties")}</th><th class="text-end">${__("Balance", null, "Resto Parties")}</th></tr></thead>
				<tbody><tr class="text-muted"><td colspan="4">${__("Balance brought forward", null, "Resto Parties")}</td><td class="text-end">${money(s.opening)}</td></tr>
				${rows || `<tr><td colspan="5" class="text-muted">${__("No entries in this period", null, "Resto Parties")}</td></tr>`}</tbody>
				<tfoot><tr><th colspan="4">${__("Balance Now", null, "Resto Parties")}</th><th class="text-end">${money(s.closing)}</th></tr></tfoot></table></div>`,
			},
		],
		primary_action_label: s.ledger ? __("Open in General Ledger", null, "Resto Parties") : null,
		primary_action: s.ledger
			? () => {
					d.hide();
					frappe.set_route("query-report", s.ledger.report, s.ledger.filters);
			  }
			: null,
	});
	d.show();
};

// The customers and suppliers pages (D-334): one list, its search, «+ جديد», a row to correct,
// «إيقاف» / «تفعيل», and «كشف حساب».
resto.parties.KINDS = {
	Customer: {
		title: () => __("Customers", null, "Resto Parties"),
		list: "resto.resto.parties.get_customers",
		add: "resto.resto.parties.add_customer",
		update: "resto.resto.parties.update_customer",
		disable: "resto.resto.parties.set_customer_disabled",
		label: (r) => r.customer_name || r.name,
		search: () => __("Search by name, mobile (4 digits or more) or address", null, "Resto Parties"),
		new_label: () => __("New Customer", null, "Resto Parties"),
		head: () => [__("Name", null, "Resto Parties"), __("Mobile", null, "Resto Parties"), __("Address", null, "Resto Parties"), __("Owes Us", null, "Resto Parties")],
		cells: (r, money) => [esc(r.mobile_no || ""), esc(r.resto_address || ""), flt(r.owed) ? `<b>${money(r.owed)}</b>` : ""],
		fields: (r) => [
			{ fieldname: "customer_name", fieldtype: "Data", label: __("Name", null, "Resto Parties"), reqd: 1, default: r ? r.customer_name : "" },
			{ fieldname: "phone", fieldtype: "Data", options: "Phone", label: __("Mobile", null, "Resto Parties"), default: r ? r.mobile_no : "" },
			{ fieldname: "address", fieldtype: "Small Text", label: __("Address", null, "Resto Parties"), default: r ? r.resto_address : "" },
		],
	},
	Supplier: {
		title: () => __("Suppliers", null, "Resto Parties"),
		list: "resto.resto.parties.get_suppliers",
		add: "resto.resto.parties.add_supplier",
		update: "resto.resto.parties.update_supplier",
		disable: "resto.resto.parties.set_supplier_disabled",
		label: (r) => r.supplier_name || r.name,
		search: () => __("Search by name or mobile", null, "Resto Parties"),
		new_label: () => __("New Supplier", null, "Resto Parties"),
		head: () => [__("Name", null, "Resto Parties"), __("Mobile", null, "Resto Parties"), __("We Owe Them", null, "Resto Parties"), __("Last Purchase", null, "Resto Parties")],
		cells: (r, money) => [
			esc(r.mobile_no || ""),
			flt(r.owed) ? `<b>${money(r.owed)}</b>` : "",
			r.last_purchase ? frappe.datetime.str_to_user(r.last_purchase) : "",
		],
		fields: (r) => [
			{ fieldname: "supplier_name", fieldtype: "Data", label: __("Name", null, "Resto Parties"), reqd: 1, default: r ? r.supplier_name : "" },
			{ fieldname: "phone", fieldtype: "Data", options: "Phone", label: __("Mobile", null, "Resto Parties"), default: r ? r.mobile_no : "" },
		],
	},
};

resto.parties.Page = class {
	constructor(page, kind) {
		this.page = page;
		this.kind = kind;
		this.k = resto.parties.KINDS[kind];
		this.rows = [];
		page.set_primary_action(`+ ${this.k.new_label()}`, () => this.add(), "add");
		if (kind === "Supplier") {
			page.add_inner_button(__("Supplier Dues", null, "Resto Parties"), () => frappe.set_route("query-report", "Accounts Payable Summary"));
		}
		$(page.body).html(`<style>${resto.parties.Page.css()}</style>
			<div class="rpa-filters">
				<input type="search" class="form-control input-sm rpa-search" placeholder="${esc(this.k.search())}">
				<label class="rpa-off"><input type="checkbox" class="rpa-disabled"> ${esc(__("Show Stopped", null, "Resto Parties"))}</label>
			</div>
			<div class="rpa-wrap"><table class="table rpa-table"><thead></thead><tbody></tbody></table></div>
			<div class="rpa-more"></div>`);
		this.$body = $(page.body);
		let timer;
		this.$body.find(".rpa-search").on("input", () => {
			clearTimeout(timer);
			timer = setTimeout(() => this.load(), 300);
		});
		this.$body.find(".rpa-disabled").on("change", () => this.load());
		this.$body.on("click", "[data-edit]", (e) => this.edit(this.rows[cint($(e.currentTarget).attr("data-edit"))]));
		this.$body.on("click", "[data-statement]", (e) => {
			e.stopPropagation();
			const r = this.rows[cint($(e.currentTarget).attr("data-statement"))];
			resto.parties.statement(this.kind, r.name, this.k.label(r));
		});
		this.$body.on("click", "[data-enable]", (e) => {
			e.stopPropagation();
			this.set_disabled(this.rows[cint($(e.currentTarget).attr("data-enable"))], 0);
		});
		this.$body.on("click", ".rpa-load-more", () => this.load(this.rows.length));
		this.load();
	}

	load(start = 0) {
		const seq = (this.seq = (this.seq || 0) + 1);
		frappe
			.xcall(this.k.list, {
				search: this.$body.find(".rpa-search").val(),
				disabled: this.$body.find(".rpa-disabled").is(":checked") ? 1 : 0,
				start,
			})
			.then((d) => {
				if (seq !== this.seq) return;
				this.rows = start ? this.rows.concat(d.rows) : d.rows;
				this.more = d.more;
				this.render();
			});
	}

	render() {
		const money = (v) => format_currency(v);
		const stopped = this.$body.find(".rpa-disabled").is(":checked");
		this.$body.find("thead").html(`<tr>${this.k.head().map((h) => `<th>${esc(h)}</th>`).join("")}<th></th></tr>`);
		this.$body.find("tbody").html(
			this.rows
				.map(
					(r, i) => `<tr class="${r.locked ? "rpa-locked" : ""}" ${r.locked ? "" : `data-edit="${i}"`}>
						<td><b>${esc(this.k.label(r))}</b>${r.locked ? ` <span class="text-muted small">${esc(__("used by the shift's cash purchases", null, "Resto Parties"))}</span>` : ""}</td>
						${this.k.cells(r, money).map((c) => `<td>${c}</td>`).join("")}
						<td class="text-end rpa-acts">${stopped && !r.locked ? `<button class="btn btn-xs btn-default" data-enable="${i}">${esc(__("Enable", null, "Resto Parties"))}</button>` : ""}
							<button class="btn btn-xs btn-default" data-statement="${i}">${esc(__("Statement", null, "Resto Parties"))}</button></td></tr>`
				)
				.join("") || `<tr><td colspan="6" class="text-muted text-center">${esc(__("Nothing found", null, "Resto Parties"))}</td></tr>`
		);
		this.$body.find(".rpa-more").html(this.more ? `<button class="btn btn-sm btn-default rpa-load-more">${esc(__("Show More", null, "Resto Parties"))}</button>` : "");
	}

	async add() {
		const d = new frappe.ui.Dialog({
			title: this.k.new_label(),
			fields: this.k.fields(null),
			primary_action_label: __("Save"),
			primary_action: async (v) => {
				d.disable_primary_action();
				try {
					const r = await resto.parties.save_asking(this.kind, this.k.add, v);
					if (!r) return;
					d.hide();
					if (!r.picked) frappe.show_alert({ message: __("Saved: {0}", [this.k.label(r.row)], "Resto Parties"), indicator: "green" });
					this.$body.find(".rpa-search").val(this.k.label(r.row));
					this.load();
				} finally {
					d.enable_primary_action();
				}
			},
		});
		d.show();
	}

	edit(row) {
		if (!row || row.locked) return;
		const d = new frappe.ui.Dialog({
			title: this.k.label(row),
			fields: this.k.fields(row),
			primary_action_label: __("Save"),
			primary_action: async (v) => {
				d.disable_primary_action();
				try {
					const args = { name: row.name, ...v };
					let r = await frappe.xcall(this.k.update, args);
					if (r.same_name) {
						const answer = await resto.parties.ask_same(this.kind, r.same_name);
						if (answer !== "new") return;
						r = await frappe.xcall(this.k.update, { ...args, force: 1 });
					}
					d.hide();
					this.load();
				} finally {
					d.enable_primary_action();
				}
			},
			secondary_action_label: row.disabled ? __("Enable", null, "Resto Parties") : __("Stop", null, "Resto Parties"),
			secondary_action: () => {
				d.hide();
				this.set_disabled(row, row.disabled ? 0 : 1);
			},
		});
		d.show();
	}

	set_disabled(row, disabled) {
		const go = () => frappe.xcall(this.k.disable, { name: row.name, disabled }).then(() => this.load());
		if (!disabled) return go();
		frappe.confirm(
			__("Stop {0}? They leave the searches and lists; nothing is deleted, and «Enable» brings them back.", [esc(this.k.label(row))], "Resto Parties"),
			go
		);
	}

	static css() {
		return `.rpa-filters { display:flex; flex-wrap:wrap; gap:10px; align-items:center; margin-bottom:10px; }
		.rpa-search { flex:1 1 260px; }
		.rpa-off { margin:0; font-weight:normal; white-space:nowrap; }
		.rpa-wrap { overflow:auto; border:1px solid var(--border-color); border-radius:8px; }
		.rpa-table { margin:0; }
		.rpa-table tbody tr[data-edit] { cursor:pointer; }
		.rpa-table tbody tr[data-edit]:hover { background:var(--subtle-fg, var(--control-bg)); }
		.rpa-locked { opacity:.75; }
		.rpa-acts { white-space:nowrap; }
		.rpa-more { margin:10px 0; text-align:center; }`;
	}
};
