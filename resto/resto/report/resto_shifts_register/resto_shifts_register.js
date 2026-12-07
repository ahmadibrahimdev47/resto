frappe.query_reports["Resto Shifts Register"] = {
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
		{ fieldname: "to_date", label: __("To Date"), fieldtype: "Date", default: frappe.datetime.get_today(), reqd: 1 },
		{
			fieldname: "view",
			label: __("View", null, "Resto Daily Reports"),
			fieldtype: "Select",
			options: [
				{ value: "Shifts", label: __("Shifts", null, "Resto Shifts Register") },
				{ value: "Cashiers", label: __("Cashiers", null, "Resto Shifts Register") },
			],
			default: "Shifts",
		},
		{ fieldname: "cashier", label: __("Cashier"), fieldtype: "Link", options: "User" },
		{ fieldname: "shift", label: __("Shift"), fieldtype: "Link", options: "Resto Shift" },
		{
			fieldname: "status",
			label: __("Status"),
			fieldtype: "Select",
			options: [
				{ value: "", label: "" },
				{ value: "Open", label: __("Open", null, "Resto Shift") },
				{ value: "Closed", label: __("Closed", null, "Resto Shift") },
			],
		},
	],
};

// A shift's bills open the orders register for that shift (then each bill opens its invoice); a
// shift's name opens the shift. The total row in bold.
frappe.query_reports["Resto Shifts Register"].formatter = function (value, row, column, data, default_formatter) {
	if (data && data.is_total) {
		return `<b>${["label", "cashier"].includes(column.fieldname) && value ? __("Total") : default_formatter(value, row, column, data)}</b>`;
	}
	if (data && data.shift && ["bills", "label"].includes(column.fieldname)) {
		const filters = frappe.query_report.get_filter_values();
		const route =
			column.fieldname === "label"
				? `/app/resto-shift/${encodeURIComponent(data.shift)}`
				: `/app/query-report/Resto Orders Register?${new URLSearchParams({
						company: filters.company,
						from_date: (data.opened || "").slice(0, 10) || filters.from_date,
						to_date: (data.closed || "").slice(0, 10) || frappe.datetime.get_today(),
						view: "Invoices",
						shift: data.shift,
				  })}`;
		return `<a href="${route}">${frappe.utils.escape_html(String(value ?? ""))}</a>`;
	}
	return default_formatter(value, row, column, data);
};
