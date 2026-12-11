import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt, getdate

from resto.resto.offers import CACHE_KEY
from resto.resto.set_offers import KINDS


class RestoOffer(Document):
	"""A discount on dishes set ahead by the manager (D-361): applied by itself to a dish added to an
	order while the offer runs (resto.resto.offers), or to a number of dishes together (D-363,
	resto.resto.set_offers)."""

	def validate(self):
		self.offer_type = self.offer_type or "Dish Discount"
		is_coupon = self.offer_type == "Coupon"
		by_dish = self.offer_type not in KINDS and not is_coupon
		if (self.offer_type == "Discount on a Quantity" or (by_dish and self.discount_type == "Percentage")) and not 0 < flt(self.discount_percentage) <= 100:
			frappe.throw(_("Discount % must be more than 0 and at most 100"))
		if is_coupon:
			self.validate_coupon()
		else:
			self.coupon_code = None
		if self.offer_type == "Combo":
			self.validate_combo()
		elif not by_dish and not is_coupon:
			self.validate_quantity()
		if by_dish and self.discount_type == "Offer Price" and flt(self.offer_price) < 0:
			frappe.throw(_("The offer price cannot be below zero"))
		if self.valid_from and self.valid_upto and getdate(self.valid_upto) < getdate(self.valid_from):
			frappe.throw(_("To Date cannot be before From Date"))
		if bool(self.from_time) != bool(self.to_time):
			frappe.throw(_("Set both From Time and To Time, or neither"))
		if self.from_time and str(self.from_time) == str(self.to_time):
			frappe.throw(_("From Time and To Time cannot be the same"))
		if not (self.dine_in or self.takeaway or self.delivery):
			frappe.throw(_("Tick at least one order type"))
		self.validate_dishes(self.items)
		if self.offer_type == "Buy and Get":
			self.validate_dishes(self.get_items)
		else:
			self.set("get_items", [])

	def validate_quantity(self):
		if cint(self.buy_qty) < (1 if self.offer_type == "Buy and Get" else 2):
			frappe.throw(_("Enter the number of dishes the offer is for"))
		if cint(self.max_sets) < 0:
			frappe.throw(_("Most Times per Order cannot be below zero"))
		if self.offer_type == "Buy and Get":
			if cint(self.get_qty) < 1:
				frappe.throw(_("Enter the number of gifts"))
			if not 0 < flt(self.get_percent) <= 100:
				frappe.throw(_("Discount % must be more than 0 and at most 100"))
		if self.offer_type == "Any Quantity for a Price" and flt(self.set_price) <= 0:
			frappe.throw(_("Enter the price of the dishes together"))

	def validate_coupon(self):
		"""D-367: its code, and what it takes off."""
		from resto.resto.coupons import code_of

		self.set("items", [])
		self.coupon_code = code_of(self.coupon_code)
		if len(self.coupon_code) < 3:
			frappe.throw(_("The coupon's code is 3 letters or digits at least"))
		other = frappe.db.get_value("Resto Offer", {"coupon_code": self.coupon_code, "name": ("!=", self.name or "")}, "name")
		if other:
			frappe.throw(_("The code {0} belongs to the coupon {1}").format(frappe.bold(self.coupon_code), frappe.bold(other)))
		self.coupon_discount = self.coupon_discount or "Percentage"
		if self.coupon_discount == "Amount":
			if flt(self.coupon_amount) <= 0:
				frappe.throw(_("Enter the amount the coupon takes off"))
		elif not 0 < flt(self.discount_percentage) <= 100:
			frappe.throw(_("Discount % must be more than 0 and at most 100"))
		for field in ("max_discount", "min_total", "max_uses", "max_uses_per_customer"):
			if flt(self.get(field)) < 0:
				frappe.throw(_("{0} cannot be below zero").format(_(self.meta.get_label(field))))

	def validate_combo(self):
		"""D-364: its price, and for each choice the dishes to pick from and how many."""
		if flt(self.combo_price) <= 0:
			frappe.throw(_("Enter the combo's price"))
		self.set("items", [])
		count = {}
		for row in self.choices:
			row.slot = (row.slot or "").strip()
			if not row.slot or bool(row.item_code) == bool(row.item_group):
				frappe.throw(_("Row {0}: write the choice's name, and a dish or a menu group").format(row.idx))
			if flt(row.extra_price) < 0:
				frappe.throw(_("Row {0}: the extra price cannot be below zero").format(row.idx))
			# How many to pick belongs to the choice: the first of its rows says it.
			row.qty = count.setdefault(row.slot, max(cint(row.qty), 1))
		if sum(count.values()) < 2:
			frappe.throw(_("A combo is two dishes or more"))

	def validate_dishes(self, rows):
		seen = set()
		for row in rows:
			if bool(row.item_code) == bool(row.item_group):
				frappe.throw(_("Row {0}: choose a dish or a menu group, not both").format(row.idx))
			key = row.item_code or row.item_group
			if key in seen:
				frappe.throw(_("Row {0}: {1} is listed twice").format(row.idx, frappe.bold(key)))
			seen.add(key)

	def on_update(self):
		frappe.cache.delete_value(CACHE_KEY)

	def on_trash(self):
		frappe.cache.delete_value(CACHE_KEY)
