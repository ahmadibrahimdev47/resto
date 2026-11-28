"""The price grid (D-299): every selling price of a dish on one row, one column per price list (the
base list and each order type's own, D-298). A cell saves the dish's Item Price in that list: a new
one, a changed one, or none (removed: the dish is then sold at the base list's price)."""

import json

import frappe
from frappe import _
from frappe.utils import cint, flt, get_datetime, getdate
from frappe.utils.nestedset import get_descendants_of

from resto.resto import pricing
from resto.resto.utils import MANAGER, get_settings

MAX_ROWS = 500


def can_edit():
	"""The restaurant manager, or whoever may change item prices anyway."""
	return MANAGER in frappe.get_roles() or bool(frappe.has_permission("Item Price", "write"))


def _check():
	if not can_edit():
		frappe.throw(_("Only a manager changes prices"), frappe.PermissionError)


def columns(settings=None):
	"""[{price_list, currency, types}]: the base list, then each order type's own list."""
	settings = settings or get_settings()
	base = pricing.base_price_list(settings)
	if not base:
		frappe.throw(_("Set a POS Profile or a Selling Price List in Resto Settings first"))
	cols = {base: {"price_list": base, "base": 1, "types": []}}
	for order_type in pricing.ORDER_TYPES:
		plist = pricing.type_price_list(order_type, settings) or base
		cols.setdefault(plist, {"price_list": plist, "base": 0, "types": []})["types"].append(order_type)
	out = list(cols.values())
	for c in out:
		c["currency"] = frappe.db.get_value("Price List", c["price_list"], "currency")
	return out


def _menu_filters(settings, item_group=None):
	filters = [["disabled", "=", 0], ["is_sales_item", "=", 1], ["has_variants", "=", 0]]
	groups = None
	if settings.get("menu_item_group"):
		groups = {settings.menu_item_group, *get_descendants_of("Item Group", settings.menu_item_group)}
	if item_group:
		mine = {item_group, *get_descendants_of("Item Group", item_group)}
		groups = groups & mine if groups is not None else mine
	if groups is not None:
		filters.append(["item_group", "in", list(groups) or [""]])
	return filters


def _current(item_codes, price_list, stock_uoms, day):
	"""{item: (Item Price name, rate)} as pricing.price_row picks them, for many items at once."""
	if not item_codes:
		return {}
	out = {}
	for row in frappe.get_all(
		"Item Price",
		filters={"price_list": price_list, "selling": 1, "item_code": ("in", list(item_codes))},
		fields=["name", "item_code", "price_list_rate", "customer", "valid_from", "valid_upto", "uom"],
		order_by="valid_from desc, modified desc",
	):
		if row.item_code in out or row.customer:
			continue
		if row.valid_from and get_datetime(row.valid_from).date() > day:
			continue
		if row.valid_upto and get_datetime(row.valid_upto).date() < day:
			continue
		if row.uom and row.uom != stock_uoms.get(row.item_code):
			continue
		out[row.item_code] = (row.name, flt(row.price_list_rate))
	return out


@frappe.whitelist()
def get_grid(search=None, item_group=None):
	"""The menu's dishes with their price in each column; None where a list has no price."""
	_check()
	settings = get_settings()
	cols = columns(settings)
	or_filters = None
	search = (search or "").strip()
	if search:
		like = f"%{search}%"
		or_filters = [["item_name", "like", like], ["name", "like", like]]
	items = frappe.get_all(
		"Item",
		filters=_menu_filters(settings, item_group),
		or_filters=or_filters,
		fields=["name", "item_name", "item_group", "stock_uom"],
		order_by="item_group asc, item_name asc",
		limit=MAX_ROWS + 1,
	)
	more = len(items) > MAX_ROWS
	items = items[:MAX_ROWS]
	codes = [i.name for i in items]
	uoms = {i.name: i.stock_uom for i in items}
	day = getdate()
	current = {c["price_list"]: _current(codes, c["price_list"], uoms, day) for c in cols}
	for i in items:
		i.prices = {plist: (rows[i.name][1] if i.name in rows else None) for plist, rows in current.items()}
	groups = sorted({i.item_group for i in frappe.get_all("Item", filters=_menu_filters(settings), fields=["item_group"])})
	return {"columns": cols, "items": items, "more": more, "groups": groups}


@frappe.whitelist(methods=["POST"])
def save_prices(changes):
	"""changes: [{item_code, price_list, rate}]; rate empty or None removes the dish's price in that
	list. Only the grid's lists, only the menu's dishes. All or nothing."""
	_check()
	changes = json.loads(changes) if isinstance(changes, str) else (changes or [])
	settings = get_settings()
	cols = {c["price_list"]: c for c in columns(settings)}
	day = getdate()
	done = {"set": 0, "removed": 0}
	for ch in changes:
		item_code, plist = ch.get("item_code"), ch.get("price_list")
		if plist not in cols:
			frappe.throw(_("Price list {0} is not one of the restaurant's price lists").format(frappe.bold(plist)))
		item = frappe.db.get_value("Item", item_code, ["stock_uom", "is_sales_item", "has_variants"], as_dict=True)
		if not item or not cint(item.is_sales_item) or cint(item.has_variants):
			frappe.throw(_("Item {0} cannot be sold").format(frappe.bold(item_code)))
		rate = ch.get("rate")
		row = pricing.price_row(item_code, plist, day)
		if rate in (None, ""):
			if cols[plist]["base"] and row:
				# Without a base price a dish has no price at all on the floor's orders.
				frappe.throw(_("{0} needs a price in the base price list {1}").format(frappe.bold(item_code), frappe.bold(plist)))
			if row:
				frappe.delete_doc("Item Price", row.name, ignore_permissions=True)
				done["removed"] += 1
			continue
		rate = flt(rate)
		if rate < 0:
			frappe.throw(_("The price of {0} cannot be negative").format(frappe.bold(item_code)))
		if row:
			if flt(row.price_list_rate) == rate:
				continue
			doc = frappe.get_doc("Item Price", row.name)
			doc.price_list_rate = rate
			doc.flags.ignore_permissions = True
			doc.save()
		else:
			doc = frappe.get_doc(
				{
					"doctype": "Item Price",
					"item_code": item_code,
					"price_list": plist,
					"price_list_rate": rate,
					"uom": item.stock_uom,
					"selling": 1,
				}
			)
			doc.flags.ignore_permissions = True
			doc.insert()
		done["set"] += 1
	return done
