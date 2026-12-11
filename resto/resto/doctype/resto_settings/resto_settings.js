frappe.ui.form.on("Resto Settings", {
	setup(frm) {
		const by_company = () => ({ filters: { company: frm.doc.company, is_group: 0 } });
		frm.set_query("main_warehouse", by_company);
		frm.set_query("kitchen_warehouse", by_company);
		frm.set_query("waste_account", () => ({
			filters: { company: frm.doc.company, is_group: 0, root_type: "Expense" },
		}));
		frm.set_query("selling_price_list", () => ({ filters: { selling: 1, enabled: 1 } }));
		// The main safe: a cash account (D-245); money into the drawer for another reason: the
		// company's non-group accounts (Resto Settings checks the rest on save).
		frm.set_query("main_safe_account", () => ({
			filters: { company: frm.doc.company, is_group: 0, root_type: "Asset", account_type: "Cash" },
		}));
		frm.set_query("drawer_cash_in_accounts", by_company);
		frm.set_query("loyalty_program", () => ({ filters: { company: frm.doc.company } }));
		frm.set_query("salary_account", () => ({ filters: { company: frm.doc.company, is_group: 0, root_type: "Expense" } }));
	},

	refresh(frm) {
		show_backup_status(frm);
		frm.add_custom_button(__("Setup Check"), () =>
			frappe.call({
				method: "resto.resto.setup_check.run",
				freeze: true,
				callback: (r) => show_setup_check(r.message),
			})
		);

		if (!frm.doc.loyalty_program) frm.add_custom_button(__("Set Up Loyalty Points"), () => set_up_loyalty(frm));

		frm.add_custom_button(__("Import Existing BOMs and Bundles"), () => {
			frappe.confirm(
				__("Create a recipe for every default BOM and every Product Bundle that has no recipe yet?"),
				() =>
					frappe.call({
						method: "resto.api.import_existing_recipes",
						freeze: true,
						freeze_message: __("Importing..."),
						callback: (r) => show_import_result(r.message),
					})
			);
		});

		frm.add_custom_button(__("Update All Recipe Costs"), () =>
			frappe.call({
				method: "resto.api.update_all_recipe_costs",
				freeze: true,
				callback: (r) =>
					frappe.show_alert({
						message: __("{0} recipes updated", [r.message]),
						indicator: "green",
					}),
			})
		);
	},
});

// The nightly backup and its off-site copy, as the watch sees them now (D-256).
function show_backup_status(frm) {
	const $box = frm.fields_dict.backup_status && frm.fields_dict.backup_status.$wrapper;
	if (!$box) return;
	frappe.xcall("resto.resto.backup_watch.get_status").then((s) => {
		const esc = (v) => frappe.utils.escape_html(v == null ? "" : String(v));
		const state = !s.enabled
			? `<span class="indicator-pill gray">${__("Not watched")}</span>`
			: s.ok
			? `<span class="indicator-pill green">${__("OK", null, "Resto")}</span>`
			: `<span class="indicator-pill red">${s.problems.map(esc).join(" · ")}</span>`;
		$box.html(`<table class="table table-bordered table-sm" style="margin:0">
			<tr><th>${__("Last Backup")}</th><td>${esc(s.last_backup || __("None"))}</td></tr>
			<tr><th>${__("Last Off-site Copy")}</th><td>${esc(s.last_offsite || __("None"))}</td></tr>
			<tr><th>${__("Status")}</th><td>${state}</td></tr></table>`);
	}).catch(() => $box.empty());
}

// Three answers make the Loyalty Program and turn the points on (D-371).
function set_up_loyalty(frm) {
	if (frm.is_dirty()) return frappe.msgprint(__("Save the settings first"));
	const d = new frappe.ui.Dialog({
		title: __("Set Up Loyalty Points"),
		fields: [
			{ fieldname: "spend_per_point", fieldtype: "Currency", label: __("Amount That Earns One Point"), reqd: 1, default: 10 },
			{ fieldname: "point_value", fieldtype: "Currency", label: __("What a Point Is Worth"), reqd: 1, default: 0.5 },
			{ fieldname: "example", fieldtype: "HTML" },
			{ fieldname: "expiry_days", fieldtype: "Int", label: __("Points Expire After (Days)"), default: 0, description: __("0: they never expire.") },
			{
				fieldname: "expense_account",
				fieldtype: "Link",
				options: "Account",
				label: __("Expense Account"),
				reqd: 1,
				description: __("What guests pay with points is posted here: the cost of the loyalty program."),
				get_query: () => ({ filters: { company: frm.doc.company, is_group: 0, root_type: "Expense" } }),
			},
			{ fieldname: "name", fieldtype: "Data", label: __("Program Name"), default: __("Loyalty Points") },
		],
		primary_action_label: __("Create and Turn On"),
		primary_action: (v) =>
			frappe.call({
				method: "resto.resto.loyalty.create_program",
				args: v,
				freeze: true,
				callback: (r) => {
					if (!r.message) return;
					d.hide();
					frm.reload_doc();
					frappe.show_alert({ message: __("Loyalty points are on"), indicator: "green" });
				},
			}),
	});
	const example = () => {
		const spend = flt(d.get_value("spend_per_point"));
		const value = flt(d.get_value("point_value"));
		const points = spend > 0 ? Math.floor(1000 / spend + 1e-9) : 0;
		d.fields_dict.example.$wrapper.html(
			spend > 0 && value > 0
				? `<p class="text-muted">${__("Example: a bill of {0} earns {1} points, worth {2} on a later bill: {3}% back.", [format_currency(1000), points, format_currency(points * value), flt((value / spend) * 100, 2)])}</p>`
				: ""
		);
	};
	d.fields_dict.spend_per_point.df.onchange = example;
	d.fields_dict.point_value.df.onchange = example;
	d.show();
	example();
}

function show_setup_check(rows) {
	const icon = { error: "red", warning: "orange", ok: "green" };
	const label = { error: __("Error"), warning: __("Warning"), ok: __("OK", null, "Resto") };
	const errors = rows.filter((r) => r.level === "error").length;
	const warnings = rows.filter((r) => r.level === "warning").length;
	const body = rows
		.map(
			(r) => `<tr><td><span class="indicator-pill ${icon[r.level]}">${label[r.level]}</span></td>
			<td>${frappe.utils.escape_html(r.area)}</td><td>${frappe.utils.escape_html(r.message)}</td></tr>`
		)
		.join("");
	frappe.msgprint({
		title: __("Setup Check"),
		indicator: errors ? "red" : warnings ? "orange" : "green",
		message: `<p>${__("Errors")}: <b>${errors}</b> &nbsp; ${__("Warnings")}: <b>${warnings}</b></p>
			<table class="table table-bordered table-sm"><tbody>${body}</tbody></table>`,
		wide: true,
	});
}

function show_import_result(res) {
	const list = (rows) => rows.map((r) => `<li>${frappe.utils.escape_html(r)}</li>`).join("");
	const created = __("Created", null, "Resto Import");
	const skipped = __("Skipped", null, "Resto Import");
	const failed = __("Failed", null, "Resto Import");
	let html = `<p>${created}: <b>${res.created.length}</b> &nbsp; ${skipped}: <b>${res.skipped.length}</b> &nbsp; ${failed}: <b>${res.failed.length}</b></p>`;
	if (res.failed.length) {
		html += `<p><b>${failed}</b></p><ul>${list(res.failed)}</ul>`;
	}
	frappe.msgprint({ title: __("Import Result"), message: html, wide: true });
}
