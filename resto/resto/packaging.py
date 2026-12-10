"""Packaging and automatic consumables (D-217, D-224).

A dish's recipe lists the boxes, cups and lids it takes (Packaging), each row ticked for the order
types that take it: takeaway and delivery by default, dine-in when a dine-in dish is served in it
too. Resto Settings lists the Automatic Consumables: what every order of the ticked types takes,
per order (a bag, a receipt roll) or per guest (napkins, a wet wipe, cutlery). The cashier may add
more of the rows marked for it to a big order.

They are billed as their own invoice lines, at no price, of the stock items themselves (Sales
Invoice Item.resto_packaging: "Dish" or "Order"). ERPNext then posts them as it posts any stock line:
out of the POS Profile's warehouse (the kitchen, which the Setup Check holds it to) at the valuation
rate, into that invoice's cost of goods sold. The dish's own bundle is never touched, so a dish used
inside another dish never brings its packaging. A return drops these lines: what was used is never
put back in stock.

The order type is read when the bill is made, so an order changed between dine-in and takeaway
before it is paid takes the consumables of what it is when it is paid. A bill split in parts takes,
for the dishes, what the order's billed dishes take in all after this part, in whole units where the
item counts in whole units (rounded up: half a box is a box), less what the order's other bills not
cancelled already took: the parts always add up to what the whole order takes, a cancelled part
included. The per-order and per-guest rows go on the first bill of the order that is not cancelled
(like the delivery fee).
"""

import json
import math
from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import cint, flt

from resto.resto.utils import get_settings

TYPE_FLAG = {"Dine In": "dine_in", "Takeaway": "takeaway", "Delivery": "delivery"}
DISH, ORDER = "Dish", "Order"
PER_GUEST = "Per Guest"
EPS = 1e-9
MAX_EXTRA = 50


def flag(order_type):
	return TYPE_FLAG.get(order_type)


def _whole(item_code):
	uom = frappe.get_cached_value("Item", item_code, "stock_uom")
	return bool(uom and cint(frappe.get_cached_value("UOM", uom, "must_be_whole_number")))


def _precision():
	"""The invoice line's quantity precision: what ERPNext stores, so what was taken is compared exactly."""
	return frappe.get_precision("Sales Invoice Item", "qty") or 3


def _units(item_code, qty):
	"""A quantity as it is taken: whole units (rounded up) for an item counted in whole units, else
	at the invoice's quantity precision."""
	if _whole(item_code):
		return math.ceil(flt(qty) - 1e-6)
	return flt(qty, _precision())


def per_dish(item_code, order_type):
	"""{stock item: stock qty} one dish takes on an order of this type."""
	from resto.resto.doctype.resto_recipe.resto_recipe import MENU, aggregate, get_active_recipe

	field = flag(order_type)
	name = field and get_active_recipe(item_code, MENU)
	if not name:
		return {}
	rows = frappe.get_cached_doc("Resto Recipe", name).get("packaging") or []
	return aggregate([r for r in rows if cint(r.get(field))])


def consumables():
	return get_settings().get("consumables") or []


def addable(order_type=None):
	"""The consumables the cashier may add more of: [{item_code, item_name, dine_in, takeaway, delivery}]."""
	field = flag(order_type) if order_type else None
	return [
		{
			"item_code": r.item_code,
			"item_name": r.item_name or r.item_code,
			**{f: cint(r.get(f)) for f in TYPE_FLAG.values()},
		}
		for r in consumables()
		if cint(r.can_add_more) and (not order_type or (field and cint(r.get(field))))
	]


def extras(order):
	"""{item: qty} the cashier added to this order, as stored."""
	try:
		data = json.loads(order.get("extra_packaging") or "{}")
	except ValueError:
		return {}
	if not isinstance(data, dict):
		return {}
	return {k: flt(v) for k, v in data.items() if flt(v) > EPS}


def guests(order):
	return max(cint(order.get("guests")), 1)


