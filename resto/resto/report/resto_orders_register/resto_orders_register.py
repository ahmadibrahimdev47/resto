"""Orders register (D-303): one row per restaurant order, or one per bill.

Everything comes from the submitted Sales Invoices (the bills; returns at minus), never from ERPNext
Sales Orders.

- Orders: every Resto Order with a bill dated in the period, as one row however many bills paid it,
  with the sums of those bills, their numbers and how they were paid; every bill with no order behind
  it (a counter sale) as an order of its own; and every order opened in the period that never had a
  submitted bill (open, cancelled, a staff meal), at nothing. Status: paid, returned (a return was made
  against one of its bills), or the order's own.
- Invoices: every bill of the period, with its order.

The amounts are the bills' own, as the daily sales report adds them up (D-301): either view adds up to
its collected total for the same days.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt

from resto.resto.report.resto_daily_sales.resto_daily_sales import ITEM_DISCOUNT, paid_by_mode, total_row
from resto.resto.report_utils import NOT_PACKAGING, invoice_condition, prepare_filters, service_account, shift_labels

# The order of a bill, a return's through the bill it returns.
ORDER_OF = """coalesce(nullif(si.resto_order, ''),
	(select nullif(o.resto_order, '') from `tabSales Invoice` o where o.name = si.return_against))"""

AMOUNTS = ("items", "items_total", "discount", "service", "taxes", "grand_total")


def execute(filters=None):
	filters = prepare_filters(filters)
	filters.service_account = service_account()
	invoices = bills(filters)
	if (filters.get("view") or "Orders") == "Invoices":
		return by_invoice(filters, invoices)
	return by_order(filters, invoices)


def bills(filters):
	"""The submitted Sales Invoices of the period with their amounts, items and payments."""
	cond = ""
	if filters.get("cashier"):
		cond += " and si.owner = %(cashier)s"
	if filters.get("shift"):
		cond += " and si.resto_shift = %(shift)s"
	if filters.get("mode_of_payment"):
		cond += """ and exists (select 1 from `tabSales Invoice Payment` p where p.parent = si.name
			and p.mode_of_payment = %(mode_of_payment)s and p.base_amount != 0)"""
	rows = frappe.db.sql(
		f"""
		select si.name, si.posting_date, si.posting_time, si.is_return, si.owner, si.resto_waiter, si.resto_shift,
			si.resto_order_type, si.resto_table, si.resto_guests, {ORDER_OF} as resto_order,
			si.base_total, si.base_discount_amount, {ITEM_DISCOUNT} as item_discount,
			ifnull((select sum(t.base_tax_amount_after_discount_amount) from `tabSales Taxes and Charges` t
				where t.parent = si.name and t.parenttype = 'Sales Invoice' and t.account_head = %(service_account)s), 0) as service,
			si.base_total_taxes_and_charges as all_taxes,
			if(si.base_rounded_total != 0, si.base_rounded_total, si.base_grand_total) as grand_total,
			si.base_change_amount as change_amount,
			ifnull((select sum(sii.stock_qty) from `tabSales Invoice Item` sii
				where sii.parent = si.name and {NOT_PACKAGING}), 0) as items
		from `tabSales Invoice` si
		where {invoice_condition()} {cond}
		order by si.posting_date, si.posting_time, si.name
		""",
		filters,
		as_dict=True,
	)
	paid = paid_by_mode(rows)
	for r in rows:
		# The items at their prices before any discount; the discount on the bill and on its lines.
		r.items_total = flt(r.base_total) + flt(r.item_discount)
		r.discount = flt(r.base_discount_amount) + flt(r.item_discount)
		r.taxes = flt(r.all_taxes) - flt(r.service)
		r.paid = paid[r.name]
	return rows


def payments_text(paid):
	return "، ".join(f"{_(mode)} {frappe.format(amount, 'Currency')}" for mode, amount in paid.items() if flt(amount))


def counter_sale():
	return _("Counter Sale", context="Resto Orders Register")


def by_invoice(filters, invoices):
	orders = order_info({r.resto_order for r in invoices if r.resto_order})
	labels = shift_labels([r.resto_shift for r in invoices])
	data = []
	for r in invoices:
		o = orders.get(r.resto_order) or frappe._dict()
		order_type = r.resto_order_type or o.order_type or ""
		waiter = r.resto_waiter or o.waiter
		status = "Return" if cint(r.is_return) else "Paid"
		if not keep(filters, order_type, waiter, status):
			continue
		data.append(
			{
				"ref": order_ref(o.order_no) if r.resto_order else counter_sale(),
				"posted": f"{r.posting_date} {r.posting_time}",
				"shift_label": labels.get(r.resto_shift, ""),
				"invoice": r.name,
				"order": r.resto_order,
				"order_type": _(order_type, context="Resto") if order_type else counter_sale(),
				"table": r.resto_table or o.resto_table,
				"waiter": frappe.utils.get_fullname(waiter) if waiter else "",
				"cashier": frappe.utils.get_fullname(r.owner),
				"guests": cint(r.resto_guests),
				**{f: flt(r.get(f)) for f in AMOUNTS},
				"payments": payments_text(r.paid),
				"status": _(status, context="Resto Orders Register"),
			}
		)
	columns = [
		ref_column(),
		{"fieldname": "posted", "label": _("Date and Time"), "fieldtype": "Datetime", "width": 150},
		*common_columns(),
		shift_column(),
		# The system codes last: people read the order number and the time.
		{"fieldname": "invoice", "label": _("Sales Invoice"), "fieldtype": "Link", "options": "Sales Invoice", "width": 150},
		order_column(),
	]
	if data:
		data.append(total_row(data, "ref", ("guests", *AMOUNTS)))
	return columns, data, None, None, summary(data)


def by_order(filters, invoices):
	grouped = {}
	for r in invoices:
		# A bill with no order behind it is an order of its own.
		grouped.setdefault(r.resto_order or ("", r.name), []).append(r)
	if not (filters.get("cashier") or filters.get("mode_of_payment") or filters.get("shift")):
		# Orders of the period that never had a submitted bill: open, cancelled, staff meals.
		for name in frappe.db.sql_list(
			"""select o.name from `tabResto Order` o
			where o.company = %(company)s and date(o.opened_at) between %(from_date)s and %(to_date)s
				and not exists (select 1 from `tabSales Invoice` si where si.docstatus = 1 and si.resto_order = o.name)""",
			filters,
		):
			grouped.setdefault(name, [])
	orders = order_info({k for k in grouped if isinstance(k, str)})
	labels = shift_labels([r.resto_shift for r in invoices] + [o.resto_shift for o in orders.values()])
	data = []
	for k, rows in grouped.items():
		if isinstance(k, str):
			o = orders.get(k)
			if not o:
				continue
			returned = any(cint(r.is_return) for r in rows) or has_return(k)
			status = "Returned" if returned else o.status
			order_type, waiter = o.order_type, o.waiter
			row = {
				"ref": order_ref(o.order_no),
				"order": k,
				"opened": o.opened_at,
				"shift_label": labels.get(next((r.resto_shift for r in rows if r.resto_shift), o.resto_shift), ""),
				"order_type": _(o.order_type, context="Resto"),
				"table": o.resto_table,
				"hall": o.hall,
				"guests": cint(o.guests),
			}
		else:
			r = rows[0]
			status = "Returned" if cint(r.is_return) or has_return(None, r.name) else "Paid"
			order_type, waiter = r.resto_order_type or "", r.resto_waiter
			row = {
				"ref": counter_sale(),
				"order": "",
				"opened": f"{r.posting_date} {r.posting_time}",
				"shift_label": labels.get(r.resto_shift, ""),
				"order_type": _(order_type, context="Resto") if order_type else counter_sale(),
				"table": r.resto_table,
				"hall": "",
				"guests": cint(r.resto_guests),
			}
		if not keep(filters, order_type, waiter, status):
			continue
		paid = {}
		for r in rows:
			for mode, amount in r.paid.items():
				paid[mode] = flt(paid.get(mode)) + amount
		row.update(
			{
				"waiter": frappe.utils.get_fullname(waiter) if waiter else "",
				"cashier": "، ".join(sorted({frappe.utils.get_fullname(r.owner) for r in rows})),
				**{f: sum(flt(r.get(f)) for r in rows) for f in AMOUNTS},
				"payments": payments_text(paid),
				"invoices": ", ".join(r.name for r in rows),
				"status": _(status, context="Resto Orders Register"),
			}
		)
		data.append(row)
	data.sort(key=lambda d: (str(d["opened"] or ""), d["order"] or d["invoices"]))
	columns = [
		ref_column(),
		{"fieldname": "opened", "label": _("Opened At"), "fieldtype": "Datetime", "width": 150},
		*common_columns(hall=True),
		shift_column(),
		# The system codes last: people read the order number and the time.
		order_column(),
		{"fieldname": "invoices", "label": _("Sales Invoices", context="Resto Orders Register"), "fieldtype": "Data", "width": 220},
	]
	if data:
		data.append(total_row(data, "ref", ("guests", *AMOUNTS)))
	return columns, data, None, None, summary(data)


def order_ref(order_no):
	"""An order as the floor calls it: its number of the day («طلب 12»)."""
	return _("Order {0}", context="Resto Orders Register").format(order_no) if order_no else ""


def ref_column():
	return {"fieldname": "ref", "label": _("Order No.", context="Resto Orders Register"), "fieldtype": "Data", "width": 100}


def shift_column():
	return {"fieldname": "shift_label", "label": _("Shift"), "fieldtype": "Data", "width": 160}


def order_column():
	"""A Resto Order, not an ERPNext Sales Order: the label says so."""
	return {
		"fieldname": "order",
		"label": _("Order", context="Resto Daily Reports"),
		"fieldtype": "Link",
		"options": "Resto Order",
		"width": 140,
	}


def common_columns(hall=False):
	cur = lambda f, label, w=110: {"fieldname": f, "label": label, "fieldtype": "Currency", "width": w}  # noqa: E731
	columns = [
		{"fieldname": "order_type", "label": _("Order Type"), "fieldtype": "Data", "width": 100},
		{"fieldname": "table", "label": _("Table", context="Resto"), "fieldtype": "Data", "width": 70},
	]
	if hall:
		columns.append({"fieldname": "hall", "label": _("Hall"), "fieldtype": "Data", "width": 100})
	columns += [
		{"fieldname": "waiter", "label": _("Waiter"), "fieldtype": "Data", "width": 120},
		{"fieldname": "cashier", "label": _("Cashier"), "fieldtype": "Data", "width": 120},
		{"fieldname": "guests", "label": _("Guests"), "fieldtype": "Int", "width": 70},
		{"fieldname": "items", "label": _("Items Count", context="Resto Orders Register"), "fieldtype": "Float", "precision": 2, "width": 80},
		cur("items_total", _("Items Total")),
		cur("discount", _("Discounts")),
		cur("service", _("Service Charge")),
		cur("taxes", _("Taxes")),
		cur("grand_total", _("Grand Total"), 120),
		{"fieldname": "payments", "label": _("Payments", context="Resto Orders Register"), "fieldtype": "Data", "width": 200},
		{"fieldname": "status", "label": _("Status"), "fieldtype": "Data", "width": 100},
	]
	return columns


def order_info(names):
	if not names:
		return {}
	return {
		o.name: o
		for o in frappe.get_all(
			"Resto Order",
			filters={"name": ("in", list(names))},
			fields=["name", "order_no", "opened_at", "order_type", "resto_table", "hall", "waiter", "guests", "status", "resto_shift"],
		)
	}


def has_return(order, invoice=None):
	"""A submitted return against a bill of the order (or against the bill itself)."""
	cond = "si.name = %(invoice)s" if invoice else "si.resto_order = %(order)s"
	return bool(
		frappe.db.sql(
			f"""select 1 from `tabSales Invoice` r join `tabSales Invoice` si on si.name = r.return_against
			where r.docstatus = 1 and r.is_return = 1 and {cond} limit 1""",
			{"order": order, "invoice": invoice},
		)
	)


def keep(filters, order_type, waiter, status):
	if filters.get("order_type") and order_type != filters.order_type:
		return False
	if filters.get("waiter") and waiter != filters.waiter:
		return False
	return not (filters.get("status") and status != filters.status)


def summary(data):
	rows = [d for d in data if not d.get("is_total")]
	return [
		{"label": _("Grand Total"), "value": sum(flt(d.get("grand_total")) for d in rows), "datatype": "Currency", "indicator": "Blue"},
		{"label": _("Rows", context="Resto Orders Register"), "value": len(rows), "datatype": "Int"},
	]
