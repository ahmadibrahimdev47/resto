"""«طلبات الانقطاع» (D-362): what was made or printed while a device had no connection to the server,
followed from its paper to its bill.

One row per order (its temporary number, its order, its invoices) with a row under it per dish the
device printed for the kitchen: printed against billed. Its result says whether all of it was billed,
or what was printed and never billed, not on the order, voided after, or not saved at all.
"""

import json

import frappe
from frappe import _
from frappe.utils import flt

from resto.resto import pricing
from resto.resto.offline import PRINTED_LEFT
from resto.resto.report.resto_kitchen_vs_invoices import resto_kitchen_vs_invoices as kitchen
from resto.resto.report_utils import prepare_filters
from resto.resto.utils import get_settings

NOT_SAVED = "Not Saved on the Server"
NOT_ON_ORDER = "Printed, Not on the Order"
REVIEW = "Needs Review"
NOT_PRINTED = "Nothing Printed on the Device"
FIXED = "Fixed"
# Worst first: an order shows the worst of its dishes and of what its log says.
ORDER = (
	NOT_SAVED,
	NOT_ON_ORDER,
	kitchen.UNBILLED_CLOSED,
	kitchen.CANCELLED,
	kitchen.OVER,
	kitchen.VOIDED,
	REVIEW,
	kitchen.OPEN,
	FIXED,
	kitchen.STAFF_MEAL,
	kitchen.BILLED,
	NOT_PRINTED,
)
COLORS = {**kitchen.COLORS, NOT_SAVED: "red", NOT_ON_ORDER: "red", REVIEW: "orange", FIXED: "blue", NOT_PRINTED: "gray"}
FINE = (FIXED, kitchen.STAFF_MEAL, kitchen.BILLED, NOT_PRINTED)
# Cooked from the paper and paid for by nobody (an open order may still be billed; a cancelled one has
# its own figure, as somebody decided it).
LOST = (NOT_SAVED, NOT_ON_ORDER, kitchen.UNBILLED_CLOSED)


def execute(filters=None):
	filters = prepare_filters(filters)
	groups = _groups(filters, kitchen._period(filters))
	rows, parents, dishes = [], [], []
	for g in groups:
		parent, children = _order_rows(g)
		if filters.get("show") == "Exceptions" and parent.result in FINE:
			continue
		parents.append(parent)
		dishes += children
		rows += [parent, *children]
	return _columns(), rows, None, None, _summary(parents, dishes)


def _groups(filters, period):
	"""What the interruption left, in the order it was made: an order with its logs and the tickets
	its device printed, or a log with no order (never saved)."""
	logs = frappe.get_all(
		"Resto Offline Log",
		filters=[["made_at", ">=", period[0]], ["made_at", "<=", period[1]]],
		fields=["name", "status", "kind", "resto_order", "temp_no", "user", "device", "made_at", "synced_at", "message", "details", "fix_note"],
		order_by="made_at asc, creation asc",
	)
	printed = _tickets("t.sent_at between %(start)s and %(end)s", {"start": period[0], "end": period[1]})
	orders = _orders({l.resto_order for l in logs if l.resto_order} | {t.resto_order for t in printed})
	# A ticket of an order merged into another moved to it, and keeps the number on its paper.
	merged = _merged_by_number(printed, orders)
	names = list(dict.fromkeys([l.resto_order for l in logs if l.resto_order] + [_origin(t, orders, merged) for t in printed]))
	names = [n for n in names if n in orders]
	final = {n: _final(n, orders) for n in names}

	tickets = {}
	if names:
		rows = _tickets("t.resto_order in %(orders)s", {"orders": tuple(set(final.values()))})
		merged = _merged_by_number(rows, orders)
		for t in rows:
			tickets.setdefault(_origin(t, orders, merged), []).append(t)
	groups = [
		frappe._dict(
			order=orders[n],
			final=orders[final[n]],
			logs=[l for l in logs if l.resto_order == n],
			tickets=tickets.get(n, []),
		)
		for n in names
	]
	groups += [frappe._dict(order=None, final=None, logs=[l], tickets=[]) for l in logs if not l.resto_order or l.resto_order not in orders]

	out = []
	for g in groups:
		g.temp_no = (g.order and g.order.offline_no) or next((l.temp_no for l in g.logs if l.temp_no), None)
		# The order's own log says which device made it.
		own = next((l for l in g.logs if l.kind == "Order"), None) or (g.logs[0] if g.logs else None)
		g.device = own.device if own else None
		g.user = own.user if own else g.order.waiter
		g.made_at = own.made_at if own else min(t.sent_at for t in g.tickets)
		g.synced_at = own.synced_at if own else None
		if g.order and g.order.company != filters.company:
			continue
		if g.order and filters.get("pos_profile") and g.order.pos_profile != filters.pos_profile:
			continue
		if filters.get("device") and filters.device.strip().lower() != (g.device or "").lower():
			continue
		if filters.get("temp_no") and filters.temp_no.strip().lower() not in (g.temp_no or "").lower():
			continue
		out.append(g)
	out.sort(key=lambda g: g.made_at)

	finals = [g.final.name for g in out if g.final]
	lines = _lines([t.order_item for g in out for t in g.tickets if t.order_item])
	invoices = kitchen._invoices(finals)
	status = _invoice_status([i.sales_invoice for rows in invoices.values() for i in rows])
	for g in out:
		g.lines = lines
		g.invoices = invoices.get(g.final.name, []) if g.final else []
		g.status = status
	return out


