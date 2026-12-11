import frappe


def execute():
	"""Delivery orders made before the areas (D-365): their fee is their usual one, not a changed fee."""
	if frappe.db.has_column("Resto Order", "usual_delivery_fee"):
		frappe.db.sql(
			"""update `tabResto Order` set usual_delivery_fee = delivery_fee
			where order_type = 'Delivery' and ifnull(usual_delivery_fee, 0) = 0 and ifnull(delivery_fee_by, '') = ''"""
		)
