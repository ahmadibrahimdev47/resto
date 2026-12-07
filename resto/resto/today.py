"""«لوحة اليوم» (D-305): one screen that answers "how is the day going" for a manager.

Every figure is read from the report, list or screen it links to, run with the same company and
dates: the sales and payments from the daily sales report, the purchases from the daily purchases
report, the short items from the current stock report. The figure on the board and the one the link
opens are the same by construction, and the tests hold them to it.
"""

import frappe
from frappe import _
from frappe.utils import add_days, flt, get_first_day, get_first_day_of_week, getdate, nowdate

from resto.resto.utils import get_settings, require_role

PERIODS = ("today", "yesterday", "week", "month")
OPEN_STATUSES = ("Open", "Bill Requested")


def period_dates(period, today=None):
	"""(from, to) of a period that ends today (or yesterday)."""
	today = getdate(today or nowdate())
	if period == "yesterday":
		day = add_days(today, -1)
		return getdate(day), getdate(day)
	if period == "week":
		return getdate(get_first_day_of_week(today)), today
	if period == "month":
		return getdate(get_first_day(today)), today
	return today, today


def default_company():
	return get_settings().company or frappe.defaults.get_user_default("Company") or frappe.db.get_value("Company", {}, "name")


@frappe.whitelist()
def get_overview(period="today", company=None):
	# Managers only: the money of the day (System Manager and Resto Manager pass require_role).
	require_role("Accounts Manager")
	if period not in PERIODS:
		period = "today"
	company = company or default_company()
	from_date, to_date = period_dates(period)
	dates = {"company": company, "from_date": str(from_date), "to_date": str(to_date)}
	return {
		"period": period,
		"company": company,
		"from_date": str(from_date),
		"to_date": str(to_date),
		"currency": frappe.get_cached_value("Company", company, "default_currency"),
		**sales(dates),
		**purchases(dates),
		"expenses": drawer_expenses(dates),
		"drawer": drawer_cash(company),
		**floor_now(company),
		"short_items": _optional(short_items, company),
		"food_cost": _optional(food_cost, dates),
	}


def _optional(figure, *args):
	"""A figure that leans on stock and recipe data: when it cannot be worked out, its card is left
	out and the error logged, and the rest of the board still shows."""
	try:
		return figure(*args)
	except frappe.PermissionError:
		raise
	except Exception:
		frappe.log_error(f"Resto Today: {figure.__name__}")
		return None


def report_link(report, filters):
	return {"report": report, "filters": filters}


def list_link(doctype, filters):
	return {"list": doctype, "filters": filters}


def _total(data):
	return next((d for d in data if d.get("is_total")), {})


def sales(dates):
	from resto.resto.report.resto_daily_sales import resto_daily_sales as daily

	filters = {**dates, "view": "Days", "payments": 1}
	columns, data = daily.execute(dict(filters))[:2]
	total = _total(data)
	link = report_link("Resto Daily Sales", filters)
	modes = [c for c in columns if c["fieldname"].startswith("p_")]
	return {
		"net_sales": {"value": flt(total.get("net_sales")), "link": link},
		# The counts of the daily sales report's total row: an order paid over two days is in each.
		"orders": {"value": int(flt(total.get("orders"))), "link": link},
		"bills": {"value": int(flt(total.get("bills"))), "link": link},
		# The orders register adds up to the same collected total (D-303): one row per order to look into.
		"collected": {"value": flt(total.get("collected")), "link": report_link("Resto Orders Register", {**dates, "view": "Orders"})},
		"discount": {"value": flt(total.get("discount")), "link": link},
		# Each mode as the daily sales report's column shows it (the change given back off the cash).
		"payments": [{"mode": c["label"], "value": flt(total.get(c["fieldname"])), "link": link} for c in modes],
	}


def purchases(dates):
	from resto.resto.report.resto_daily_purchases import resto_daily_purchases as daily

	filters = {**dates, "view": "Days"}
	total = _total(daily.execute(dict(filters))[1])
	link = report_link("Resto Daily Purchases", filters)
	return {
		"purchases": {"value": flt(total.get("amount")), "link": link},
		"drawer_purchases": {"value": flt(total.get("drawer_amount")), "link": link},
	}


def drawer_expenses(dates):
	"""Expenses paid from a cashier's drawer (D-205): the Journal Entries of the shifts, in force and
	dated in the period. The link lists those entries."""
	rows = frappe.db.sql(
		"""select e.journal_entry, e.amount
		from `tabResto Shift Expense` e
		join `tabJournal Entry` je on je.name = e.journal_entry
		where e.parenttype = 'Resto Shift' and je.docstatus = 1 and je.company = %(company)s
			and je.posting_date between %(from_date)s and %(to_date)s""",
		dates,
		as_dict=True,
	)
	names = sorted({r.journal_entry for r in rows})
	return {"value": flt(sum(flt(r.amount) for r in rows)), "count": len(names), "link": list_link("Journal Entry", {"name": ["in", names or [""]]})}


def drawer_cash(company):
	"""The cash expected in the open shifts' drawers now (the shift's own figure, D-236)."""
	from resto.resto import shift as shifts

	value, names = 0.0, []
	for name in frappe.get_all("Resto Shift", filters={"status": "Open", "company": company}, pluck="name"):
		doc = frappe.get_doc("Resto Shift", name)
		for row in shifts.compute(doc)["rows"]:
			if frappe.get_cached_value("Mode of Payment", row["mode_of_payment"], "type") == "Cash":
				value += flt(row["expected_amount"])
		names.append(name)
	return {"value": value, "count": len(names), "link": list_link("Resto Shift", {"status": "Open", "company": company})}


def floor_now(company):
	"""Tables taken and orders not paid yet, now (whatever the period)."""
	open_orders = frappe.get_all(
		"Resto Order",
		filters={"status": ("in", OPEN_STATUSES), "company": company},
		fields=["name", "resto_table", "status"],
	)
	return {
		"open_tables": {"value": len({o.resto_table for o in open_orders if o.resto_table}), "link": {"page": "resto-floor"}},
		"open_orders": {
			"value": len(open_orders),
			"link": list_link("Resto Order", {"status": ["in", list(OPEN_STATUSES)], "company": company}),
		},
		"bill_requested": {
			"value": sum(1 for o in open_orders if o.status == "Bill Requested"),
			"link": list_link("Resto Order", {"status": "Bill Requested", "company": company}),
		},
	}


def short_items(company):
	"""Items at or below the reorder level set for a store, now."""
	from resto.resto.report.resto_current_stock import resto_current_stock as stock

	filters = {"company": company, "from_date": nowdate(), "to_date": nowdate(), "short_only": 1}
	data = stock.execute(dict(filters))[1]
	return {"value": sum(1 for d in data if d.get("short")), "link": report_link("Resto Current Stock", filters)}


def food_cost(dates):
	"""Total food cost % of the period, as the food cost report's summary gives it."""
	from resto.resto.report.resto_food_cost import resto_food_cost as report

	filters = {**dates, "group_by": "Item Group"}
	summary = report.execute(dict(filters))[4] or []
	label = _("Total Food Cost %")
	value = next((s["value"] for s in summary if s["label"] == label), 0)
	return {"value": flt(value), "link": report_link("Resto Food Cost", filters)}
