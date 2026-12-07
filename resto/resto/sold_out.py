"""«نفد اليوم» (D-326): a dish marked sold out for the rest of the business day.

The floor shows it faded and the server refuses to add it; the kitchen marks it from its screen. A
mark holds for its business day only (Resto Settings "Business Day Starts At"), so the next day
starts with the whole menu and nothing has to clear it. Each mark is a Resto Sold Out row: who
marked it and when, and who put it back on the menu.
"""

import frappe
from frappe import _
from frappe.utils import cint, now_datetime

from resto.resto.utils import CASHIER, KITCHEN, WAITER, get_settings, has_role, publish, require_role

DOCTYPE = "Resto Sold Out"


def enabled():
	return bool(cint(get_settings().get("sold_out_enabled")))


def business_date(now=None):
	from resto.resto.kitchen import business_day_start

	return business_day_start(now or now_datetime()).date()


def _marking_roles():
	settings = get_settings()
	roles = []
	for field, role in (("sold_out_cashier", CASHIER), ("sold_out_kitchen", KITCHEN), ("sold_out_waiter", WAITER)):
		if cint(settings.get(field)):
			roles.append(role)
	return roles


def can_mark():
	"""Managers always; the other roles as Resto Settings says."""
	return enabled() and has_role(*_marking_roles())


def out_today():
	"""The dishes marked out in this business day, the first marked first."""
	if not enabled():
		return []
	return frappe.get_all(
		DOCTYPE,
		filters={"business_date": business_date(), "active": 1},
		fields=["item_code", "item_name", "marked_by", "marked_at"],
		order_by="marked_at asc",
	)


def out_codes():
	return {r.item_code for r in out_today()}


def check_items(codes):
	"""Refuse dishes marked out today."""
	out = out_codes() & {c for c in codes if c}
	if out:
		names = ", ".join(frappe.bold(frappe.get_cached_value("Item", c, "item_name") or c) for c in sorted(out))
		frappe.throw(_("Sold out today: {0}").format(names), title=_("Sold Out Today"))


def state():
	"""What a screen needs: whether marking is on, whether this user may mark, and what is out."""
	return {
		"enabled": int(enabled()),
		"can_mark": int(can_mark()),
		"items": [
			{
				"item_code": r.item_code,
				"item_name": r.item_name,
				"marked_by": frappe.utils.get_fullname(r.marked_by) if r.marked_by else "",
				"marked_at": r.marked_at,
			}
			for r in out_today()
		],
	}


@frappe.whitelist()
def get_state():
	require_role(KITCHEN, WAITER, CASHIER)
	return {**state(), "menu": _menu()}


def _menu():
	"""The dishes that can be marked: the floor's menu."""
	from resto.resto.floor import menu_data

	try:
		items = menu_data()["items"]
	except frappe.ValidationError:
		return []
	return [{"item_code": i["item_code"], "item_name": i["item_name"], "item_group": i["item_group"]} for i in items]


@frappe.whitelist(methods=["POST"])
def set_sold_out(item_code, out=1):
	"""Mark a dish sold out for today (out=1) or put it back on the menu (out=0)."""
	if not enabled():
		frappe.throw(_("Marking dishes sold out is turned off in Resto Settings"))
	if not can_mark():
		frappe.throw(_("You are not allowed to do this."), frappe.PermissionError)
	if not frappe.db.exists("Item", item_code):
		frappe.throw(_("Item {0} does not exist").format(frappe.bold(item_code)))
	day, now = business_date(), now_datetime()
	marked = frappe.get_all(DOCTYPE, filters={"item_code": item_code, "business_date": day, "active": 1}, pluck="name")
	if cint(out):
		if not marked:
			frappe.get_doc(
				{
					"doctype": DOCTYPE,
					"item_code": item_code,
					"item_name": frappe.get_cached_value("Item", item_code, "item_name"),
					"business_date": day,
					"active": 1,
					"marked_by": frappe.session.user,
					"marked_at": now,
				}
			).insert(ignore_permissions=True)
	else:
		for name in marked:
			frappe.db.set_value(DOCTYPE, name, {"active": 0, "cleared_by": frappe.session.user, "cleared_at": now})
	publish("sold_out")
	return state()
