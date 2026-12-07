frappe.query_reports["Resto Daily Purchases"] = {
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
				{ value: "Suppliers by Day", label: __("Suppliers by Day", null, "Resto Daily Reports") },
				{ value: "Bills", label: __("Bills", null, "Resto Daily Reports") },
				{ value: "Items by Day", label: __("Items by Day", null, "Resto Daily Reports") },
			],
			default: "Days",
			on_change: (report) => {
				report.get_filter("show").toggle(report.get_filter_value("view") === "Items by Day");
				report.refresh();
			},
		},
		{
			fieldname: "show",
			label: __("Show", null, "Resto Daily Reports"),
			fieldtype: "Select",
			options: [
				{ value: "Qty", label: __("Quantity", null, "Resto Daily Reports") },
				{ value: "Amount", label: __("Amount") },
				{ value: "Average Rate", label: __("Average Rate", null, "Resto Daily Reports") },
			],
			default: "Qty",
			hidden: 1,
		},
		{ fieldname: "supplier", label: __("Supplier"), fieldtype: "Link", options: "Supplier" },
		{ fieldname: "item_group", label: __("Item Group"), fieldtype: "Link", options: "Item Group" },
		{ fieldname: "item_code", label: __("Item"), fieldtype: "Link", options: "Item" },
		{
			fieldname: "warehouse",
			label: __("Warehouse"),
			fieldtype: "Link",
			options: "Warehouse",
			get_query: () => ({ filters: { company: frappe.query_report.get_filter_value("company") } }),
		},
	],
	onload: (report) => {
		report.get_filter("show").toggle(report.get_filter_value("view") === "Items by Day");
	},
	// The total row (is_total, added by the report) in bold; its date cell says Total.
	formatter(value, row, column, data, default_formatter) {
		if (data && data.is_total) {
			// The total row links nowhere: its label is plain text.
			const text =
				column.fieldtype === "Date"
					? __("Total")
					: column.fieldtype === "Link"
						? frappe.utils.escape_html(value || "")
						: default_formatter(value, row, column, data);
			return `<b>${text}</b>`;
		}
		return default_formatter(value, row, column, data);
	},
};
