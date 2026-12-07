import frappe


def execute():
	"""The run-out suggestion starts on (D-327), on sites that already have Resto Settings."""
	if not _stored("sold_out_suggest"):
		frappe.db.set_single_value("Resto Settings", "sold_out_suggest", 1)


def _stored(field):
	# tabSingles has no creation column: get_value's default order by creation fails on it.
	return frappe.db.sql("select 1 from `tabSingles` where doctype = 'Resto Settings' and field = %s", field)
