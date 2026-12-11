import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate


class RestoOffer(Document):
	"""A discount on dishes set ahead by the manager (D-361): applied by itself to a dish added to an
	order while the offer runs (resto.resto.offers)."""

	def validate(self):
		if self.discount_type == "Percentage" and not 0 < flt(self.discount_percentage) <= 100:
			frappe.throw(_("Discount % must be more than 0 and at most 100"))
		if self.discount_type == "Offer Price" and flt(self.offer_price) < 0:
			frappe.throw(_("The offer price cannot be below zero"))
		if self.valid_from and self.valid_upto and getdate(self.valid_upto) < getdate(self.valid_from):
			frappe.throw(_("To Date cannot be before From Date"))
		if bool(self.from_time) != bool(self.to_time):
			frappe.throw(_("Set both From Time and To Time, or neither"))
		if self.from_time and str(self.from_time) == str(self.to_time):
			frappe.throw(_("From Time and To Time cannot be the same"))
		if not (self.dine_in or self.takeaway or self.delivery):
			frappe.throw(_("Tick at least one order type"))
		seen = set()
		for row in self.items:
			if bool(row.item_code) == bool(row.item_group):
				frappe.throw(_("Row {0}: choose a dish or a menu group, not both").format(row.idx))
			key = row.item_code or row.item_group
			if key in seen:
				frappe.throw(_("Row {0}: {1} is listed twice").format(row.idx, frappe.bold(key)))
			seen.add(key)

	def on_update(self):
		frappe.cache.delete_value("resto_offers")

	def on_trash(self):
		frappe.cache.delete_value("resto_offers")
