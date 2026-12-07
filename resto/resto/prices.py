"""The price grid (D-299): every selling price of a dish on one row, one column per price list (the
base list and each order type's own, D-298). A cell saves the dish's Item Price in that list: a new
one, a changed one, or none (removed: the dish is then sold at the base list's price).

The item setup sheet (D-335) adds, on the same rows, the item's default warehouse, its reorder level
and quantity for that warehouse, and what that warehouse holds now; and shows raw materials and
prepared items too, not only the menu's dishes."""

import json
import math

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, get_datetime, getdate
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


KINDS = ("menu", "raw", "prep", "all")


def _kind_filters(settings, kind, item_group=None):
	"""The rows of «النوع» (D-335): the menu's dishes (as before), raw materials (stock, bought, not
	sold), prepared items (an active prepared ingredient recipe), or every item."""
	if kind not in KINDS or kind == "menu":
		return _menu_filters(settings, item_group)
	filters = [["disabled", "=", 0], ["has_variants", "=", 0]]
	if item_group:
		filters.append(["item_group", "in", [item_group, *get_descendants_of("Item Group", item_group)]])
	if kind == "raw":
		filters += [["is_stock_item", "=", 1], ["is_purchase_item", "=", 1], ["is_sales_item", "=", 0]]
	elif kind == "prep":
		from resto.resto.doctype.resto_recipe.resto_recipe import PREPARED

		made = frappe.get_all("Resto Recipe", filters={"recipe_type": PREPARED, "is_active": 1}, pluck="item")
		filters.append(["name", "in", made or [""]])
	return filters


def _defaults(codes, company):
	"""{item: its default warehouse for the company} (Item Defaults)."""
	if not codes:
		return {}
	return {
		r.parent: r.default_warehouse
		for r in frappe.get_all(
			"Item Default",
			filters={"parenttype": "Item", "parent": ("in", list(codes)), "company": company},
			fields=["parent", "default_warehouse"],
		)
	}


def _held(pairs):
	"""{(item, warehouse): actual qty}."""
	if not pairs:
		return {}
	return {
		(b.item_code, b.warehouse): flt(b.actual_qty)
		for b in frappe.get_all(
			"Bin",
			filters={"item_code": ("in", list({p[0] for p in pairs})), "warehouse": ("in", list({p[1] for p in pairs}))},
			fields=["item_code", "warehouse", "actual_qty"],
		)
	}


@frappe.whitelist()
def get_grid(search=None, item_group=None, kind="menu"):
	"""The items with their price in each column (None where a list has no price, and no prices for
	an item not sold), and for a stock item its default warehouse, its reorder row there and what the
	warehouse holds now (D-335). A stock item with no default warehouse reads the kitchen's."""
	_check()
	from resto.resto.items import reorder_levels

	settings = get_settings()
	cols = columns(settings)
	or_filters = None
	search = (search or "").strip()
	if search:
		like = f"%{search}%"
		or_filters = [["item_name", "like", like], ["name", "like", like]]
	items = frappe.get_all(
		"Item",
		filters=_kind_filters(settings, kind, item_group),
		or_filters=or_filters,
		fields=["name", "item_name", "item_group", "stock_uom", "is_sales_item", "is_stock_item"],
		order_by="item_group asc, item_name asc",
		limit=MAX_ROWS + 1,
	)
	more = len(items) > MAX_ROWS
	items = items[:MAX_ROWS]
	codes = [i.name for i in items]
	uoms = {i.name: i.stock_uom for i in items}
	day = getdate()
	current = {c["price_list"]: _current(codes, c["price_list"], uoms, day) for c in cols}
	defaults = _defaults(codes, settings.company)
	levels = reorder_levels([i.name for i in items if i.is_stock_item])
	kitchen = settings.get("kitchen_warehouse")
	for i in items:
		i.prices = (
			{plist: (rows[i.name][1] if i.name in rows else None) for plist, rows in current.items()} if i.is_sales_item else None
		)
		if not i.is_stock_item:
			continue
		i.warehouse = defaults.get(i.name)
		here = i.warehouse or kitchen
		mine = levels.get(i.name, [])
		row = next((r for r in mine if r.warehouse == here), None)
		i.reorder_level = row.level if row else None
		i.reorder_qty = row.qty if row else None
		i.reorder_other = len([r for r in mine if r.warehouse != here])
	held = _held({(i.name, i.warehouse or kitchen) for i in items if i.is_stock_item and (i.warehouse or kitchen)})
	for i in items:
		if i.is_stock_item:
			i.actual_qty = held.get((i.name, i.warehouse or kitchen), 0)
	groups = sorted({i.item_group for i in frappe.get_all("Item", filters=_kind_filters(settings, kind), fields=["item_group"])})
	return {
		"columns": cols,
		"items": items,
		"more": more,
		"groups": groups,
		"warehouses": frappe.get_all(
			"Warehouse", filters={"is_group": 0, "disabled": 0, "company": settings.company}, pluck="name", order_by="name"
		),
		"kitchen_warehouse": kitchen,
		"auto_reorder": cint(frappe.db.get_single_value("Stock Settings", "auto_indent")),
	}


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


# --------------------------------------------------------------------------- the item setup sheet (D-335)