def per_order(order):
	"""{item: qty} the order takes once: the Automatic Consumables of its type (per guest times its
	guests) plus what the cashier added of the rows that may be added to it."""
	field = flag(order.order_type)
	out = defaultdict(float)
	if not field:
		return {}
	for row in consumables():
		if cint(row.get(field)):
			out[row.item_code] += flt(row.qty) * (guests(order) if row.basis == PER_GUEST else 1)
	allowed = {r["item_code"] for r in addable(order.order_type)}
	for item, qty in extras(order).items():
		if item in allowed:
			out[item] += min(cint(qty), MAX_EXTRA)
	return {k: v for k, v in out.items() if v > EPS}


def _billed(active_invoices, kind):
	"""{item: qty} of this kind of line on the order's bills not cancelled."""
	if not active_invoices:
		return {}
	return {
		r.item_code: flt(r.qty)
		for r in frappe.db.sql(
			"""select sii.item_code, sum(sii.stock_qty) qty from `tabSales Invoice Item` sii
			join `tabSales Invoice` si on si.name = sii.parent
			where sii.parent in %s and sii.resto_packaging = %s and si.docstatus < 2
			group by sii.item_code""",
			(list(active_invoices), kind),
			as_dict=True,
		)
	}


def _order_rows_billed(active_invoices):
	return bool(
		active_invoices
		and frappe.db.exists("Sales Invoice Item", {"parent": ("in", active_invoices), "resto_packaging": ORDER})
	)


def lines(order, to_bill, active_invoices):
	"""[(item, qty, kind)]: the packaging and consumable lines of this bill of the order."""
	if not flag(order.order_type):
		return []
	billing = {row.name: flt(qty) for row, qty in to_bill}
	need = defaultdict(float)
	for row in order.items:
		total = flt(row.billed_qty) + billing.get(row.name, 0)
		if total <= EPS:
			continue
		for item, qty in per_dish(row.item_code, order.order_type).items():
			need[item] += qty * total
	taken = _billed(active_invoices, DISH)
	out = []
	for item in need:
		qty = flt(_units(item, need[item]) - flt(taken.get(item)), _precision())
		if qty > 0:
			out.append((item, qty, DISH))
	if not _order_rows_billed(active_invoices):
		for item, qty in per_order(order).items():
			qty = _units(item, qty)
			if qty > 0:
				out.append((item, qty, ORDER))
	if out:
		check_items({item for item, _q, _k in out})
	return out


def check_items(items):
	"""Every packaging or consumable item can be billed at no price and taken from stock."""
	if cint(frappe.db.get_single_value("Selling Settings", "validate_selling_price")):
		# ERPNext would refuse a line sold below its valuation rate; these lines have no price.
		frappe.throw(
			_("Packaging and consumables are billed at no price, but Selling Settings checks the selling price against the valuation rate. Untick Validate Selling Price for Item Against Purchase Rate or Valuation Rate in Selling Settings.")
		)
	for code in items:
		problem = item_problem(code)
		if problem:
			frappe.throw(problem)


def item_problem(code):
	"""Why this item cannot be a packaging or consumable line, or None."""
	item = frappe.get_cached_value(
		"Item", code, ["item_name", "disabled", "is_stock_item", "is_sales_item", "has_variants", "has_batch_no", "has_serial_no"], as_dict=True
	)
	if not item:
		return _("Packaging or consumable {0} no longer exists").format(frappe.bold(code))
	name = frappe.bold(item.item_name or code)
	if item.disabled or item.has_variants:
		return _("Packaging or consumable {0} is disabled or is a template").format(name)
	if not item.is_stock_item:
		return _("Packaging or consumable {0} is not a stock item, so it would not be taken from stock").format(name)
	if not item.is_sales_item:
		return _("Packaging or consumable {0} is billed at no price on the bill: tick Allow Sales on the item").format(name)
	if item.has_batch_no or item.has_serial_no:
		return _("Packaging or consumable {0} has batch or serial numbers, which the bill cannot choose").format(name)
	return None


