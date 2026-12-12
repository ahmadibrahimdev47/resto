"""«نفد اليوم» (D-326): a dish marked sold out for the rest of the business day.

The floor shows it faded and the server refuses to add it; the kitchen marks it from its screen. A
mark holds for its business day only (Resto Settings "Business Day Starts At"), so the next day
starts with the whole menu and nothing has to clear it. Each mark is a Resto Sold Out row: who
marked it and when, and who put it back on the menu.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt, now_datetime, nowdate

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
def get_state(station=None):
	"""What is out and the dishes that can be marked; from a kitchen screen showing one station,
	the dishes that station makes."""
	require_role(KITCHEN, WAITER, CASHIER)
	menu = _menu()
	if station:
		from resto.resto.routing import get_station

		menu = [i for i in menu if get_station(i["item_code"], i["item_group"]) == station]
	return {**state(), "menu": menu}


def _menu():
	"""The dishes that can be marked: the floor's menu (a manual mark on the menu item, never read
	from its stock)."""
	from resto.resto.floor import menu_data

	try:
		items = menu_data()["items"]
	except frappe.ValidationError:
		return []
	return [{"item_code": i["item_code"], "item_name": i["item_name"], "item_group": i["item_group"]} for i in items]


def _check_marking():
	if not enabled():
		frappe.throw(_("Marking dishes sold out is turned off in Resto Settings"))
	if not can_mark():
		frappe.throw(_("You are not allowed to do this."), frappe.PermissionError)


@frappe.whitelist(methods=["POST"])
def set_sold_out(item_code, out=1):
	"""Mark a dish sold out for today (out=1) or put it back on the menu (out=0)."""
	_check_marking()
	_set(item_code, out)
	publish("sold_out")
	return state()


def _set(item_code, out):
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


# --------------------------------------------------------------------------- a prepared ingredient ran out


def suggest_on():
	return enabled() and bool(cint(get_settings().get("sold_out_suggest")))


def _dismissed_key(item_code):
	return f"resto_prep_out_dismissed:{item_code}"


def _ran_out():
	"""The prepared ingredients at or below zero in the kitchen store that had stock once, with
	when they were last stocked: a run-out is told once per restock."""
	warehouse = get_settings().kitchen_warehouse
	if not warehouse:
		return []
	from resto.resto.doctype.resto_recipe.resto_recipe import PREPARED

	rows = frappe.db.sql(
		"""select r.item as item_code, i.item_name, i.stock_uom, b.actual_qty,
			(select max(timestamp(sle.posting_date, sle.posting_time)) from `tabStock Ledger Entry` sle
				where sle.item_code = r.item and sle.warehouse = b.warehouse and sle.actual_qty > 0 and sle.is_cancelled = 0) as stocked_at
		from `tabResto Recipe` r
		join `tabItem` i on i.name = r.item
		join `tabBin` b on b.item_code = r.item and b.warehouse = %(warehouse)s
		where r.recipe_type = %(prepared)s and r.is_active = 1 and b.actual_qty <= 0""",
		{"warehouse": warehouse, "prepared": PREPARED},
		as_dict=True,
	)
	once = {r.item_code: r for r in rows if r.stocked_at}
	return list(once.values())


def _recipe_uses():
	"""{ingredient: the menu dishes whose own recipe has it, in its ingredients or its sides}. It reads
	every recipe line: once per request for all the ingredients, never once per dish."""
	from resto.resto.doctype.resto_recipe.resto_recipe import MENU

	uses = {}
	for r in frappe.db.sql(
		"""select r.item, ri.item_code from `tabResto Recipe` r
		join `tabResto Recipe Item` ri on ri.parent = r.name and ri.parenttype = 'Resto Recipe' and ri.parentfield in ('items', 'sides')
		where r.recipe_type = %s and r.is_active = 1""",
		MENU,
		as_dict=True,
	):
		uses.setdefault(r.item_code, set()).add(r.item)
	return uses


def _dishes_using(prep_item, uses):
	"""The menu dishes whose recipe uses the prepared ingredient, also through a dish used inside
	another. uses: _recipe_uses()."""
	found, todo = set(), [prep_item]
	while todo:
		for dish in uses.get(todo.pop(), ()):
			if dish not in found:
				found.add(dish)
				todo.append(dish)
	return found


def _suggestion(row, station, menu, out, uses):
	from resto.resto.routing import get_station

	using = _dishes_using(row.item_code, uses)
	dishes = [i for i in menu if i["item_code"] in using and i["item_code"] not in out]
	if station:
		dishes = [i for i in dishes if get_station(i["item_code"], i["item_group"]) == station]
	if not dishes:
		return None
	return {
		"prep_item": row.item_code,
		"prep_name": row.item_name,
		"qty": row.actual_qty,
		"dishes": [{"item_code": i["item_code"], "item_name": i["item_name"]} for i in dishes],
		**_prep_hint(row.item_code, row.stock_uom),
	}


def _prep_hint(prep_item, stock_uom):
	"""For «تحضير» on a suggestion (D-331): whether this user records prep, the stock unit, and the
	recipe's yield as the hint."""
	recipe = _prep_recipe(prep_item)
	return {
		"can_prep": int(bool(recipe) and frappe.has_permission("Resto Prep", "create")),
		"uom": stock_uom,
		"yield_qty": recipe.quantity if recipe else 0,
		"yield_uom": recipe.uom if recipe else "",
	}