def _tickets(where, args):
	"""The dishes of the kitchen tickets a device printed with no connection."""
	return frappe.db.sql(
		f"""select t.name as ticket, t.resto_order, t.offline_no, t.sent_at, ti.order_item, ti.item_code,
			ti.item_name, ti.qty
		from `tabResto Kitchen Ticket` t join `tabResto Kitchen Ticket Item` ti on ti.parent = t.name
		where t.printed_offline = 1 and t.ticket_type = 'Order' and {where}
		order by t.sent_at, t.name, ti.idx""",
		args,
		as_dict=True,
	)


def _orders(names):
	"""{name: order}, with every order they were merged into."""
	out, names = {}, {n for n in names if n}
	while names:
		found = frappe.get_all(
			"Resto Order",
			filters={"name": ("in", list(names))},
			fields=[
				"name", "company", "pos_profile", "status", "order_type", "resto_table", "order_no", "offline_no",
				"waiter", "merged_into", "cancel_reason", "staff_meal", "price_list",
			],
		)
		out.update({o.name: o for o in found})
		names = {o.merged_into for o in found if o.merged_into} - set(out)
	return out


def _merged_by_number(tickets, orders):
	"""{temporary number: [orders made with it, merged since]} of the tickets; orders takes them in."""
	numbers = {t.offline_no for t in tickets if t.offline_no}
	if not numbers:
		return {}
	rows = frappe.get_all(
		"Resto Order",
		filters={"offline_no": ("in", list(numbers)), "status": "Merged"},
		fields=["name", "offline_no"],
		order_by="creation asc",
	)
	orders.update(_orders({r.name for r in rows} - set(orders)))
	out = {}
	for r in rows:
		out.setdefault(r.offline_no, []).append(r.name)
	return out


def _origin(ticket, orders, merged):
	"""The order the paper was printed for: the ticket's, or the one with its number merged into it."""
	holder = orders.get(ticket.resto_order)
	if not ticket.offline_no or (holder and holder.offline_no == ticket.offline_no):
		return ticket.resto_order
	for source in merged.get(ticket.offline_no, []):
		if _final(source, orders) == ticket.resto_order:
			return source
	return ticket.resto_order


def _final(name, orders):
	seen = set()
	while name not in seen and orders[name].merged_into in orders:
		seen.add(name)
		name = orders[name].merged_into
	return name


def _lines(names):
	if not names:
		return {}
	rows = frappe.get_all(
		"Resto Order Item",
		filters={"name": ("in", list(set(names))), "parenttype": "Resto Order"},
		fields=["name", "qty", "amount", "billed_qty", "kitchen_status", "void_reason", "voided_by"],
	)
	return {r.name: r for r in rows}


