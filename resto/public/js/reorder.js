// An item's reorder level per warehouse (D-290), from the items page and the item setup grid (D-335).
frappe.provide("resto");

const num = (v) => String(flt(v, 3));

resto.reorder_dialog = function (it, { kitchen, warehouse, auto_reorder, on_saved } = {}) {
	const unit = __(it.stock_uom || "");
	let rows = [];
	const fill = () => {
		const r = rows.find((x) => x.warehouse === d.get_value("warehouse"));
		d.set_value("level", num(r ? r.level : 0));
		d.set_value("qty", r ? num(r.qty) : "");
		d.set_value("material_request_type", r ? r.type : "Purchase");
	};
	const d = new frappe.ui.Dialog({
		title: __("Reorder Level of {0}", [it.item_name || it.name], "Resto Items"),
		fields: [
			{
				fieldname: "warehouse",
				fieldtype: "Link",
				options: "Warehouse",
				label: __("Warehouse"),
				reqd: 1,
				default: warehouse || kitchen,
				get_query: () => ({ filters: { is_group: 0, disabled: 0 } }),
				onchange: () => fill(),
			},
			{
				fieldname: "level",
				fieldtype: "Data", // a Float field shows every decimal of the site's precision: 10.00000
				input_type: "number",
				label: `${__("Reorder Level", null, "Resto Items")} (${unit})`,
				description: __("When the stock falls to this quantity, the item is due to be ordered.", null, "Resto Items"),
			},
			{ fieldname: "qty", fieldtype: "Data", input_type: "number", label: `${__("Quantity to Order", null, "Resto Items")} (${unit})`, reqd: 1 },
			{
				fieldname: "material_request_type",
				fieldtype: "Select",
				label: __("Raises", null, "Resto Items"),
				options: ["Purchase", "Transfer", "Material Issue", "Manufacture"].map((v) => ({ value: v, label: __(v) })),
				default: "Purchase",
			},
			{
				fieldname: "note",
				fieldtype: "HTML",
				options: auto_reorder
					? ""
					: `<div class="text-muted small">${frappe.utils.escape_html(
							__("The daily reorder check is off in Stock Settings: the level shows in the reports but raises no material request.", null, "Resto Items")
					  )}</div>`,
			},
		],
		primary_action_label: __("Save"),
		primary_action: (v) => save(v),
		secondary_action_label: __("Remove", null, "Resto Items"),
		secondary_action: () => save({ warehouse: d.get_value("warehouse"), remove: 1 }),
	});
	d.show();
	frappe.call("resto.resto.items.get_reorder", { item_code: it.name }).then((r) => {
		rows = r.message || [];
		fill();
	});

	// The row for the warehouse chosen, or none with «حذف».
	function save(values) {
		if (!values.warehouse) return;
		if (!values.remove && [values.level || 0, values.qty].some((v) => v === "" || isNaN(Number(v)))) {
			frappe.msgprint(__("Enter the level and the quantity as numbers", null, "Resto Items"));
			return;
		}
		frappe
			.call({ method: "resto.resto.items.set_reorder", args: { item_code: it.name, ...values }, freeze: true })
			.then(() => frappe.call("resto.resto.items.get_reorder", { item_code: it.name }))
			.then((r) => {
				const rows = r.message || [];
				d.hide();
				frappe.show_alert({ message: __("Reorder level saved", null, "Resto Items"), indicator: "green" });
				on_saved && on_saved(rows);
			});
	}
};
