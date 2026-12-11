"""Coupons (D-367): an offer of the type «Coupon», given to an order by typing its code.

A coupon is the order's discount: a % (up to a most) or an amount, worked out again each time the
order's dishes change. It is outside the cashier's discount limit, as the manager set it ahead, and it
is never together with a discount typed by hand. Its uses are the orders that have it, so a cancelled
order gives its use back by itself. Each time one is put on an order it is logged.
"""

import unicodedata

import frappe
from frappe import _
from frappe.utils import cint, flt, now_datetime

from resto.resto import approval, offers
from resto.resto.utils import get_settings

GONE = ("Cancelled", "Merged")


def code_of(value):
	"""A code as it is kept: no spaces, capitals, and «٢٠٢٧» typed on an Arabic keypad is 2027."""
	return "".join(
		str(unicodedata.decimal(c)) if c.isdecimal() else c.upper() for c in str(value or "") if not c.isspace()
	)


def enabled(settings=None):
	return bool(cint((settings or get_settings()).get("coupons")))


def on_floor(settings=None):
	"""Whether the floor offers «Coupon»: allowed, and there is one to type."""
	return int(enabled(settings) and bool(frappe.db.exists("Resto Offer", {"offer_type": "Coupon", "enabled": 1})))


def terms(name):
	return frappe.db.get_value(
		"Resto Offer",
		name,
		[
			"name", "enabled", "coupon_discount", "discount_percentage", "coupon_amount", "max_discount", "min_total",
			"coupon_on_discounted", "max_uses", "max_uses_per_customer", "valid_from", "valid_upto", "from_time",
			"to_time", *offers.DAYS, *offers.TYPE_FLAGS.values(),
		],
		as_dict=True,
	)


def put(order, code):
	"""The coupon of this code on the order (a Resto Order not saved yet), or refused with why."""
	if not enabled():
		frappe.throw(_("Coupons are off in Resto Settings"))
	if cint(order.get("staff_meal")):
		frappe.throw(_("A staff meal has no bill"))
	if any(not cint(d.cancelled) for d in order.invoices):
		frappe.throw(_("Part of this order is paid: a coupon goes on before the payment"))
	if not order.get("coupon") and flt(order.discount_amount):
		frappe.throw(_("The order has a discount: take it off first, a coupon does not come on top of it"))
	code = code_of(code)
	# Locked: two orders taking a coupon's last use at the same moment wait for each other.
	name = frappe.db.get_value("Resto Offer", {"coupon_code": code, "offer_type": "Coupon"}, "name", for_update=True) if code else None
	coupon = terms(name) if name else None
	if not coupon or not cint(coupon.enabled):
		frappe.throw(_("No coupon has this code"))
	when = {
		"from_date": coupon.valid_from,
		"to_date": coupon.valid_upto,
		"from_s": offers._seconds(coupon.from_time),
		"to_s": offers._seconds(coupon.to_time),
		"days": [i for i, d in enumerate(offers.DAYS) if cint(coupon.get(d))],
	}
	if not offers.runs(when, now_datetime()):
		frappe.throw(_("The coupon {0} is not on now").format(frappe.bold(name)))
	short = shortfall(order, coupon)
	if short:
		frappe.throw(short)
	check_uses(order, coupon)
	order.coupon = name
	order.discount_reason = _("Coupon: {0}").format(name)
	order.flags.resto_coupon_put = True


def take_off(order):
	if any(not cint(d.cancelled) for d in order.invoices):
		frappe.throw(_("Part of this order is paid with its coupon: it cannot be taken off"))
	order.coupon = order.discount_reason = None
	order.discount_amount = order.discount_percentage = 0


def shortfall(order, coupon):
	"""Why the coupon gives nothing to the order as it is now, or None."""
	if not cint(coupon.get(offers.TYPE_FLAGS[order.order_type])):
		return _("The coupon {0} is not for {1} orders").format(frappe.bold(coupon.name), _(order.order_type, context="Resto"))
	if flt(order.net_total) < flt(coupon.min_total) - 0.005:
		return _("The coupon {0} is for orders of {1} or more").format(
			frappe.bold(coupon.name), frappe.format(coupon.min_total, "Currency")
		)
	return None


def check_uses(order, coupon):
	"""The coupon's uses, all together and by this customer. An open order holds its use. Locking reads:
	they see the order another cashier just saved, as the coupon's lock (put) was waited for."""
	used = """select count(*) from `tabResto Order` where coupon = %(coupon)s and name != %(order)s
		and status not in %(gone)s and (status in ('Open', 'Bill Requested') or discount_amount > 0)"""
	lock = " lock in share mode"
	values = {"coupon": coupon.name, "order": order.name or "", "gone": GONE, "customer": order.customer or "", "phone": order.phone or ""}
	if cint(coupon.max_uses) and frappe.db.sql(used + lock, values)[0][0] >= cint(coupon.max_uses):
		frappe.throw(_("The coupon {0} was used as many times as it allows").format(frappe.bold(coupon.name)))
	if cint(coupon.max_uses_per_customer):
		if not (order.customer or order.phone):
			frappe.throw(_("The coupon {0} is counted for each customer: choose the order's customer first").format(frappe.bold(coupon.name)))
		mine = " and ((customer = %(customer)s and %(customer)s != '') or (phone = %(phone)s and %(phone)s != ''))"
		if frappe.db.sql(used + mine + lock, values)[0][0] >= cint(coupon.max_uses_per_customer):
			frappe.throw(_("This customer already used the coupon {0}").format(frappe.bold(coupon.name)))


def amount(order, coupon):
	"""What the coupon takes off the order as it is now."""
	if shortfall(order, coupon):
		return 0
	base = flt(order.net_total)
	if not cint(coupon.coupon_on_discounted):
		base = sum(
			flt(d.amount)
			for d in order.items
			if d.kitchen_status != "Void" and not flt(d.get("line_discount_percentage")) and not d.get("set_offer")
		)
	if coupon.coupon_discount == "Amount":
		off = flt(coupon.coupon_amount)
	else:
		off = base * flt(coupon.discount_percentage) / 100
		if flt(coupon.max_discount):
			off = min(off, flt(coupon.max_discount))
	return flt(min(off, base, flt(order.net_total)), order.precision("discount_amount"))


def work_out(order):
	"""The order's discount from its coupon (Resto Order.calculate_totals). Once a part is paid the
	discount stays as it was when that part was billed."""
	if not order.get("coupon"):
		return
	before = order.before_doc
	order.discount_percentage = 0
	if any(not cint(d.cancelled) for d in order.invoices):
		if before:
			order.discount_amount = flt(before.discount_amount)
		return
	coupon = terms(order.coupon)
	if not coupon:
		return
	if before and (before.customer, before.phone) != (order.customer, order.phone) and order.status not in GONE:
		check_uses(order, coupon)
	order.discount_amount = amount(order, coupon)
	if order.flags.resto_coupon_put:
		approval.record("coupon", order.name, order.discount_amount, coupon.name)


def info(order):
	"""For the floor screen: the coupon's name, and why it gives nothing now."""
	coupon = terms(order.coupon) if order.get("coupon") else None
	if not coupon:
		return None
	paid = any(not cint(d.cancelled) for d in order.invoices)
	return {"name": coupon.name, "short": None if paid else frappe.utils.strip_html(shortfall(order, coupon) or "") or None}
