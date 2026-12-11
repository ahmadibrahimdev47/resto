// What was made or printed while a device had no connection: its paper against its bill (D-362).
frappe.query_reports["Resto Offline Orders"] = {
	initial_depth: 1,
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
			default: frappe.datetime.get_today(),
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
			// A shift replaces the dates: from its opening to its closing (or now).
			fieldname: "shift",
			label: __("Shift"),
			fieldtype: "Link",
			options: "Resto Shift",
		},
		{
			fieldname: "temp_no",
			label: __("Temporary No."),
			fieldtype: "Data",
		},
		{
			// The mark its temporary numbers start with.
			fieldname: "device",
			label: __("Device"),
			fieldtype: "Data",
		},
		{
			fieldname: "show",
			label: __("Show", null, "Resto"),
			fieldtype: "Select",
			options: [
				{ value: "All Orders", label: __("All Orders") },
				{ value: "Exceptions", label: __("Needs a Look") },
			],
			default: "All Orders",
		},
	],
	formatter(value, row, column, data, default_formatter) {
		if (data && value && (column.fieldname === "sales_invoice" || column.fieldname === "ticket")) {
			const doctype = column.fieldname === "ticket" ? "Resto Kitchen Ticket" : "Sales Invoice";
			return String(value)
				.split(", ")
				.map((name) => frappe.utils.get_form_link(doctype, name, true))
				.join("، ");
		}
		// Typed on a device (a customer's dish note, a name): shown as text.
		if (value && ["paper", "note", "device", "user_name"].includes(column.fieldname)) value = frappe.utils.escape_html(String(value));
		value = default_formatter(value, row, column, data);
		if (column.fieldname === "result_label" && data && data.result_color) {
			return `<span class="indicator-pill ${data.result_color}">${value}</span>`;
		}
		return data && !data.indent && column.fieldname === "paper" ? `<strong>${value}</strong>` : value;
	},
};
