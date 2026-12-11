"""Daily sales (D-301). Two views of the submitted Sales Invoices of a period:

- Days: one row per day of the period (days with no sale too): the orders served that day, the bills
  they were paid with, returns, guests, discounts (on the bill and on lines), net sales, what was
  collected and, unless turned off, how it was paid, a column per mode of payment, the change given
  back taken off the cash: what the drawer is checked against. An order is a Resto Order, counted once
  however many bills paid it; a bill with no order behind it is an order of its own.
- Items by Day: a row per item sold, a column per day and a total, in quantity (stock unit) or net
  sales. Returns are taken off on the day of the return; packaging is left out (D-217).
"""

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, formatdate, getdate

from resto.resto.loyalty import LABEL
from resto.resto.report_utils import NOT_PACKAGING, invoice_condition, prepare_filters

MAX_DAYS = 62


def execute(filters=None):
	filters = prepare_filters(filters)
	view = filters.get("view") or "Days"
	if view == "Items by Day":
		return items_by_day(filters)
	return by_day(filters)


def period_days(filters):
	"""Every day of the period, for a column or a row each."""
	days = (getdate(filters.to_date) - getdate(filters.from_date)).days + 1
	return [add_days(filters.from_date, i) for i in range(days)]


def day_columns(filters, fieldtype, precision=None):
	"""A column per day (d_YYYYMMDD), at most MAX_DAYS of them, and the total."""
	days = period_days(filters)
	if len(days) > MAX_DAYS:
		frappe.throw(_("Choose at most {0} days for a view by day").format(MAX_DAYS))
	columns = []
	for day in days:
		col = {"fieldname": key(day), "label": formatdate(day, "dd-MM"), "fieldtype": fieldtype, "width": 90}
		if precision is not None:
			col["precision"] = precision
		columns.append(col)
	total = {"fieldname": "total", "label": _("Total"), "fieldtype": fieldtype, "width": 110}
	if precision is not None:
		total["precision"] = precision
	return days, columns + [total]


def key(day):
	return "d_" + getdate(day).strftime("%Y%m%d")


def item_condition(filters, alias="sii"):
	"""Item group (with its subgroups) and item filters on an invoice line."""
	cond = ""
	if filters.get("item_group"):
		lft, rgt = frappe.db.get_value("Item Group", filters.item_group, ["lft", "rgt"])
		filters.ig_lft, filters.ig_rgt = lft, rgt
		cond += f""" and {alias}.item_group in (select name from `tabItem Group`
			where lft >= %(ig_lft)s and rgt <= %(ig_rgt)s)"""
	if filters.get("item_code"):
		cond += f" and {alias}.item_code = %(item_code)s"
	return cond


# An order is a Resto Order however many bills paid it; a bill with no order behind it (a counter
# sale) is an order of its own. A return is not an order.
ORDER_KEY = "coalesce(nullif(si.resto_order, ''), si.name)"
ORDERS = f"count(distinct case when si.is_return = 0 then {ORDER_KEY} end)"

# Discounts on lines (a dish at a lower price, with a reason and who allowed it), in company currency.
ITEM_DISCOUNT = """ifnull((select sum(d.qty * d.price_list_rate - d.amount) from `tabSales Invoice Item` d
	where d.parent = si.name and d.discount_percentage > 0), 0) * si.conversion_rate"""


def orders_column(width=90):
	"""Restaurant orders, not ERPNext Sales Orders: the label says so."""
	return {"fieldname": "orders", "label": _("Orders", context="Resto Daily Reports"), "fieldtype": "Int", "width": width}


def paid_by_mode(invoices):
	"""What each bill was paid with, by mode of payment, the change given back taken off its cash, and
	the loyalty points used on it (D-371) as a mode of their own.
	invoices: rows with name and change_amount. Returns {invoice: {mode: amount}}."""
	payments, points = {}, {}
	if invoices:
		points = dict(
			frappe.db.sql(
				"""select name, loyalty_amount from `tabSales Invoice`
				where name in %s and redeem_loyalty_points = 1 and loyalty_amount != 0""",
				[tuple(r.name for r in invoices)],
			)
		)
		for p in frappe.db.sql(
			"""select parent, mode_of_payment, type, base_amount from `tabSales Invoice Payment`
			where parent in %s and base_amount != 0 order by parent, idx""",
			[tuple(r.name for r in invoices)],
			as_dict=True,
		):
			payments.setdefault(p.parent, []).append(p)
	out = {}
	for r in invoices:
		paid, change = {}, flt(r.change_amount)
		for p in payments.get(r.name, []):
			amount = flt(p.base_amount)
			if p.type == "Cash" and change:
				amount -= change
				change = 0
			paid[p.mode_of_payment] = flt(paid.get(p.mode_of_payment)) + amount
		if r.name in points:
			paid[LABEL] = flt(points[r.name])
		out[r.name] = paid
	return out


def payments_by_day(filters):
	"""{day: {mode: amount}} and the modes in the order of their totals, the largest first."""
	invoices = frappe.db.sql(
		f"""select si.name, si.posting_date as day, si.base_change_amount as change_amount
		from `tabSales Invoice` si where {invoice_condition()}""",
		filters,
		as_dict=True,
	)
	paid = paid_by_mode(invoices)
	days, totals = {}, {}
	for r in invoices:
		d = days.setdefault(getdate(r.day), {})
		for mode, amount in paid[r.name].items():
			d[mode] = flt(d.get(mode)) + amount
			totals[mode] = flt(totals.get(mode)) + amount
	return days, sorted(totals, key=lambda m: -abs(totals[m]))


def mode_field(mode):
	return "p_" + frappe.scrub(mode)


