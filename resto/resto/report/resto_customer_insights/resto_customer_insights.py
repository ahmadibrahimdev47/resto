"""«بيانات العملاء»: each customer of the period, their visits, what they paid, their average bill,
their first visit ever and last visit, the order type they come for most, and their invoices. New:
their first bill ever is in the period; else returning. Business days, returns netted and the
walk-in customer left out as in «العملاء المتكررون» (customers.py, D-323). The base for loyalty."""

from collections import Counter

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate

from resto.resto.customers import bills, first_bills
from resto.resto.report_utils import prepare_filters


def execute(filters=None):
	filters = prepare_filters(filters)
	rows = bills(filters.company, filters.from_date, filters.to_date, cint(filters.get("include_walk_in")))
	per = {}
	for r in rows:
		c = per.setdefault(
			r.customer,
			frappe._dict(customer=r.customer, customer_name=r.customer_name, visits=set(), bills=0, paid=0, net=0, last=None, types=Counter()),
		)
		# A return lowers what was paid; it is not a visit.
		c.paid += flt(r.paid)
		c.net += flt(r.net)
		if r.is_return:
			continue
		if r.visit not in c.visits:
			c.types[r.order_type] += 1
		c.visits.add(r.visit)
		c.bills += 1
		c.last = max(c.last, getdate(r.bday)) if c.last else getdate(r.bday)
	first = first_bills(filters.company, list(per))
	mobiles = dict(
		frappe.get_all("Customer", filters={"name": ("in", list(per) or [""])}, fields=["name", "mobile_no"], as_list=True)
	)

	data = []
	for c in per.values():
		if not c.bills:
			continue  # only a return in the period
		first_visit = getdate(first[c.customer].bday) if c.customer in first else None
		is_new = int(bool(first_visit) and first_visit >= getdate(filters.from_date))
		top = max(c.types.items(), key=lambda kv: kv[1])[0] if c.types else ""
		data.append(
			{
				"customer": c.customer,
				"customer_name": c.customer_name,
				"mobile": mobiles.get(c.customer),
				"visits": len(c.visits),
				"bills": c.bills,
				"total_paid": flt(c.paid, 2),
				"avg_bill": flt(c.paid / c.bills, 2),
				"net_sales": flt(c.net, 2),
				"first_visit": first_visit,
				"last_visit": c.last,
				"order_type": _(top, context="Resto") if top else _("Counter", context="Resto"),
				"is_new": is_new,
				"type": _("New") if is_new else _("Returning"),
				"invoices": c.customer,
			}
		)
	data.sort(key=lambda d: d["total_paid"], reverse=True)

	columns = [
		{"fieldname": "customer", "label": _("Customer"), "fieldtype": "Link", "options": "Customer", "width": 140},
		{"fieldname": "customer_name", "label": _("Customer Name"), "fieldtype": "Data", "width": 160},
		{"fieldname": "mobile", "label": _("Phone"), "fieldtype": "Data", "width": 110},
		{"fieldname": "visits", "label": _("Visits"), "fieldtype": "Int", "width": 70},
		{"fieldname": "total_paid", "label": _("Total Paid"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "avg_bill", "label": _("Average Bill"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "net_sales", "label": _("Net Sales"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "first_visit", "label": _("First Visit"), "fieldtype": "Date", "width": 100},
		{"fieldname": "last_visit", "label": _("Last Visit"), "fieldtype": "Date", "width": 100},
		{"fieldname": "order_type", "label": _("Most Common Order Type"), "fieldtype": "Data", "width": 120},
		{"fieldname": "type", "label": _("Type"), "fieldtype": "Data", "width": 90},
		{"fieldname": "invoices", "label": _("Invoices"), "fieldtype": "Data", "width": 90},
	]
	new = sum(d["is_new"] for d in data)
	summary = [
		{"label": _("Customers"), "value": len(data), "datatype": "Int"},
		{"label": _("New"), "value": new, "datatype": "Int", "indicator": "Green"},
		{"label": _("Returning"), "value": len(data) - new, "datatype": "Int", "indicator": "Blue"},
		{"label": _("Came More Than Once"), "value": sum(1 for d in data if d["visits"] > 1), "datatype": "Int"},
		{"label": _("Total Paid"), "value": sum(d["total_paid"] for d in data), "datatype": "Currency"},
	]
	return columns, data, None, None, summary