def packaging_negative_on():
	"""«السماح بالمخزون السالب لمواد التغليف» (D-356)."""
	return bool(cint(get_settings().get("packaging_allow_negative")))


def _packaging_groups():
	"""The packaging item group of Resto Settings and its subgroups."""
	group = get_settings().get("packaging_item_group")
	bounds = frappe.db.get_value("Item Group", group, ["lft", "rgt"]) if group else None
	if not bounds:
		return []
	return frappe.get_all("Item Group", filters={"lft": (">=", bounds[0]), "rgt": ("<=", bounds[1])}, pluck="name")


def packaging_items():
	"""Every packaging item (D-356): the packaging group's items, the recipes' packaging rows and
	the automatic consumables."""
	codes = set()
	groups = _packaging_groups()
	if groups:
		codes |= set(frappe.get_all("Item", filters={"item_group": ("in", groups)}, pluck="name"))
	codes |= set(
		frappe.get_all("Resto Recipe Item", filters={"parenttype": "Resto Recipe", "parentfield": "packaging"}, pluck="item_code")
	)
	codes |= {r.item_code for r in get_settings().get("consumables") or [] if r.item_code}
	codes.discard(None)
	return codes


def sync_negative_stock(codes=None):
	"""The setting on the items (D-356): on, every packaging stock item may go below zero; off, they
	go back to not. Items outside the packaging are never touched. Returns how many changed."""
	on = packaging_negative_on()
	codes = packaging_items() if codes is None else set(codes)
	if not codes:
		return 0
	changed = frappe.get_all(
		"Item",
		filters={"name": ("in", list(codes)), "is_stock_item": 1, "allow_negative_stock": 0 if on else 1},
		pluck="name",
	)
	if not on and cint(get_settings().get("prepared_allow_negative")):
		# A prepared ingredient keeps its own setting.
		prepared = set(frappe.get_all("Resto Recipe", filters={"recipe_type": "Prepared Ingredient", "item": ("in", changed)}, pluck="item")) if changed else set()
		changed = [c for c in changed if c not in prepared]
	for code in changed:
		frappe.db.set_value("Item", code, "allow_negative_stock", int(on), update_modified=False)
	return len(changed)


def item_validate(doc, method=None):
	"""A new item of the packaging group, or one moved into it, may go below zero while the setting
	is on (D-356)."""
	if not cint(doc.is_stock_item) or not packaging_negative_on():
		return
	if (doc.is_new() or doc.has_value_changed("item_group")) and doc.item_group in _packaging_groups():
		doc.allow_negative_stock = 1


def auto_transfer_on():
	"""«تحويل النقص تلقائيًا من مخزن آخر» (D-355), on unless turned off."""
	value = get_settings().get("auto_transfer_shortage")
	return value is None or bool(cint(value))


def _shortages(si):
	"""[(item, warehouse, needed, held)] of the stock items short in the bill's warehouse: the
	packaging and consumable rows, and what ERPNext posts for each dish row: its bundle's parts with
	the sides served (D-340), which ERPNext only lists when the bill is saved."""
	need = defaultdict(float)
	for d in si.items:
		warehouse = d.warehouse or si.get("set_warehouse")
		if d.get("resto_packaging"):
			need[(d.item_code, warehouse)] += flt(d.stock_qty or d.qty)
		else:
			for item, per_dish in _bundle_parts(d).items():
				need[(item, warehouse)] += flt(per_dish) * flt(d.stock_qty or d.qty)
	out = []
	for (item, warehouse), qty in need.items():
		if not cint(frappe.get_cached_value("Item", item, "is_stock_item")):
			continue
		have = flt(frappe.db.get_value("Bin", {"item_code": item, "warehouse": warehouse}, "actual_qty"))
		if have + EPS < qty:
			# An item that may go below zero is listed too: moved over when another store holds it
			# (D-356), else simply taken below zero.
			negative = cint(frappe.db.get_value("Item", item, "allow_negative_stock"))
			out.append((item, warehouse, qty, have, negative))
	return out


