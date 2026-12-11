"""Delivery areas and their fees (D-365).

Resto Settings lists the areas, each with its fee; an order's area gives its fee, and an order with no
area takes the default fee. The fee may still be typed on an order (a farther street, a guest the house
delivers to free): every fee other than the area's is logged with who changed it, from what to what,
marked on the order, and shown at the shift's close and in the voids and discounts report. With «Changing
the Delivery Fee Needs a Manager» it also needs a manager's PIN, as a void does.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt

from resto.resto import approval
from resto.resto.utils import CASHIER, get_settings, has_role

EPS = 0.005


def zones(settings=None):
	"""[{zone, fee}], as Resto Settings lists them."""
	return [{"zone": z.zone, "fee": flt(z.fee)} for z in (settings or get_settings()).get("delivery_zones") or [] if z.zone]


def usual_fee(zone=None, settings=None):
	"""The area's fee, else the default one."""
	settings = settings or get_settings()
	return next((z["fee"] for z in zones(settings) if z["zone"] == zone), flt(settings.delivery_fee))


def customer_zone(customer, settings=None):
	"""The area the customer's last delivery went to, while it is still on the list."""
	zone = frappe.db.get_value("Customer", customer, "resto_delivery_zone") if customer else None
	return zone if any(z["zone"] == zone for z in zones(settings)) else None


def check(order):
	"""The order's area and fee, each time it is saved (Resto Order.validate).

	A new area brings its own fee, unless a fee was typed with it (flags.resto_fee_typed). A fee other
	than the usual one is the cashier's to give, and is logged."""
	before = order.before_doc
	if order.order_type != "Delivery" or cint(order.get("staff_meal")):
		order.delivery_fee = order.usual_delivery_fee = 0
		order.delivery_zone = order.delivery_fee_by = None
		return
	settings = get_settings()
	order.delivery_zone = (order.delivery_zone or "").strip() or None
	new = not before or before.order_type != "Delivery"
	if not order.delivery_zone and new:
		order.delivery_zone = customer_zone(order.customer, settings)
	old_fee = flt(before.delivery_fee) if before else 0
	fee_changed = abs(flt(order.delivery_fee) - old_fee) > EPS
	moved = new or (before.delivery_zone or None) != order.delivery_zone
	if moved or fee_changed:
		if any(not cint(d.cancelled) for d in order.invoices):
			frappe.throw(_("The delivery fee is already billed"))
	if moved:
		if order.delivery_zone and not any(z["zone"] == order.delivery_zone for z in zones(settings)):
			frappe.throw(_("{0} is not one of the delivery areas in Resto Settings").format(frappe.bold(order.delivery_zone)))
		order.usual_delivery_fee = usual_fee(order.delivery_zone, settings)
		if not (fee_changed or order.flags.resto_fee_typed):
			order.delivery_fee = order.usual_delivery_fee
	if flt(order.delivery_fee) < 0:
		frappe.throw(_("Delivery fee cannot be negative"))

	fee, usual = flt(order.delivery_fee), flt(order.usual_delivery_fee)
	if abs(fee - usual) <= EPS:
		order.delivery_fee_by = None
		return
	if before and not moved and abs(fee - old_fee) <= EPS:
		return
	if not has_role(CASHIER):
		frappe.throw(_("Only a cashier can change the delivery fee"), frappe.PermissionError)
	details = _("Area: {0} · usual fee {1} · from {2} to {3}").format(
		order.delivery_zone or "—", f"{usual:g}", f"{(usual if new else old_fee):g}", f"{fee:g}"
	)
	if cint(settings.get("delivery_fee_approval")):
		ok = order.flags.resto_approval or {}
		approval.approve("delivery_fee", order.name, abs(usual - fee), ok.get("approver"), ok.get("pin"), details)
	else:
		approval.record("delivery_fee", order.name, abs(usual - fee), details)
	order.delivery_fee_by = frappe.session.user


def remember(order):
	"""The customer's area for their next order."""
	if order.order_type == "Delivery" and order.customer and order.delivery_zone:
		if frappe.db.get_value("Customer", order.customer, "resto_delivery_zone") != order.delivery_zone:
			frappe.db.set_value("Customer", order.customer, "resto_delivery_zone", order.delivery_zone, update_modified=False)


def changed_fees(orders):
	"""Of these orders, those whose fee was changed from the usual one: [{order, order_no, zone, usual,
	fee, by}]."""
	if not orders:
		return []
	return frappe.get_all(
		"Resto Order",
		filters={"name": ("in", list(orders)), "delivery_fee_by": ("is", "set")},
		fields=["name", "order_no", "delivery_zone", "usual_delivery_fee", "delivery_fee", "delivery_fee_by"],
		order_by="opened_at",
	)