def by_day(filters):
	rows = {
		getdate(r.day): r
		for r in frappe.db.sql(
			f"""
			select si.posting_date as day, {ORDERS} as orders,
				sum(case when si.is_return = 0 then 1 else 0 end) as bills,
				sum(case when si.is_return = 1 then 1 else 0 end) as returns,
				sum(ifnull(si.resto_guests, 0)) as guests,
				sum(si.base_discount_amount + {ITEM_DISCOUNT}) as discount,
				sum(si.base_net_total) as net_sales,
				sum(if(si.base_rounded_total != 0, si.base_rounded_total, si.base_grand_total)) as collected
			from `tabSales Invoice` si
			where {invoice_condition()}
			group by si.posting_date
			""",
			filters,
			as_dict=True,
		)
	}
	# The page sends the check only when it is on: a Check at 0 is left out of the filters.
	show_payments = cint(filters.get("payments"))
	paid, modes = payments_by_day(filters) if show_payments else ({}, [])
	data = []
	for day in period_days(filters):
		r = rows.get(getdate(day)) or frappe._dict()
		row = {
			"day": day,
			"orders": cint(r.orders),
			"bills": cint(r.bills),
			"returns": cint(r.returns),
			"guests": cint(r.guests),
			"discount": flt(r.discount),
			"net_sales": flt(r.net_sales),
			"collected": flt(r.collected),
		}
		for mode in modes:
			row[mode_field(mode)] = flt(paid.get(getdate(day), {}).get(mode))
		data.append(row)
	columns = [
		{"fieldname": "day", "label": _("Date"), "fieldtype": "Date", "width": 110},
		orders_column(),
		{"fieldname": "bills", "label": _("Bills"), "fieldtype": "Int", "width": 80},
		{"fieldname": "returns", "label": _("Returns"), "fieldtype": "Int", "width": 80},
		{"fieldname": "guests", "label": _("Guests"), "fieldtype": "Int", "width": 80},
		{"fieldname": "discount", "label": _("Discounts"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "net_sales", "label": _("Net Sales"), "fieldtype": "Currency", "width": 130},
		{"fieldname": "collected", "label": _("Total Collected"), "fieldtype": "Currency", "width": 130},
		*({"fieldname": mode_field(m), "label": _(m), "fieldtype": "Currency", "width": 110} for m in modes),
	]
	orders = sum(d["orders"] for d in data)
	bills = sum(d["bills"] for d in data)
	collected = sum(d["collected"] for d in data)
	net = sum(d["net_sales"] for d in data)
	summary = [
		{"label": _("Net Sales"), "value": net, "datatype": "Currency", "indicator": "Blue"},
		{"label": _("Orders", context="Resto Daily Reports"), "value": orders, "datatype": "Int"},
		{"label": _("Bills"), "value": bills, "datatype": "Int"},
		{"label": _("Average Order"), "value": collected / orders if orders else 0, "datatype": "Currency"},
		{"label": _("Average Bill"), "value": collected / bills if bills else 0, "datatype": "Currency"},
	]
	chart = {
		"data": {
			"labels": [formatdate(d["day"], "dd-MM") for d in data],
			"datasets": [{"name": _("Net Sales"), "values": [d["net_sales"] for d in data]}],
		},
		"type": "bar",
	}
	data.append(total_row(data, "day"))
	return columns, data, None, chart, summary


def total_row(data, label_field, fields=None):
	"""The sums of the rows' numbers, in a row of its own marked is_total (the report shows it bold).
	The report's own total row would also add up averages and dates."""
	row = {label_field: _("Total"), "is_total": 1}
	for d in data:
		for f, v in d.items():
			if (fields is None or f in fields) and isinstance(v, (int, float)) and not isinstance(v, bool) and f != "is_total":
				row[f] = flt(row.get(f)) + flt(v)
	return row


def items_by_day(filters):
	amount = (filters.get("show") or "Qty") == "Net Sales"
	days, day_cols = day_columns(filters, "Currency" if amount else "Float")
	value = "sii.base_net_amount" if amount else "sii.stock_qty"
	rows = frappe.db.sql(
		f"""
		select sii.item_code, max(sii.item_name) as item_name, max(sii.item_group) as item_group,
			max(sii.stock_uom) as uom, si.posting_date as day, sum({value}) as value
		from `tabSales Invoice Item` sii join `tabSales Invoice` si on si.name = sii.parent
		where {invoice_condition()} and {NOT_PACKAGING} {item_condition(filters)}
		group by sii.item_code, si.posting_date
		""",
		filters,
		as_dict=True,
	)
	data = matrix(rows, ("item_code", "item_name", "item_group", "uom"))
	if data:
		data.append(total_row(data, "item_name", [c["fieldname"] for c in day_cols]))
	columns = [
		{"fieldname": "item_code", "label": _("Item"), "fieldtype": "Link", "options": "Item", "width": 130},
		{"fieldname": "item_name", "label": _("Item Name"), "fieldtype": "Data", "width": 170},
		{"fieldname": "item_group", "label": _("Item Group"), "fieldtype": "Data", "width": 120, "hidden": 1},
		{"fieldname": "uom", "label": _("UOM"), "fieldtype": "Data", "width": 70},
		*day_cols,
	]
	return columns, data, None, None, None


def matrix(rows, keys, value="value"):
	"""Rows of (keys…, day, value) as one row per key with a column per day and the total, the
	largest total first."""
	out = {}
	for r in rows:
		k = tuple(r.get(f) for f in keys)
		row = out.setdefault(k, {**{f: r.get(f) for f in keys}, "total": 0})
		row[key(r.day)] = flt(row.get(key(r.day))) + flt(r.get(value))
		row["total"] += flt(r.get(value))
	return sorted(out.values(), key=lambda d: -abs(d["total"]))
