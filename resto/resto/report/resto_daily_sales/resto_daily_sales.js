frappe.query_reports["Resto Daily Sales"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			default: frappe.defaults.get_user_default("Company"),
			reqd: 1,
		},
		{
			fieldname: "from_date",
			label: __("From Date"),
			fieldtype: "Date",
			default: frappe.datetime.add_days(frappe.datetime.get_today(), -6),
			reqd: 1,
		},
		{
			fieldname: "to_date",
			label: __("To Date"),
			fieldtype: "Date",
			default: frappe.datetime.get_today(),
			reqd: 1,
		},
		{
			fieldname: "view",
			label: __("View", null, "Resto Daily Reports"),
			fieldtype: "Select",
			options: [
				{ value: "Days", label: __("Days", null, "Resto Daily Reports") },
				{ value: "Items by Day", label: __("Items by Day", null, "Resto Daily Reports") },
			],
			default: "Days",
			on_change: (report) => {
				const items = report.get_filter_value("view") === "Items by Day";
				["show", "item_group", "item_code"].forEach((f) => report.get_filter(f).toggle(items));
				report.get_filter("payments").toggle(!items);
				report.refresh();
			},
		},
		{
			fieldname: "show",
			label: __("Show", null, "Resto Daily Reports"),
			fieldtype: "Select",
			options: [
				{ value: "Qty", label: __("Quantity", null, "Resto Daily Reports") },
				{ value: "Net Sales", label: __("Net Sales") },
			],
			default: "Qty",
			hidden: 1,
		},
		{
			// A column per mode of payment, the drawer is checked against it; off for a narrower view.
			fieldname: "payments",
			label: __("Payment Methods", null, "Resto Daily Reports"),
			fieldtype: "Check",
			default: 1,
		},
		{ fieldname: "item_group", label: __("Item Group"), fieldtype: "Link", options: "Item Group", hidden: 1 },
		{ fieldname: "item_code", label: __("Item"), fieldtype: "Link", options: "Item", hidden: 1 },
	],
	onload: (report) => {
		const items = report.get_filter_value("view") === "Items by Day";
		["show", "item_group", "item_code"].forEach((f) => report.get_filter(f).toggle(items));
		report.get_filter("payments").toggle(!items);
	},
};

// The total row (is_total, added by the report) in bold; its date cell says Total.
frappe.query_reports["Resto Daily Sales"].formatter = function (value, row, column, data, default_formatter) {
	if (data && data.is_total) {
		return `<b>${column.fieldtype === "Date" ? __("Total") : default_formatter(value, row, column, data)}</b>`;
	}
	return default_formatter(value, row, column, data);
};
