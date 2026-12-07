// The suppliers page (D-334): see resto/public/js/parties.js.
frappe.pages["resto-suppliers"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: resto.parties.KINDS.Supplier.title(), single_column: true });
	wrapper.resto_suppliers = new resto.parties.Page(page, "Supplier");
};

frappe.pages["resto-suppliers"].on_page_show = function (wrapper) {
	if (wrapper.resto_suppliers) wrapper.resto_suppliers.load();
};