@frappe.whitelist(methods=["POST"])
def save_setup(changes):
	"""changes: [{item_code, price_list, rate}] (a price, as save_prices), [{item_code, warehouse}]
	(the default warehouse) and [{item_code, level, qty}] (the reorder row for the item's default
	warehouse, the new one when it changes in the same save). Saved item by item: an item that fails
	is reported and the others are kept."""
	_check()
	changes = json.loads(changes) if isinstance(changes, str) else (changes or [])
	by_item = {}
	for ch in changes:
		by_item.setdefault(ch.get("item_code"), []).append(ch)
	saved, errors = [], []
	for item_code, rows in by_item.items():
		frappe.db.savepoint("resto_item_setup")
		try:
			_save_item(item_code, rows)
			saved.append(item_code)
		except Exception as e:
			frappe.db.rollback(save_point="resto_item_setup")
			frappe.clear_messages()
			errors.append({"item_code": item_code, "message": str(e) or e.__class__.__name__})
	return {"saved": saved, "errors": errors}


def _save_item(item_code, rows):
	from resto.resto.items import set_reorder

	settings = get_settings()
	warehouse = next((r["warehouse"] for r in rows if "warehouse" in r), None)
	if warehouse:
		_set_default_warehouse(item_code, warehouse, settings.company)
	reorder = next((r for r in rows if "level" in r or "qty" in r), None)
	if reorder:
		here = warehouse or _defaults([item_code], settings.company).get(item_code) or settings.get("kitchen_warehouse")
		if not here:
			frappe.throw(_("Choose the item's default warehouse first"))
		level, qty = reorder.get("level"), reorder.get("qty")
		if level in (None, "") and qty in (None, ""):
			set_reorder(item_code, here, remove=1)
		else:
			from resto.resto.items import reorder_levels

			was = next((r for r in reorder_levels([item_code]).get(item_code, []) if r.warehouse == here), None)
			level = flt(level)
			# No quantity typed: the one there, else the level itself.
			qty = flt(qty) if qty not in (None, "") else (was.qty if was and was.qty else level)
			set_reorder(item_code, here, level=level, qty=qty, material_request_type=(was.type if was else "Purchase"))
	prices = [r for r in rows if "price_list" in r]
	if prices:
		save_prices(json.dumps(prices))


def _set_default_warehouse(item_code, warehouse, company):
	"""The item's default warehouse for the company (its Item Defaults row), written alone as the
	reorder rows are (items.set_reorder): the manager need not have the right to change the item."""
	from resto.resto.items import _touched

	item = frappe.db.get_value("Item", item_code, ["is_stock_item", "has_variants"], as_dict=True)
	if not item or not item.is_stock_item:
		frappe.throw(_("Only a stock item has a default warehouse"))
	wh = frappe.db.get_value("Warehouse", warehouse, ["is_group", "disabled", "company"], as_dict=True)
	if not wh or wh.is_group or wh.disabled or wh.company != company:
		frappe.throw(_("Choose a warehouse of {0} that holds stock").format(company))
	row = frappe.db.get_value("Item Default", {"parenttype": "Item", "parent": item_code, "company": company}, "name")
	if row:
		frappe.db.set_value("Item Default", row, "default_warehouse", warehouse)
	else:
		idx = cint(frappe.db.sql("select max(idx) from `tabItem Default` where parenttype = 'Item' and parent = %s", item_code)[0][0])
		frappe.get_doc(
			{
				"doctype": "Item Default",
				"parenttype": "Item",
				"parentfield": "item_defaults",
				"parent": item_code,
				"idx": idx + 1,
				"company": company,
				"default_warehouse": warehouse,
			}
		).db_insert()
	_touched(item_code, _("Default warehouse set to {0}").format(warehouse))


TRANSFERS = ("Material Transfer", "Material Transfer for Manufacture", "Send to Subcontractor")


@frappe.whitelist()
def suggest_levels(rows, days=3):
	"""«اقتراح الحد» (D-335): rows [{item_code, warehouse}] → {item: level}, the average a day of
	what left that warehouse over the last 30 days (not moved to another store) times days, rounded
	up to the unit (a whole-number unit to a whole number). An item that used none is left out."""
	_check()
	rows = json.loads(rows) if isinstance(rows, str) else (rows or [])
	days = max(flt(days), 0)
	since = add_days(getdate(), -30)
	out = {}
	for r in rows:
		item_code, warehouse = r.get("item_code"), r.get("warehouse")
		if not item_code or not warehouse:
			continue
		used = flt(
			frappe.db.sql(
				"""select -sum(sle.actual_qty) from `tabStock Ledger Entry` sle
				left join `tabStock Entry` se on sle.voucher_type = 'Stock Entry' and se.name = sle.voucher_no
				where sle.item_code = %(i)s and sle.warehouse = %(w)s and sle.actual_qty < 0 and sle.is_cancelled = 0
					and sle.posting_date >= %(d)s and coalesce(se.purpose, '') not in %(t)s""",
				{"i": item_code, "w": warehouse, "d": since, "t": TRANSFERS},
			)[0][0]
		)
		if used <= 0:
			continue
		level = used / 30 * days
		uom = frappe.get_cached_value("Item", item_code, "stock_uom")
		whole = cint(frappe.get_cached_value("UOM", uom, "must_be_whole_number")) if uom else 0
		out[item_code] = math.ceil(level) if whole else math.ceil(level * 1000 - 1e-9) / 1000
	return out
