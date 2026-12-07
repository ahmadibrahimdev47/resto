frappe.query_reports["Resto Customer Insights"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			default: frappe.defaults.get_user_default('Company'),
			reqd: 1,
		},
		{
			fieldname: "from_date",
			label: __("From Date"),
			fieldtype: "Date",
			default: frappe.datetime.month_start(),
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
			fieldname: "include_walk_in",
			label: __("Include Walk-in Customer"),
			fieldtype: "Check",
			default: 0,
		},
	],
	// «الفواتير»: the customer's submitted invoices, in the system's list.
	formatter(value, row, column, data, default_formatter) {
		if (column.fieldname === "invoices" && data && data.customer) {
			const q = new URLSearchParams({ customer: data.customer, docstatus: 1 }).toString();
			return `<a href="/app/sales-invoice?${q}">${__("Invoices")}</a>`;
		}
		return default_formatter(value, row, column, data);
	},
};
