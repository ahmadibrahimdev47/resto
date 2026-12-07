const CTX = "Resto Orders Register";

frappe.query_reports["Resto Orders Register"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			default: frappe.defaults.get_user_default("Company"),
			reqd: 1,
		},
		{ fieldname: "from_date", label: __("From Date"), fieldtype: "Date", default: frappe.datetime.get_today(), reqd: 1 },
		{ fieldname: "to_date", label: __("To Date"), fieldtype: "Date", default: frappe.datetime.get_today(), reqd: 1 },
		{
			fieldname: "view",
			label: __("View", null, "Resto Daily Reports"),
			fieldtype: "Select",
			options: [
				{ value: "Orders", label: __("Orders", null, "Resto Daily Reports") },
				{ value: "Invoices", label: __("Sales Invoices", null, CTX) },
			],
			default: "Orders",
		},
		{
			fieldname: "order_type",
			label: __("Order Type"),
			fieldtype: "Select",
			options: [
				{ value: "", label: "" },
				{ value: "Dine In", label: __("Dine In") },
				{ value: "Takeaway", label: __("Takeaway") },
				{ value: "Delivery", label: __("Delivery", null, "Resto") },
			],
		},
		{ fieldname: "cashier", label: __("Cashier"), fieldtype: "Link", options: "User" },
		{ fieldname: "shift", label: __("Shift"), fieldtype: "Link", options: "Resto Shift" },
		{ fieldname: "waiter", label: __("Waiter"), fieldtype: "Link", options: "User" },
		{ fieldname: "mode_of_payment", label: __("Mode of Payment"), fieldtype: "Link", options: "Mode of Payment" },
		{
			fieldname: "status",
			label: __("Status"),
			fieldtype: "Select",
			options: [
				{ value: "", label: "" },
				...["Paid", "Returned", "Return", "Open", "Bill Requested", "Posted", "Cancelled", "Merged"].map((s) => ({
					value: s,
					label: __(s, null, CTX),
				})),
			],
		},
	],
};

// The bills of an order link each to its invoice; the total row in bold.
frappe.query_reports["Resto Orders Register"].formatter = function (value, row, column, data, default_formatter) {
	if (data && data.is_total) {
		return `<b>${column.fieldname === "ref" ? __("Total") : default_formatter(value, row, column, data)}</b>`;
	}
	if (column.fieldname === "invoices" && value) {
		return String(value)
			.split(", ")
			.map((name) => `<a href="/app/sales-invoice/${encodeURIComponent(name)}">${frappe.utils.escape_html(name)}</a>`)
			.join("، ");
	}
	return default_formatter(value, row, column, data);
};