def _invoice_status(names):
	if not names:
		return {}
	return {
		r.name: r
		for r in frappe.get_all(
			"Sales Invoice", filters={"name": ("in", list(set(names)))}, fields=["name", "status", "grand_total"]
		)
	}


def _order_rows(g):
	"""(the order's row, its dishes' rows)."""
	children = [_dish(g, t) for t in g.tickets]
	for l in g.logs:
		children += _log_dishes(g, l)

	results = [d.result for d in children]
	saved = bool(g.order)
	if not saved:
		results.append(FIXED if g.logs[0].status == "Fixed" else NOT_SAVED)
	results += [REVIEW if l.status in ("Needs Review", "Failed") else FIXED for l in g.logs if l.status != "Synced"]
	result = min(results or [NOT_PRINTED], key=ORDER.index)
	notes = [l.message for l in g.logs if l.message] + [l.fix_note for l in g.logs if l.fix_note]
	if saved and g.final.name != g.order.name:
		notes.insert(0, _("Merged into {0}").format(g.final.name))
	invoices = [g.status[i.sales_invoice] for i in g.invoices if i.sales_invoice in g.status]
	parent = frappe._dict(
		indent=0,
		paper=g.temp_no or (f"#{g.order.order_no}" if g.order and g.order.order_no else (g.order.name if g.order else "-")),
		result=result,
		temp_no=g.temp_no,
		resto_order=g.order.name if saved else None,
		order_no=g.order.order_no if saved else None,
		place=_place(g.order) if saved else None,
		user_name=frappe.utils.get_fullname(g.user) if g.user else "",
		device=g.device,
		made_at=g.made_at,
		synced_at=g.synced_at,
		printed_qty=sum(flt(d.printed_qty) for d in children),
		billed_qty=sum(flt(d.billed_qty) for d in children),
		printed_amount=sum(flt(d.printed_amount) for d in children),
		billed_amount=sum(flt(d.billed_amount) for d in children),
		ticket=", ".join(dict.fromkeys(t.ticket for t in g.tickets)),
		sales_invoice=", ".join(i.name for i in invoices),
		invoice_total=sum(flt(i.grand_total) for i in invoices),
		invoice_status=", ".join(dict.fromkeys(_(i.status) for i in invoices)),
		note=" · ".join(n.replace("\n", " · ") for n in notes),
	)
	for d in (parent, *children):
		d.difference = flt(d.printed_qty) - flt(d.billed_qty)
		d.result_label = _(d.result)
		d.result_color = COLORS[d.result]
	return parent, children


def _place(order):
	if order.order_type == "Dine In" and order.resto_table:
		return _("Table {0}", context="Resto").format(order.resto_table)
	return _(order.order_type, context="Resto")


def _dish(g, t):
	"""A dish on a paper the device printed, against what was billed of its line."""
	line = g.lines.get(t.order_item)
	if not line:
		return _unbilled(g, t.item_code, t.item_name, t.qty, NOT_ON_ORDER, ticket=t.ticket, made_at=t.sent_at)
	billed = flt(line.billed_qty)
	each = flt(line.amount) / flt(line.qty) if flt(line.qty) else 0
	result = kitchen._result(
		frappe._dict(
			ticket=t.ticket,
			order_status=g.final.status,
			kitchen_status=line.kitchen_status,
			void_reason=line.void_reason,
			cancel_reason=g.final.cancel_reason,
			staff_meal=g.final.staff_meal,
			billed_qty=billed,
			qty=t.qty,
		)
	)
	note = ""
	if line.kitchen_status == "Void":
		note = " · ".join(x for x in (line.void_reason, frappe.utils.get_fullname(line.voided_by) if line.voided_by else "") if x)
	return frappe._dict(
		indent=1,
		paper=t.item_name,
		result=result,
		made_at=t.sent_at,
		ticket=t.ticket,
		printed_qty=flt(t.qty),
		billed_qty=billed,
		printed_amount=each * flt(t.qty),
		billed_amount=each * billed,
		sales_invoice=", ".join(i.sales_invoice for i in g.invoices if t.order_item in i.lines),
		note=note,
	)


