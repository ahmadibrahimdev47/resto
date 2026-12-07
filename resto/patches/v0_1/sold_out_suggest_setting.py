import frappe


def execute():
	"""The run-out suggestion starts on (D-327), on sites that already have Resto Settings."""
	if frappe.db.get_value("Singles", {"doctype": "Resto Settings", "field": "sold_out_suggest"}, "value") is None:
		frappe.db.set_single_value("Resto Settings", "sold_out_suggest", 1)
