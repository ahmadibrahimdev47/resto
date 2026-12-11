// What each offer, combo and coupon brought in and gave away, beside the discounts by hand (D-372).
frappe.query_reports["Resto Offers and Discounts"] = {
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
			fieldname: "view",
			label: __("View", null, "Resto Daily Reports"),
			fieldtype: "Select",
			options: [
				{ value: "Offers", label: __("Offers") },
				{ value: "Bills", label: __("Bills", null, "Resto Daily Reports") },
			],
			default: "Offers",
		},
		{
			fieldname: "offer",
			label: __("Offer"),
			fieldtype: "Link",
			options: "Resto Offer",
		},
	],
	formatter(value, row, column, data, default_formatter) {
		// Typed by people: shown as text.
		if (value && ["label", "notes", "customer_name", "cashier"].includes(column.fieldname)) value = frappe.utils.escape_html(String(value));
		value = default_formatter(value, row, column, data);
		if (data && data.offer && column.fieldname === "label") {
			return `<a href="/app/resto-offer/${encodeURIComponent(data.offer)}">${value}</a>`;
		}
		if (data && data.is_total) return `<strong>${value}</strong>`;
		return value;
	},
};