def check_stock(si, throw=True):
	"""A stock item short in the warehouse, named: before the bill is saved (throw), and on the bill
	shown before the payment is taken (the message, or None).

	Short here but held in another store of the company (D-343): with «تحويل النقص تلقائيًا» on
	(D-355) the shortfall is moved over when the bill is paid, and the bill goes through; the moves
	planned are left on si.flags.resto_transfers. Else the cashier is told what to do first."""
	si.flags.resto_transfers = []
	if cint(frappe.db.get_single_value("Stock Settings", "allow_negative_stock")):
		return None
	auto = auto_transfer_on()
	for item, warehouse, qty, have, negative in _shortages(si):
		name = frappe.bold(frappe.get_cached_value("Item", item, "item_name") or item)
		other = _stock_elsewhere(item, warehouse, si.get("company"))
		# Held in another store: moved over first, even for an item that may go below zero (D-356):
		# the stock is there, so the cost is the real one. A kitchen already below zero is brought
		# back to zero with it.
		short = _transfer_qty(item, qty - have)
		if other and auto and flt(other.actual_qty) + EPS >= short:
			si.flags.resto_transfers.append(
				frappe._dict(item_code=item, s_warehouse=other.warehouse, t_warehouse=warehouse, qty=short)
			)
			continue
		if negative:
			continue
		if other:
			# Another store of the company holds it (D-343): a transfer, not a purchase, is due.
			message = _("Not enough {0} in {1} for this bill: {2} needed, {3} in stock. {4} holds {5}: transfer it to {1} first; nothing was billed.").format(
				name,
				frappe.bold(warehouse),
				frappe.format(qty, "Float"),
				frappe.format(have, "Float"),
				frappe.bold(other.warehouse),
				frappe.format(other.actual_qty, "Float"),
			)
		else:
			message = _("Not enough {0} in {1} for this bill: {2} needed, {3} in stock. Receive it into stock first; nothing was billed.").format(
				name,
				frappe.bold(warehouse),
				frappe.format(qty, "Float"),
				frappe.format(have, "Float"),
			)
		if throw:
			frappe.throw(message)
		return message
	return None


def _transfer_qty(item_code, qty):
	"""The shortfall as it is moved: whole units rounded up for an item counted in whole units, else
	at the Stock Entry's quantity precision, never below what is missing."""
	if _whole(item_code):
		return math.ceil(flt(qty) - 1e-6)
	precision = frappe.get_precision("Stock Entry Detail", "qty") or 3
	return math.ceil(flt(qty) * 10**precision - 1e-6) / 10**precision


def transfer_note(si):
	"""What the bill moves by itself when it is paid (D-355), for the payment card; None when nothing."""
	moves = si.flags.get("resto_transfers") or []
	if not moves:
		return None
	return _("Short in the kitchen, moved over by itself when the bill is paid: {0}").format(
		"، ".join(
			_("{0} {1} from {2}").format(
				frappe.format(m.qty, "Float"),
				frappe.get_cached_value("Item", m.item_code, "item_name") or m.item_code,
				m.s_warehouse,
			)
			for m in moves
		)
	)


def post_transfers(si, order=None):
	"""The moves check_stock planned, posted as one Material Transfer before the bill's stock is
	taken (D-355): at the source's valuation, so the stock and the accounts stay exact. Rolled back
	with the bill if the bill fails; a bill cancelled later leaves it (the goods did move). Returns
	the Stock Entry's name, or None."""
	moves = si.flags.get("resto_transfers") or []
	if not moves:
		return None
	se = frappe.new_doc("Stock Entry")
	se.stock_entry_type = "Material Transfer"
	se.purpose = "Material Transfer"
	se.company = si.company
	se.resto_auto_transfer = 1
	se.remarks = _("Automatic transfer for a bill of order {0}: short in the kitchen").format(order or "")
	for m in moves:
		uom = frappe.get_cached_value("Item", m.item_code, "stock_uom")
		se.append(
			"items",
			{
				"item_code": m.item_code,
				"qty": m.qty,
				"uom": uom,
				"stock_uom": uom,
				"conversion_factor": 1,
				"s_warehouse": m.s_warehouse,
				"t_warehouse": m.t_warehouse,
			},
		)
	se.flags.ignore_permissions = True
	se.insert()
	se.submit()
	return se.name