def _log_dishes(g, log):
	"""Dishes only the log knows of: printed and not on the order, or of an order never saved."""
	try:
		details = json.loads(log.details or "{}") or {}
	except ValueError:
		return []
	left = details.get("method") == PRINTED_LEFT
	if not left and g.order:
		return []
	items = (details.get("args") or {}).get("items")
	result = NOT_ON_ORDER if left else NOT_SAVED
	if log.status == "Fixed":
		result = FIXED
	return [
		_unbilled(g, d.get("item_code"), d.get("item_name"), d.get("qty"), result, made_at=log.made_at)
		for d in (items if isinstance(items, list) else [])
		# Of an order never saved: what its device had sent to the kitchen on paper.
		if isinstance(d, dict) and (left or d.get("kitchen_status") not in (None, "Not Sent", "Void"))
	]


def _unbilled(g, item_code, item_name, qty, result, ticket=None, made_at=None):
	base = get_settings().selling_price_list
	price_list = (g.final and g.final.price_list) or base
	price = pricing.order_rate(item_code, price_list, base, throw=False) if item_code and price_list else 0
	return frappe._dict(
		indent=1,
		paper=item_name or (frappe.db.get_value("Item", item_code, "item_name") if item_code else None) or item_code or "-",
		result=result,
		made_at=made_at,
		ticket=ticket,
		printed_qty=flt(qty),
		billed_qty=0,
		printed_amount=flt(price) * flt(qty),
		billed_amount=0,
	)


def _columns():
	def col(fieldname, label, fieldtype="Data", width=110, options=None):
		c = {"fieldname": fieldname, "label": label, "fieldtype": fieldtype, "width": width}
		if options:
			c["options"] = options
		return c

	return [
		col("paper", _("Temporary No. / Dish"), width=210),
		col("result_label", _("Result"), width=200),
		col("resto_order", _("Order"), "Link", 130, "Resto Order"),
		col("order_no", _("Order No."), "Int", 80),
		col("place", _("Table or Type"), width=110),
		col("printed_qty", _("Printed Qty"), "Float", 90),
		col("billed_qty", _("Billed Qty"), "Float", 90),
		col("difference", _("Difference"), "Float", 80),
		col("printed_amount", _("Printed Amount"), "Currency", 110),
		col("billed_amount", _("Billed Amount"), "Currency", 110),
		col("sales_invoice", _("Sales Invoice"), width=170),
		col("invoice_total", _("Invoice Total"), "Currency", 110),
		col("invoice_status", _("Invoice Status"), width=110),
		col("ticket", _("Ticket"), width=150),
		col("user_name", _("Made By"), width=130),
		col("device", _("Device"), width=80),
		col("made_at", _("Made At"), "Datetime", 150),
		col("synced_at", _("Saved At"), "Datetime", 150),
		col("note", _("What Needs a Look"), width=320),
	]


def _summary(orders, dishes):
	def money(*results):
		return sum(flt(d.printed_amount) - flt(d.billed_amount) for d in dishes if d.result in results)

	return [
		{"label": _("Orders", context="Resto Daily Reports"), "value": len(orders), "datatype": "Int"},
		{"label": _("To Look At"), "value": sum(1 for o in orders if o.result not in FINE), "datatype": "Int", "indicator": "Orange"},
		{"label": _("Printed Amount"), "value": sum(flt(d.printed_amount) for d in dishes), "datatype": "Currency"},
		{"label": _("Billed Amount"), "value": sum(flt(d.billed_amount) for d in dishes), "datatype": "Currency", "indicator": "Green"},
		{"label": _("Not Billed: Order Open"), "value": money(kitchen.OPEN), "datatype": "Currency", "indicator": "Orange"},
		{"label": _("Voided After Sending"), "value": money(kitchen.VOIDED), "datatype": "Currency", "indicator": "Orange"},
		{"label": _("Sent, Order Cancelled"), "value": money(kitchen.CANCELLED), "datatype": "Currency", "indicator": "Red"},
		{"label": _("Printed, Never Billed"), "value": money(*LOST), "datatype": "Currency", "indicator": "Red"},
	]
