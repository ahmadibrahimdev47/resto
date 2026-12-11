"""Prices by order type (D-298). Resto Settings' Selling Price List (else its POS Profile's) is the base
list. Dine in, takeaway and delivery may each have their own selling list. A list needs only the dishes
whose price differs: a dish with no price in its order type's list is sold at the base list's price."""

from contextlib import contextmanager

import frappe
from frappe import _
from frappe.utils import cint, flt, get_datetime, getdate

from resto.resto.utils import get_settings

ORDER_TYPES = ("Dine In", "Takeaway", "Delivery")
TYPE_FIELDS = {
	"Dine In": "dine_in_price_list",
	"Takeaway": "takeaway_price_list",
	"Delivery": "delivery_price_list",
}


def base_price_list(settings=None):
	"""The list every order falls back to: Resto Settings, else its POS Profile's."""
	settings = settings or get_settings()
	return settings.get("selling_price_list") or (
		frappe.db.get_value("POS Profile", settings.pos_profile, "selling_price_list") if settings.get("pos_profile") else None
	)


def type_price_list(order_type, settings=None):
	"""The list set for this order type, if any (not the base)."""
	settings = settings or get_settings()
	field = TYPE_FIELDS.get(order_type)
	return (settings.get(field) if field else None) or None


def order_price_list(order_type, settings=None):
	settings = settings or get_settings()
	return type_price_list(order_type, settings) or base_price_list(settings)


def lists_by_type(settings=None):
	"""{order type: its own list}, for the types that have one different from the base."""
	settings = settings or get_settings()
	base = base_price_list(settings)
	out = {}
	for order_type in ORDER_TYPES:
		plist = type_price_list(order_type, settings)
		if plist and plist != base:
			out[order_type] = plist
	return out


def item_price(item_code, price_list, day=None):
	"""The item's selling price valid on day in price_list, None when it has none there. Not a
	customer's own price, and in the stock unit (or no unit), the latest one to start."""
	row = price_row(item_code, price_list, day)
	return flt(row.price_list_rate) if row else None


def price_row(item_code, price_list, day=None):
	"""The Item Price that prices the item on day in price_list (see item_price), or None."""
	if not item_code or not price_list:
		return None
	day = getdate(day)
	rows = frappe.get_all(
		"Item Price",
		filters={"item_code": item_code, "price_list": price_list, "selling": 1},
		fields=["name", "price_list_rate", "customer", "valid_from", "valid_upto", "uom"],
		order_by="valid_from desc, modified desc",
	)
	stock_uom = frappe.get_cached_value("Item", item_code, "stock_uom")
	for row in rows:
		if row.customer:
			continue
		if row.valid_from and get_datetime(row.valid_from).date() > day:
			continue
		if row.valid_upto and get_datetime(row.valid_upto).date() < day:
			continue
		if row.uom and row.uom != stock_uom:
			continue
		return row
	return None


def order_rate(item_code, price_list, base=None, throw=True):
	"""The price of a dish on an order of price_list: its own price there, else the base list's."""
	rate = item_price(item_code, price_list)
	if rate is None and base and base != price_list:
		rate = item_price(item_code, base)
	if rate is not None:
		return rate
	if not throw:
		return 0
	frappe.throw(
		_("Item {0} has no price in price list {1}").format(frappe.bold(item_code), frappe.bold(price_list))
	)


def list_prices(price_list, day=None, item_codes=None):
	"""{item: price} valid on day in price_list (not a customer's own; the latest one to start)."""
	if not price_list:
		return {}
	day = getdate(day)
	filters = {"price_list": price_list, "selling": 1}
	if item_codes is not None:
		if not item_codes:
			return {}
		filters["item_code"] = ("in", list(item_codes))
	prices = {}
	for p in frappe.get_all(
		"Item Price",
		filters=filters,
		fields=["item_code", "price_list_rate", "customer", "valid_from", "valid_upto"],
		order_by="valid_from asc, modified asc",
	):
		if p.customer or (p.valid_from and getdate(p.valid_from) > day) or (p.valid_upto and getdate(p.valid_upto) < day):
			continue
		prices[p.item_code] = flt(p.price_list_rate)
	return prices


@contextmanager
def lists_unchanged(item_codes):
	"""Billing writes no price on a price list (D-369). With Stock Settings' «auto insert» on, ERPNext adds
	the price of an invoice row as the item's list price when it has none (and «update existing» changes
	the one it has), if the user may write Item Prices: an open price typed once, a delivery fee or a
	discounted price would become the menu's. Whatever it wrote for these items is taken back, in the same
	transaction, with its message. The settings stay as they are for every other document."""
	watched = [f for f in ("auto_insert_price_list_rate_if_missing", "update_existing_price_list_rate") if cint(frappe.db.get_single_value("Stock Settings", f))]
	item_codes = list({c for c in item_codes if c})
	if not watched or not item_codes:
		yield
		return

	def prices():
		rows = frappe.get_all(
			"Item Price",
			filters={"item_code": ("in", item_codes)},
			fields=["name", "item_code", "price_list", "price_list_rate"],
		)
		return {r.name: r for r in rows}

	before, told = prices(), len(frappe.message_log)
	yield
	written = []
	for name, row in prices().items():
		if name not in before:
			frappe.delete_doc("Item Price", name, ignore_permissions=True, force=True, delete_permanently=True)
		elif flt(row.price_list_rate) != flt(before[name].price_list_rate):
			frappe.db.set_value("Item Price", name, "price_list_rate", before[name].price_list_rate, update_modified=False)
		else:
			continue
		written.append(row)
	if written:
		frappe.local.message_log = frappe.message_log[:told] + [
			m
			for m in frappe.message_log[told:]
			if not (m.get("alert") and any(r.item_code in str(m.get("message")) and r.price_list in str(m.get("message")) for r in written))
		]


def price_list_problem(price_list, base=None):
	"""Why a list cannot price orders: missing, disabled, not selling, or another currency than base."""
	row = frappe.db.get_value("Price List", price_list, ["enabled", "selling", "currency"], as_dict=True)
	if not row:
		return _("Price list {0} does not exist").format(frappe.bold(price_list))
	if not row.enabled:
		return _("Price list {0} is disabled").format(frappe.bold(price_list))
	if not row.selling:
		return _("Price list {0} is not a selling price list").format(frappe.bold(price_list))
	if base and base != price_list:
		currency = frappe.db.get_value("Price List", base, "currency")
		if currency and row.currency != currency:
			return _("Price list {0} is in {1}, the base price list {2} in {3}: use one currency").format(
				frappe.bold(price_list), row.currency, frappe.bold(base), currency
			)
	return None
