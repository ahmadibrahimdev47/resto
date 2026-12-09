"""Customers by business day, for «العملاء المتكررون» and «بيانات العملاء» (D-323).

A bill is a submitted Sales Invoice of the company; a return is netted onto the bill it returns and
never counts as a visit. Business day and time of a bill as the other Resto reports (demand.py): a
floor bill counts when its order was opened, and a bill before "Business Day Starts At" counts for
the day before. The walk-in customer of the POS Profiles is left out unless asked for: everyone
nobody named is one customer that would count as coming back every day.
"""

from datetime import timedelta

import frappe
from frappe.utils import getdate

from resto.resto.demand import _JOINS, _NEAR, _SOLD_AT, _values, day_start_hour, first_weekday

GROUPS = ("Day", "Week", "Month", "Shift")


def walk_in_customers():
	return sorted(set(frappe.get_all("POS Profile", pluck="customer", filters={"customer": ("is", "set")})))


def bills(company, from_date, to_date, include_walk_in=False):
	"""One row per bill and per return of the business days from_date..to_date: customer, business
	day, time, shift, visit (its order, else the bill), order type, paid (grand total, rounded) and
	net. A return carries the day, shift, visit and order type of the bill it returns."""
	values = _values(company, from_date, to_date)
	cond = ""
	if not include_walk_in:
		values["walk_in"] = walk_in_customers() or [""]
		cond = "and si.customer not in %(walk_in)s"
	return frappe.db.sql(
		f"""
		select * from (
			select si.name, si.is_return, si.customer, si.customer_name,
				date({_SOLD_AT} - interval %(shift)s hour) as bday, {_SOLD_AT} as sold_at,
				coalesce(nullif(orig.resto_shift, ''), nullif(si.resto_shift, '')) as resto_shift,
				coalesce(nullif(si.resto_order, ''), nullif(orig.resto_order, ''), orig.name, si.name) as visit,
				coalesce(nullif(si.resto_order_type, ''), nullif(orig.resto_order_type, ''), '') as order_type,
				coalesce(nullif(si.base_rounded_total, 0), si.base_grand_total) as paid,
				si.base_net_total as net
			from `tabSales Invoice` si
			{_JOINS}
			where si.docstatus = 1 and si.company = %(company)s and {_NEAR} {cond}
		) t
		where bday between %(from_date)s and %(to_date)s
		order by sold_at
		""",
		values,
		as_dict=True,
	)


def first_bills(company, customers):
	"""{customer: their first bill ever (sold_at, bday, resto_shift)}, returns left out."""
	if not customers:
		return {}
	rows = frappe.db.sql(
		f"""
		select si.customer, {_SOLD_AT} as sold_at, date({_SOLD_AT} - interval %(shift)s hour) as bday,
			nullif(si.resto_shift, '') as resto_shift
		from `tabSales Invoice` si
		{_JOINS}
		where si.docstatus = 1 and si.is_return = 0 and si.company = %(company)s and si.customer in %(customers)s
		""",
		{"company": company, "customers": list(customers), "shift": day_start_hour()},
		as_dict=True,
	)
	first = {}
	for r in rows:
		if r.customer not in first or r.sold_at < first[r.customer].sold_at:
			first[r.customer] = r
	return first


def period_key(row, group):
	"""The period a bill (or a first bill) falls in: its business day, the first day of its week or
	month, or its shift (a bill without a shift: its business day)."""
	day = getdate(row.bday)
	if group == "Week":
		return day - timedelta(days=(day.weekday() - first_weekday()) % 7)
	if group == "Month":
		return day.replace(day=1)
	if group == "Shift":
		return row.resto_shift or day
	return day
