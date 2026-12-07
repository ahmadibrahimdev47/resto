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


def open_shifts(company):
	return frappe.get_all(
		"Resto Shift", filters={"status": "Open", "company": company, "docstatus": ("<", 2)}, fields=["name", "opening_time"], order_by="opening_time"
	)


@frappe.whitelist()
def get_overview(period="shift", company=None):
	# Managers only: the money of the day (System Manager and Resto Manager pass require_role).
	require_role("Accounts Manager")
	if period not in PERIODS and period != "shift":
		period = "shift"
	company = company or default_company()
	shifts = open_shifts(company) if period == "shift" else []
	if period == "shift" and not shifts:
		# No shift open: the day instead, and the board says so.
		period, no_open_shift = "today", 1
	else:
		no_open_shift = 0
	if period == "shift":
		from_date, to_date = getdate(shifts[0].opening_time), getdate(nowdate())
	else:
		from_date, to_date = period_dates(period)
	dates = {"company": company, "from_date": str(from_date), "to_date": str(to_date)}
	return {
		"period": period,
		"no_open_shift": no_open_shift,
		"open_shifts": len(shifts),
		"company": company,
		"from_date": str(from_date),
		"to_date": str(to_date),
		"currency": frappe.get_cached_value("Company", company, "default_currency"),
		**(shift_sales(dates) if period == "shift" else sales(dates)),
		**purchases(dates),
		"expenses": drawer_expenses(dates),
		**controls(dates),
		"drawer": drawer_cash(company),
		**floor_now(company),
		**accounts(company),
		"stock_value": _optional(stock_value, company),
		"short_items": _optional(short_items, company),
		"food_cost": _optional(food_cost, dates),
		"depreciation": _optional(depreciation_status, company),
	}


def depreciation_status(company):
	from resto.resto.depreciation import month_status

	return month_status(company)


def shift_sales(dates):
	"""The open shifts' figures, from the shifts register filtered to them (D-308): what was sold
	and collected since each opened, by whoever paid it there."""
	from resto.resto.report.resto_shifts_register import resto_shifts_register as register

	filters = {**dates, "view": "Shifts", "status": "Open"}
	columns, data = register.execute(dict(filters))[:2]
	total = _total(data)
	link = report_link("Resto Shifts Register", filters)
	modes = [c for c in columns if c["fieldname"].startswith("p_")]
	return {
		"net_sales": {"value": flt(total.get("net_sales")), "link": link},
		"orders": {"value": int(flt(total.get("orders"))), "link": link},
		"bills": {"value": int(flt(total.get("bills"))), "link": link},
		"collected": {"value": flt(total.get("collected")), "link": link},
		"discount": {"value": flt(total.get("discount")), "link": link},
		"payments": [{"mode": c["label"], "value": flt(total.get(c["fieldname"])), "link": link} for c in modes],
	}


def accounts(company):
	"""The safe, all cash and bank accounts, and the supplier dues, from the main accounts report (D-309)."""
	from resto.resto.report.resto_main_accounts import resto_main_accounts as report

	filters = {"company": company, "date": nowdate()}
	data = report.execute(dict(filters))[1]
	link = report_link("Resto Main Accounts", filters)
	safe = get_settings().get("main_safe_account")
	total = lambda key: sum(d["balance"] for d in data if d["group_key"] == key)  # noqa: E731
	return {
		"safe": {"value": next((d["balance"] for d in data if d["account"] == safe), 0), "link": link} if safe else None,
		"cash_and_bank": {"value": total("cash"), "link": link},
		"supplier_dues": {"value": total("payable"), "link": link},
	}


def stock_value(company):
	"""What the stores hold now, at its value (the current stock report's own total)."""
	from resto.resto.report.resto_current_stock import resto_current_stock as stock

	filters = {"company": company, "from_date": nowdate(), "to_date": nowdate()}
	data = stock.execute(dict(filters))[1]
	return {"value": sum(flt(d.get("bal_val")) for d in data), "link": report_link("Resto Current Stock", filters)}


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


def controls(dates):
	"""Voids and cancellations of the period (D-312): with the PIN or the reasons off they are the
	owner's after-the-fact review. Read from the voids and discounts report, each kind its own view."""
	from resto.resto.report.resto_voids_and_discounts import resto_voids_and_discounts as report

	out = {}
	for key, kind, value in (
		("voided", "Voided Items", lambda data: sum(flt(d.get("amount")) for d in data)),
		("cancelled_orders", "Cancelled Orders", len),
		("cancelled_bills", "Cancelled Invoices", len),
	):
		filters = {**dates, "type": kind}
		data = [d for d in report.execute(dict(filters))[1] if isinstance(d, dict) and not d.get("is_total")]
		out[key] = {"value": value(data), "count": len(data), "link": report_link("Resto Voids and Discounts", filters)}
	return out


def drawer_expenses(dates):
	"""Expenses paid through the shift menu (D-205), from the drawer or another payment source
	(D-310): the Journal Entries of the shifts, in force and dated in the period; equipment bought
	(D-311) is not an expense. The link lists those entries."""
	rows = frappe.db.sql(
		"""select e.journal_entry, e.amount
		from `tabResto Shift Expense` e
		join `tabJournal Entry` je on je.name = e.journal_entry
		where e.parenttype = 'Resto Shift' and je.docstatus = 1 and je.company = %(company)s and ifnull(e.is_asset, 0) = 0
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