def _prep_recipe(prep_item):
	from resto.resto.doctype.resto_recipe.resto_recipe import PREPARED

	return frappe.db.get_value(
		"Resto Recipe", {"item": prep_item, "recipe_type": PREPARED, "is_active": 1}, ["name", "quantity", "uom"], as_dict=True
	)


def prep_suggestions(station=None):
	"""For the kitchen screen (D-327), the floor and «محتاج انتباهك» (D-328): each prepared
	ingredient that ran out, with the dishes on the menu that use it (those the station makes, on a
	kitchen screen of one station) and are not marked yet. A suggestion only: nothing is marked
	until someone presses «نفد اليوم». Either button, pressed on any screen, ends it on all of them
	until the ingredient is stocked again and runs out again."""
	if not suggest_on():
		return []
	ran_out = [r for r in _ran_out() if frappe.db.get_default(_dismissed_key(r.item_code)) != str(r.stocked_at)]
	if not ran_out:
		return []
	menu, out, uses = _menu(), out_codes(), _recipe_uses()
	return [s for s in (_suggestion(r, station, menu, out, uses) for r in ran_out) if s]


def _ran_out_row(prep_item):
	row = next((r for r in _ran_out() if r.item_code == prep_item), None)
	if not row:
		frappe.throw(_("{0} is in stock again").format(frappe.bold(prep_item)))
	return row


@frappe.whitelist(methods=["POST"])
def suggestion_mark(prep_item, station=None, dishes=None):
	"""«نفد اليوم» on a suggestion: the dishes it listed are marked, by whoever pressed it; with
	`dishes`, only those ticked of them (D-331): a sauce in many trays need not close all of them."""
	_check_marking()
	row = _ran_out_row(prep_item)
	suggestion = _suggestion(row, station, _menu(), out_codes(), _recipe_uses())
	listed = [d["item_code"] for d in (suggestion or {}).get("dishes") or []]
	if dishes is not None:
		ticked = set(frappe.parse_json(dishes) if isinstance(dishes, str) else dishes)
		listed = [d for d in listed if d in ticked]
	for item_code in listed:
		_set(item_code, 1)
	# Answered: the suggestion ends on every screen (D-328), as «ليس الآن» does.
	_answered(prep_item, row)
	publish("sold_out")
	return state()


def _answered(prep_item, row):
	frappe.db.set_default(_dismissed_key(prep_item), str(row.stocked_at))


@frappe.whitelist(methods=["POST"])
def suggestion_dismiss(prep_item):
	"""«ليس الآن»: hidden until the ingredient is stocked again and runs out again."""
	require_role(KITCHEN, WAITER, CASHIER)
	_answered(prep_item, _ran_out_row(prep_item))
	publish("sold_out")


@frappe.whitelist(methods=["POST"])
def suggestion_dismiss_all(prep_items):
	"""«ليس الآن» on the one line a screen shows (D-330): every ingredient it listed, each until it is
	stocked again and runs out again. One already answered elsewhere or stocked again is passed."""
	require_role(KITCHEN, WAITER, CASHIER)
	items = frappe.parse_json(prep_items) if isinstance(prep_items, str) else prep_items
	ran_out = {r.item_code: r for r in _ran_out()}
	for item in items or []:
		if item in ran_out:
			_answered(item, ran_out[item])
	publish("sold_out")


@frappe.whitelist(methods=["POST"])
def quick_prep(prep_item, qty):
	"""«تحضير» on a suggestion (D-331): a daily prep of that one prepared item, recorded as the daily
	prep is (Resto Prep, its Manufacture entry from the recipe, in the kitchen store). Submitted when
	this user may submit the prep, so it is in stock at once and the run-out ends everywhere; else
	saved for the manager to approve. A raw item short stops it with the stock's own message."""
	if not frappe.has_permission("Resto Prep", "create"):
		frappe.throw(_("You are not allowed to do this."), frappe.PermissionError)
	if flt(qty) <= 0:
		frappe.throw(_("Enter the prepared quantity", context="Resto Sold Out"))
	recipe = _prep_recipe(prep_item)
	if not recipe:
		frappe.throw(_("{0} has no active prepared ingredient recipe").format(frappe.bold(prep_item)))
	settings = get_settings()
	doc = frappe.get_doc(
		{
			"doctype": "Resto Prep",
			"company": settings.company,
			"posting_date": nowdate(),
			"warehouse": settings.kitchen_warehouse,
			"items": [{"recipe": recipe.name, "item_code": prep_item, "qty": flt(qty)}],
			"remarks": _("Prepared after it ran out", context="Resto Sold Out"),
		}
	)
	doc.insert()
	submitted = frappe.has_permission("Resto Prep", "submit", doc)
	note = None
	if submitted:
		was_below_zero = flt(frappe.db.get_value("Bin", {"item_code": prep_item, "warehouse": doc.warehouse}, "actual_qty")) < 0
		doc.submit()
		publish("sold_out")
		if was_below_zero:
			# Said plainly with the result (D-332), in place of the stock ledger's own popup.
			_drop_negative_stock_warning()
			note = _(
				"Some of it was sold before its prep was recorded, so the cost of what was sold meanwhile was estimated.",
				context="Resto Sold Out",
			)
	return {"name": doc.name, "submitted": int(bool(submitted)), "note": note, "state": state()}


def _drop_negative_stock_warning():
	"""The stock ledger's popup on an entry that covers stock gone below zero."""
	title = _("Warning on Negative Stock")
	log = getattr(frappe.local, "message_log", None) or []
	frappe.local.message_log = [m for m in log if (frappe.parse_json(m) if isinstance(m, str) else m).get("title") != title]
