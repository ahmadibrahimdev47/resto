// The customers page (D-334): see resto/public/js/parties.js.
frappe.pages["resto-customers"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: resto.parties.KINDS.Customer.title(), single_column: true });
	wrapper.resto_customers = new resto.parties.Page(page, "Customer");
};

frappe.pages["resto-customers"].on_page_show = function (wrapper) {
	if (wrapper.resto_customers) wrapper.resto_customers.load();
};
