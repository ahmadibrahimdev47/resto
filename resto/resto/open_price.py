"""Dishes with an open price (D-366): the fish of the day by its weight, a dish made to order.

The dish is ticked «Open Price» on its Item, and Resto Settings allows it. The cashier types its price
(and what it is) when adding it; the menu's price, when it has one, is only proposed. The line keeps
the price typed whatever the order's type becomes, takes part in no offer, and is logged with who typed
it. Above the dish's highest price, if it has one, a manager's PIN is needed, as for a void.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt

from resto.resto import approval
from resto.resto.utils import CASHIER, get_settings, has_role


def enabled(settings=None):
	return bool(cint((settings or get_settings()).get("open_price_items")))


def dishes(settings=None):
	"""{dish: its highest price with no approval, 0 for none}, while Resto Settings allows them."""
	if not enabled(settings):
		return {}
	return {
		i.name: flt(i.resto_open_price_max)
		for i in frappe.get_all("Item", filters={"resto_open_price": 1, "disabled": 0}, fields=["name", "resto_open_price_max"])
	}


def is_open(item_code, settings=None):
	return enabled(settings) and bool(cint(frappe.get_cached_value("Item", item_code, "resto_open_price")))


def typed(order, it, approver=None, pin=None):
	"""The price typed for a dish being added, checked and logged; None for an ordinary dish. A staff
	meal is taken at cost: it has no price to type."""
	item_code, price = it.get("item_code"), it.get("price")
	if cint(order.get("staff_meal")):
		return None
	name = frappe.bold(frappe.get_cached_value("Item", item_code, "item_name") or item_code)
	if not is_open(item_code):
		if price in (None, ""):
			return None
		frappe.throw(_("{0} is sold at the menu's price: it has no open price").format(name))
	if price in (None, ""):
		frappe.throw(_("{0} has an open price: type its price").format(name))
	if not has_role(CASHIER):
		frappe.throw(_("Only a cashier can add a dish with an open price"), frappe.PermissionError)
	price = flt(price, frappe.get_precision("Resto Order Item", "rate") or 2)
	if price <= 0:
		frappe.throw(_("{0}: the price must be more than zero").format(name))

	qty = flt(it.get("qty") or 1)
	most = flt(frappe.get_cached_value("Item", item_code, "resto_open_price_max"))
	details = " · ".join(
		filter(
			None,
			[
				f"{qty:g} × {frappe.get_cached_value('Item', item_code, 'item_name')}",
				_("Price: {0}").format(f"{price:g}"),
				(it.get("notes") or "").strip(),
			],
		)
	)
	if most and price > most + 0.005:
		details += " · " + _("Highest price with no approval: {0}").format(f"{most:g}")
		approval.approve("open_price", order.name, price * qty, approver, pin, details)
	else:
		approval.record("open_price", order.name, price * qty, details)
	return price
