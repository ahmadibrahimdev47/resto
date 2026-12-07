import frappe


def execute():
	"""A cashier may add a supplier from «شراء بضاعة» (D-334), on sites that already have Resto Settings."""
	if not _stored("cashier_add_supplier"):
		frappe.db.set_single_value("Resto Settings", "cashier_add_supplier", 1)


def _stored(field):
	# tabSingles has no creation column: get_value's default order by creation fails on it.
	return frappe.db.sql("select 1 from `tabSingles` where doctype = 'Resto Settings' and field = %s", field)