def _stock_elsewhere(item, warehouse, company):
	"""The company's other warehouse holding the most of the item, or None."""
	if not company:
		return None
	rows = frappe.db.sql(
		"""select b.warehouse, b.actual_qty from `tabBin` b join `tabWarehouse` w on w.name = b.warehouse
		where b.item_code = %s and b.warehouse != %s and w.company = %s and w.is_group = 0 and w.disabled = 0
			and b.actual_qty > 0
		order by b.actual_qty desc limit 1""",
		(item, warehouse, company),
		as_dict=True,
	)
	return rows[0] if rows else None


def _bundle_parts(row):
	"""Stock qty per dish that ERPNext posts for a dish row: its Product Bundle's items, or, when the
	sides served were changed, what the sides check packs instead. {} for an item with no bundle."""
	if row.get("resto_sides"):
		from resto.resto import sides

		kept = len(frappe.local.message_log)
		try:
			return sides.dish_components(row.item_code, sides._loads(row.resto_sides, row.item_name))
		except frappe.ValidationError:
			# The invoice's own sides check refuses it with its message: nothing to add here.
			del frappe.local.message_log[kept:]
			return {}
	bundle = frappe.db.get_value("Product Bundle", {"new_item_code": row.item_code, "disabled": 0}, "name")
	if not bundle:
		return {}
	parts = defaultdict(float)
	for r in frappe.get_all("Product Bundle Item", filters={"parent": bundle}, fields=["item_code", "qty"]):
		parts[r.item_code] += flt(r.qty)
	return parts


def set_extra(doc, item_code, qty):
	"""The cashier's extra of one of the consumables that may be added (a second bag). 0 clears it."""
	qty = cint(qty)
	if qty < 0 or qty > MAX_EXTRA:
		frappe.throw(_("Extra packaging is 0 to {0}").format(MAX_EXTRA))
	if _order_rows_billed([d.sales_invoice for d in doc.invoices if not d.cancelled]):
		frappe.throw(_("The order's packaging is already billed"))
	if qty and item_code not in {r["item_code"] for r in addable(doc.order_type)}:
		frappe.throw(_("{0} cannot be added to this order in Resto Settings").format(frappe.bold(item_code)))
	data = extras(doc)
	if qty:
		data[item_code] = qty
	else:
		data.pop(item_code, None)
	doc.extra_packaging = json.dumps(data, sort_keys=True) if data else None


def drop_from_return(doc, method=None):
	"""Sales Invoice before validate: a return never takes packaging or consumables back into stock
	(they were used). A row is one when it is flagged, when it returns a flagged row of the original
	bill, or, when it names no original row, when its item is only packaging on the original bill."""
	if doc.doctype != "Sales Invoice" or not cint(doc.get("is_return")):
		return
	flagged_rows, only_packaging = set(), set()
	if doc.get("return_against"):
		rows = frappe.get_all(
			"Sales Invoice Item",
			filters={"parent": doc.return_against, "parenttype": "Sales Invoice"},
			fields=["name", "item_code", "resto_packaging"],
		)
		flagged_rows = {r.name for r in rows if r.resto_packaging}
		only_packaging = {r.item_code for r in rows if r.resto_packaging} - {r.item_code for r in rows if not r.resto_packaging}

	def used(d):
		if d.get("resto_packaging"):
			return True
		if d.get("sales_invoice_item"):
			return d.sales_invoice_item in flagged_rows
		return d.item_code in only_packaging

	keep = [d for d in doc.items if not used(d)]
	if len(keep) == len(doc.items):
		return
	if not keep:
		frappe.throw(_("Packaging and consumables used for an order are not returned to stock: return its dishes instead"))
	doc.set("items", keep)
	for i, d in enumerate(doc.items, 1):
		d.idx = i
