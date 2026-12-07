frappe.query_reports["Resto Main Accounts"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			default: frappe.defaults.get_user_default("Company"),
			reqd: 1,
		},
		{ fieldname: "date", label: __("Date"), fieldtype: "Date", default: frappe.datetime.get_today(), reqd: 1 },
	],
};

// Each balance opens the General Ledger of its account, from the start of the year to the date.
frappe.query_reports["Resto Main Accounts"].formatter = function (value, row, column, data, default_formatter) {
	const text = default_formatter(value, row, column, data);
	if (column.fieldname !== "balance" || !data || !data.account) return text;
	const f = frappe.query_report.get_filter_values();
	const to = f.date || frappe.datetime.get_today();
	const params = new URLSearchParams({
		company: f.company,
		from_date: `${to.slice(0, 4)}-01-01`,
		to_date: to,
		account: JSON.stringify([data.account]),
		group_by: "Group by Voucher (Consolidated)",
	});
	return `<a href="/app/query-report/General Ledger?${params}">${text}</a>`;
};
