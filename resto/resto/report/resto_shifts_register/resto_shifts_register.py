"""Shifts register (D-308): the cashier shifts of a period, and how each cashier did.

- Shifts: one row per shift opened in the period, named as people say it («وردية 2 – الأحد 07-12»):
  its cashier, when it opened and closed, its bills and orders, net sales, discounts, what was
  collected by each mode of payment (as the daily sales report counts it, D-301), and the drawer's
  cash: expected, counted at the close and the difference. An open shift shows its expected cash
  now. Its bills open the orders register filtered to the shift.
- Cashiers: one row per cashier for the period: shifts, bills, orders, net sales, discounts, the
  lines they voided, the orders and bills they cancelled, and the cash over or short of their shifts.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate

from resto.resto.report.resto_daily_sales.resto_daily_sales import ITEM_DISCOUNT, ORDER_KEY, mode_field, paid_by_mode, total_row
from resto.resto.report_utils import prepare_filters, shift_labels


def execute(filters=None):
	filters = prepare_filters(filters)
	if (filters.get("view") or "Shifts") == "Cashiers":
		return by_cashier(filters)
	return by_shift(filters)


def shifts(filters):
	cond = " and s.user = %(cashier)s" if filters.get("cashier") else ""
	if filters.get("status"):
		cond += " and s.status = %(status)s"
	if filters.get("shift"):
		cond += " and s.name = %(shift)s"
		date_cond = ""
	else:
		date_cond = " and date(s.opening_time) between %(from_date)s and %(to_date)s"
	return frappe.db.sql(
		f"""select s.name, s.user, s.status, s.opening_time, s.closing_time, s.total_difference
		from `tabResto Shift` s
		where s.docstatus < 2 and s.company = %(company)s {date_cond} {cond}
		order by s.opening_time, s.name""",
		filters,
		as_dict=True,
	)


def shift_bills(names):
	"""The submitted bills of the shifts (returns at minus), each with its order key and discount."""
	if not names:
		return []
	return frappe.db.sql(
		f"""select si.name, si.resto_shift, si.owner, si.is_return, {ORDER_KEY} as order_key,
			si.base_net_total as net_sales, si.base_discount_amount + {ITEM_DISCOUNT} as discount,
			if(si.base_rounded_total != 0, si.base_rounded_total, si.base_grand_total) as collected,
			si.base_change_amount as change_amount
		from `tabSales Invoice` si
		where si.docstatus = 1 and si.resto_shift in %(names)s""",
		{"names": tuple(names)},
		as_dict=True,
	)


def shift_voids(names):
	"""{shift: {voided, cancelled}}: the lines voided on the shift's orders (a cancelled order's too, as
	the voids and discounts report lists them) and its orders cancelled (D-312)."""
	if not names:
		return {}
	out = {}
	for r in frappe.db.sql(
		"""select o.resto_shift as shift,
			sum(ifnull((select sum(oi.amount) from `tabResto Order Item` oi
				where oi.parent = o.name and oi.kitchen_status = 'Void'), 0)) as voided,
			sum(case when o.status = 'Cancelled' then 1 else 0 end) as cancelled
		from `tabResto Order` o
		where o.resto_shift in %(names)s
		group by o.resto_shift""",
		{"names": tuple(names)},
		as_dict=True,
	):
		out[r.shift] = {"voided": flt(r.voided), "cancelled": cint(r.cancelled)}
	return out


def cash_figures(shift_rows):
	"""{shift: (expected, counted, difference)} of the cash modes: an open shift's expected cash
	now, a closed one's as counted at the close."""
	from resto.resto import shift as shifts_api

	out = {}
	for s in shift_rows:
		is_cash = lambda m: frappe.get_cached_value("Mode of Payment", m, "type") == "Cash"  # noqa: E731
		if s.status == "Open":
			rows = shifts_api.compute(frappe.get_doc("Resto Shift", s.name))["rows"]
			expected = sum(flt(r["expected_amount"]) for r in rows if is_cash(r["mode_of_payment"]))
			out[s.name] = (expected, None, None)
		else:
			rows = frappe.get_all(
				"Resto Shift Payment",
				filters={"parent": s.name, "parenttype": "Resto Shift"},
				fields=["mode_of_payment", "expected_amount", "closing_amount", "difference"],
			)
			cash = [r for r in rows if is_cash(r.mode_of_payment)]
			out[s.name] = (
				sum(flt(r.expected_amount) for r in cash),
				sum(flt(r.closing_amount) for r in cash),
				sum(flt(r.difference) for r in cash),
			)
	return out


def by_shift(filters):
	rows = shifts(filters)
	names = [s.name for s in rows]
	bills = shift_bills(names)
	paid = paid_by_mode(bills)
	labels = shift_labels(names)
	cash = cash_figures(rows)
	voids = shift_voids(names)
	per = {n: frappe._dict(bills=0, returns=0, orders=set(), net_sales=0, discount=0, collected=0, paid={}) for n in names}
	modes = {}
	for b in bills:
		p = per[b.resto_shift]
		if cint(b.is_return):
			p.returns += 1
		else:
			p.bills += 1
			p.orders.add(b.order_key)
		p.net_sales += flt(b.net_sales)
		p.discount += flt(b.discount)
		p.collected += flt(b.collected)
		for mode, amount in paid[b.name].items():
			p.paid[mode] = flt(p.paid.get(mode)) + amount
			modes[mode] = flt(modes.get(mode)) + amount
	modes = sorted(modes, key=lambda m: -abs(modes[m]))
	data = []
	for s in rows:
		p = per[s.name]
		expected, counted, difference = cash[s.name]
		data.append(
			{
				"label": labels.get(s.name, s.name),
				"cashier": frappe.utils.get_fullname(s.user),
				"opened": s.opening_time,
				"closed": s.closing_time,
				"status": _(s.status, context="Resto Shift"),
				"bills": p.bills,
				"returns": p.returns,
				"orders": len(p.orders),
				"net_sales": p.net_sales,
				"discount": p.discount,
				"collected": p.collected,
				**{mode_field(m): flt(p.paid.get(m)) for m in modes},
				"voided_amount": voids.get(s.name, {}).get("voided", 0),
				"cancelled_orders": voids.get(s.name, {}).get("cancelled", 0),
				"expected_cash": expected,
				"counted_cash": counted,
				"cash_difference": difference,
				"shift": s.name,
			}
		)
	columns = [
		{"fieldname": "label", "label": _("Shift"), "fieldtype": "Data", "width": 170},
		{"fieldname": "cashier", "label": _("Cashier"), "fieldtype": "Data", "width": 130},
		{"fieldname": "opened", "label": _("Opened At"), "fieldtype": "Datetime", "width": 150},
		{"fieldname": "closed", "label": _("Closed At", context="Resto Shifts Register"), "fieldtype": "Datetime", "width": 150},
		{"fieldname": "status", "label": _("Status"), "fieldtype": "Data", "width": 80},
		{"fieldname": "bills", "label": _("Bills"), "fieldtype": "Int", "width": 70},
		{"fieldname": "returns", "label": _("Returns"), "fieldtype": "Int", "width": 70},
		{"fieldname": "orders", "label": _("Orders", context="Resto Daily Reports"), "fieldtype": "Int", "width": 90},
		{"fieldname": "net_sales", "label": _("Net Sales"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "discount", "label": _("Discounts"), "fieldtype": "Currency", "width": 100},
		{"fieldname": "collected", "label": _("Total Collected"), "fieldtype": "Currency", "width": 120},
		*({"fieldname": mode_field(m), "label": _(m), "fieldtype": "Currency", "width": 110} for m in modes),
		{"fieldname": "voided_amount", "label": _("Voided Amount"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "cancelled_orders", "label": _("Cancelled Orders"), "fieldtype": "Int", "width": 100},
		{"fieldname": "expected_cash", "label": _("Expected Cash", context="Resto Shifts Register"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "counted_cash", "label": _("Counted Cash", context="Resto Shifts Register"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "cash_difference", "label": _("Over / Short", context="Resto Shifts Register"), "fieldtype": "Currency", "width": 110},
		# The system code last: people read the label.
		{"fieldname": "shift", "label": _("Shift Code", context="Resto Shifts Register"), "fieldtype": "Link", "options": "Resto Shift", "width": 140},
	]
	summary = [
		{"label": _("Net Sales"), "value": sum(d["net_sales"] for d in data), "datatype": "Currency", "indicator": "Blue"},
		{"label": _("Shifts", context="Resto Shifts Register"), "value": len(data), "datatype": "Int"},
		{
			"label": _("Over / Short", context="Resto Shifts Register"),
			"value": sum(flt(d["cash_difference"]) for d in data),
			"datatype": "Currency",
			"indicator": "Red" if sum(flt(d["cash_difference"]) for d in data) < 0 else "Green",
		},
	]
	if data:
		data.append(total_row(data, "label", ["bills", "returns", "orders", "net_sales", "discount", "collected", "voided_amount", "cancelled_orders", "expected_cash", "cash_difference", *(mode_field(m) for m in modes)]))
	return columns, data, None, None, summary


def by_cashier(filters):
	"""How each cashier did over the period: the bills they made (by date, as the daily sales report
	counts them), the lines they voided, the orders and bills they cancelled, their shifts' over/short."""
	cond = " and si.owner = %(cashier)s" if filters.get("cashier") else ""
	sold = frappe.db.sql(
		f"""select si.owner as person,
			sum(case when si.is_return = 0 then 1 else 0 end) as bills,
			count(distinct case when si.is_return = 0 then {ORDER_KEY} end) as orders,
			sum(si.base_net_total) as net_sales,
			sum(si.base_discount_amount + {ITEM_DISCOUNT}) as discount
		from `tabSales Invoice` si
		where si.docstatus = 1 and si.company = %(company)s and si.posting_date between %(from_date)s and %(to_date)s {cond}
		group by si.owner""",
		filters,
		as_dict=True,
	)
	people = {r.person: frappe._dict(r, user=r.person) for r in sold}

	def add(user, **values):
		row = people.setdefault(user, frappe._dict(user=user, bills=0, orders=0, net_sales=0, discount=0))
		for k, v in values.items():
			row[k] = flt(row.get(k)) + flt(v)

	for r in frappe.db.sql(
		"""select oi.voided_by as person, count(*) as line_count, sum(oi.amount) as amount
		from `tabResto Order Item` oi join `tabResto Order` o on o.name = oi.parent
		where oi.kitchen_status = 'Void' and ifnull(oi.voided_by, '') != '' and o.company = %(company)s
			and date(o.opened_at) between %(from_date)s and %(to_date)s
		group by oi.voided_by""",
		filters,
		as_dict=True,
	):
		add(r.person, voided_lines=r.line_count, voided_amount=r.amount)
	for r in frappe.db.sql(
		"""select o.modified_by as person, count(*) as n from `tabResto Order` o
		where o.status = 'Cancelled' and o.company = %(company)s and date(o.opened_at) between %(from_date)s and %(to_date)s
		group by o.modified_by""",
		filters,
		as_dict=True,
	):
		add(r.person, cancelled_orders=r.n)
	for r in frappe.db.sql(
		"""select si.modified_by as person, count(*) as n from `tabSales Invoice` si
		where si.docstatus = 2 and si.company = %(company)s and si.posting_date between %(from_date)s and %(to_date)s
		group by si.modified_by""",
		filters,
		as_dict=True,
	):
		add(r.person, cancelled_bills=r.n)
	for s in shifts(frappe._dict(filters, shift=None, status=None)):
		add(s.user, shifts=1, cash_difference=s.total_difference if s.status == "Closed" else 0)
	if filters.get("cashier"):
		people = {u: r for u, r in people.items() if u == filters.cashier}
	data = [
		{
			"cashier": frappe.utils.get_fullname(u),
			"shifts": cint(r.get("shifts")),
			"bills": cint(r.get("bills")),
			"orders": cint(r.get("orders")),
			"net_sales": flt(r.get("net_sales")),
			"discount": flt(r.get("discount")),
			"voided_lines": cint(r.get("voided_lines")),
			"voided_amount": flt(r.get("voided_amount")),
			"cancelled_orders": cint(r.get("cancelled_orders")),
			"cancelled_bills": cint(r.get("cancelled_bills")),
			"cash_difference": flt(r.get("cash_difference")),
			"user": u,
		}
		for u, r in people.items()
		if u
	]
	data.sort(key=lambda d: -d["net_sales"])
	columns = [
		{"fieldname": "cashier", "label": _("Cashier"), "fieldtype": "Data", "width": 150},
		{"fieldname": "shifts", "label": _("Shifts", context="Resto Shifts Register"), "fieldtype": "Int", "width": 80},
		{"fieldname": "bills", "label": _("Bills"), "fieldtype": "Int", "width": 70},
		{"fieldname": "orders", "label": _("Orders", context="Resto Daily Reports"), "fieldtype": "Int", "width": 90},
		{"fieldname": "net_sales", "label": _("Net Sales"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "discount", "label": _("Discounts"), "fieldtype": "Currency", "width": 100},
		{"fieldname": "voided_lines", "label": _("Voided Lines"), "fieldtype": "Int", "width": 90},
		{"fieldname": "voided_amount", "label": _("Voided Amount"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "cancelled_orders", "label": _("Cancelled Orders"), "fieldtype": "Int", "width": 100},
		{"fieldname": "cancelled_bills", "label": _("Cancelled Invoices"), "fieldtype": "Int", "width": 100},
		{"fieldname": "cash_difference", "label": _("Over / Short", context="Resto Shifts Register"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "user", "label": _("User"), "fieldtype": "Link", "options": "User", "width": 160},
	]
	if data:
		data.append(total_row(data, "cashier"))
	return columns, data, None, None, None
