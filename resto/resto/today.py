"""«لوحة اليوم» (D-305): one screen that answers "how is the day going" for a manager.

Every figure is read from the report, list or screen it links to, run with the same company and
dates: the sales and payments from the daily sales report, the purchases from the daily purchases
report, the short items from the current stock report. The figure on the board and the one the link
opens are the same by construction, and the tests hold them to it.
"""

import frappe
from frappe import _
from frappe.utils import (
	add_days,
	add_to_date,
	cint,
	flt,
	get_datetime,
	get_first_day,
	get_first_day_of_week,
	getdate,
	now_datetime,
	nowdate,
)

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
		# The short items are listed in «محتاج انتباهك» when it shows them (D-326); else their card.
		"short_items": None if reorder_in_attention() else _optional(short_items, company),
		"waste_drafts": waste_drafts(company),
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
		("delivery_fees", "Delivery Fees", lambda data: sum(flt(d.get("less_by")) for d in data)),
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


# --------------------------------------------------------------------------- «محتاج انتباهك» (D-326)


def attention_on():
	return bool(cint(get_settings().get("attention_box")))


def reorder_in_attention():
	return attention_on() and bool(cint(get_settings().get("attention_reorder")))


def waste_drafts(company):
	"""Waste the kitchen recorded and a manager has not approved yet: how many, and their cost as
	estimated on the draft. The link lists them."""
	if not cint(get_settings().get("waste_approval_card")):
		return None
	rows = frappe.get_all("Resto Waste", filters={"docstatus": 0, "company": company}, fields=["total_amount"])
	return {
		"value": len(rows),
		"amount": flt(sum(flt(r.total_amount) for r in rows)),
		"link": list_link("Resto Waste", {"docstatus": 0, "company": company}),
	}


@frappe.whitelist()
def get_attention(company=None):
	"""What needs the manager now, read again every minute by the board: tables open too long,
	kitchen tickets late, bills asked for and not paid, and the items to reorder. Each row says
	where it opens."""
	require_role("Accounts Manager")
	if not attention_on():
		return None
	company = company or default_company()
	now = now_datetime()
	rows = long_tables(company, now) + late_tickets(now) + unpaid_bills(company, now) + prep_run_out() + auto_transfers(company, now) + below_zero(company) + offline_rows()
	return {"rows": rows, "reorder": reorder_items(company) if reorder_in_attention() else None}


def _minutes(since, now):
	return max(int((now - get_datetime(since)).total_seconds() // 60), 0) if since else 0


def _order_label(order_type, table, order_no, name):
	if table:
		return _("Table {0}", context="Resto").format(table)
	return f"{_(order_type, context='Resto')} #{order_no or name}"


LIMIT = 20


def long_tables(company, now):
	"""Tables open past the setting in this business day. Tables still open from an earlier
	business day are one row of how many (D-330): a table nobody closed is not open for days."""
	from resto.resto.kitchen import business_day_start

	after = cint(get_settings().get("long_table_minutes")) or 90
	day_start = business_day_start(now)
	open_tables = {
		"status": ("in", OPEN_STATUSES),
		"company": company,
		"order_type": "Dine In",
		"resto_table": ("is", "set"),
	}
	old = frappe.db.count("Resto Order", {**open_tables, "opened_at": ("<", day_start)})
	orders = frappe.get_all(
		"Resto Order",
		filters={
			**open_tables,
			"opened_at": ("between", (day_start, add_to_date(now, minutes=-after))),
		},
		fields=["name", "resto_table", "opened_at"],
		order_by="opened_at asc",
		limit=LIMIT,
	)
	rows = [
		{
			"kind": "table",
			"title": _("Table {0}", context="Resto").format(o.resto_table),
			"note": _("Open for a long time", context="Resto Today"),
			"minutes": _minutes(o.opened_at, now),
			"link": {"page": "resto-floor", "order": o.name},
		}
		for o in orders
	]
	if old:
		rows.append(
			{
				"kind": "table",
				"title": _("Tables open from an earlier business day: {0}", context="Resto Today").format(old),
				"note": _("Close or cancel them on the floor", context="Resto Today"),
				"minutes": None,
				"link": {"page": "resto-floor"},
			}
		)
	return rows


def late_tickets(now):
	"""Kitchen tickets of this business day past the late threshold, one row per order (its latest
	ticket's time, its stations). Tickets left open from an earlier business day are not late, they
	were not closed: one row says how many, so a forgotten one does not read as days late."""
	from resto.resto.kitchen import business_day_start, late_minutes

	late, day_start = late_minutes(), business_day_start(now)
	open_tickets = {"status": ("in", ("New", "In Progress")), "ticket_type": "Order", "sent_at": ("is", "set")}
	tickets = frappe.get_all(
		"Resto Kitchen Ticket",
		filters=open_tickets,
		# Brought back to the kitchen: timed from then, as the kitchen screen times it.
		or_filters={"sent_at": (">=", day_start), "recalled_at": (">=", day_start)},
		fields=["name", "resto_order", "order_type", "resto_table", "order_no", "station", "sent_at", "recalled_at"],
		order_by="sent_at asc",
		limit=500,
	)
	orders = {}
	for t in tickets:
		minutes = _minutes(t.recalled_at or t.sent_at, now)
		if minutes < late:
			continue
		row = orders.get(t.resto_order)
		if not row:
			row = orders[t.resto_order] = {
				"kind": "ticket",
				"order": t.resto_order,
				"title": _order_label(t.order_type, t.resto_table, t.order_no, t.resto_order),
				"stations": [],
				"minutes": minutes,
				"link": {"page": "resto-kitchen"},
			}
		row["minutes"] = max(row["minutes"], minutes)
		if t.station and t.station not in row["stations"]:
			row["stations"].append(t.station)
	rows = sorted(orders.values(), key=lambda r: -r["minutes"])[:LIMIT]
	for r in rows:
		stations = r.pop("stations")
		r["note"] = _("Late in the kitchen", context="Resto Today") + (f" · {'، '.join(stations)}" if stations else "")

	old = frappe.db.sql(
		"""select count(*) from `tabResto Kitchen Ticket`
		where status in ('New', 'In Progress') and ticket_type = 'Order' and sent_at is not null
			and coalesce(recalled_at, sent_at) < %s""",
		day_start,
	)[0][0]
	if old:
		rows.append(
			{
				"kind": "ticket",
				"order": None,
				"title": _("Kitchen tickets not closed: {0}", context="Resto Today").format(old),
				"note": _("From an earlier business day", context="Resto Today"),
				"minutes": None,
				"link": {"page": "resto-kitchen"},
			}
		)
	return rows


def unpaid_bills(company, now):
	orders = frappe.get_all(
		"Resto Order",
		filters={"status": "Bill Requested", "company": company},
		fields=["name", "order_type", "resto_table", "order_no", "bill_requested_at", "opened_at"],
		order_by="bill_requested_at asc",
		limit=LIMIT,
	)
	return [
		{
			"kind": "bill",
			"title": _order_label(o.order_type, o.resto_table, o.order_no, o.name),
			"note": _("Bill asked for and not paid", context="Resto Today"),
			"minutes": _minutes(o.bill_requested_at or o.opened_at, now),
			"since": 1,
			"link": {"page": "resto-floor", "order": o.name},
		}
		for o in orders
	]


SHOWN_DISHES = 5


def dish_names(dishes, shown=SHOWN_DISHES):
	"""The first dishes and how many more: «أ، ب، ج، د، هـ و3 غيرها» (D-330)."""
	names = [d["item_name"] or d["item_code"] for d in dishes]
	more = len(names) - shown
	return "، ".join(names[:shown]) + (" " + _("and {0} more", context="Resto Sold Out").format(more) if more > 0 else "")


def prep_run_out():
	"""A prepared ingredient that ran out while dishes that use it are still on the menu (D-328): the
	row opens the same question as on the kitchen screen."""
	from resto.resto import sold_out

	return [
		{
			"kind": "prep",
			"title": _("{0} ran out of prep").format(s["prep_name"] or s["prep_item"]),
			"note": _("{0} still on the menu").format(dish_names(s["dishes"])),
			"prep": s,
			"link": None,
		}
		for s in sold_out.prep_suggestions()
	]


def auto_transfers(company, now):
	"""What the bills moved into the kitchen by themselves this business day (D-355): the kitchen
	keeps running short of these, so the purchase should bring them straight into it. The row
	lists the transfers."""
	from resto.resto.kitchen import business_day_start

	day_start = business_day_start(now)
	rows = frappe.db.sql(
		"""select se.name, sed.item_code, sed.item_name from `tabStock Entry` se
		join `tabStock Entry Detail` sed on sed.parent = se.name
		where se.docstatus = 1 and se.resto_auto_transfer = 1 and se.company = %s and se.creation >= %s""",
		(company, day_start),
		as_dict=True,
	)
	if not rows:
		return []
	names = sorted({r.item_name or r.item_code for r in rows})
	count = len({r.name for r in rows})
	return [
		{
			"kind": "transfer",
			"title": _("Moved into the kitchen by itself today: {0}", context="Resto Today").format(count),
			"note": _("Short at billing: {0}. Buy them straight into the kitchen", context="Resto Today").format(
				"، ".join(names[:5]) + ("…" if len(names) > 5 else "")
			),
			"minutes": None,
			"link": list_link("Stock Entry", {"resto_auto_transfer": 1, "docstatus": 1, "company": company}),
		}
	]


def offline_rows():
	"""What was saved after a lost connection and needs a look (D-360)."""
	from resto.resto import offline

	return offline.attention_row()


def below_zero_items(company):
	"""Stock items below zero in a store of the company (D-356): what a bill took that was never
	received. Prepared ingredients are left out: they go below zero by design until their prep is
	posted (D-328 has their own row)."""
	settings = get_settings()
	prepared = ""
	values = [company]
	bounds = frappe.db.get_value("Item Group", settings.prepared_item_group, ["lft", "rgt"]) if settings.get("prepared_item_group") else None
	if bounds:
		prepared = """and i.item_group not in (select name from `tabItem Group` where lft >= %s and rgt <= %s)"""
		values += list(bounds)
	return frappe.db.sql(
		f"""select b.item_code, i.item_name, b.warehouse, b.actual_qty, i.stock_uom from `tabBin` b
		join `tabWarehouse` w on w.name = b.warehouse
		join `tabItem` i on i.name = b.item_code
		where w.company = %s and b.actual_qty < 0 {prepared}
		order by b.actual_qty""",
		values,
		as_dict=True,
	)


def below_zero(company):
	"""The board's row for the items below zero (D-356): the safety net of packaging allowed below
	zero, so a missing purchase is never hidden. It opens a new purchase invoice."""
	rows = below_zero_items(company)
	if not rows:
		return []
	shown = [
		"{0} ({1}): {2} {3}".format(r.item_name or r.item_code, r.warehouse, flt(r.actual_qty, 3), _(r.stock_uom)) for r in rows[:5]
	]
	return [
		{
			"kind": "negative",
			"title": _("Items with a balance below zero: {0}", context="Resto Today").format(len(rows)),
			"note": _("{0}. Record their purchase into the store", context="Resto Today").format(
				"، ".join(shown) + ("…" if len(rows) > 5 else "")
			),
			"minutes": None,
			"link": {"new": "Purchase Invoice", "values": {"company": company, "update_stock": 1}},
		}
	]


def reorder_items(company):
	"""Items at or below the reorder level set on the item for a store (the Item's own Reorder
	table), as the current stock report counts them: what the store holds now, and the level."""
	from resto.resto.report.resto_current_stock.resto_current_stock import _reorder_levels

	levels = _reorder_levels(frappe._dict(company=company))
	if not levels:
		return {"rows": [], "link": report_link("Resto Current Stock", _stock_filters(company))}
	held = {
		(b.item_code, b.warehouse): flt(b.actual_qty)
		for b in frappe.get_all(
			"Bin",
			filters={"item_code": ("in", list({k[0] for k in levels}))},
			fields=["item_code", "warehouse", "actual_qty"],
		)
	}
	rows = []
	for (item_code, warehouse), level in levels.items():
		qty = held.get((item_code, warehouse), 0)
		if qty <= level.level:
			rows.append(
				{
					"item_code": item_code,
					"item_name": level.item_name,
					"warehouse": warehouse,
					"uom": level.stock_uom,
					"qty": qty,
					"level": level.level,
					# As the report suggests: the reorder quantity, or at least back up to the level.
					"to_order": max(level.qty, level.level - qty),
				}
			)
	rows.sort(key=lambda r: (r["qty"] / r["level"] if r["level"] else 0, r["item_name"] or r["item_code"]))
	return {"rows": rows, "link": report_link("Resto Current Stock", _stock_filters(company))}


def _stock_filters(company):
	return {"company": company, "from_date": nowdate(), "to_date": nowdate(), "short_only": 1}


@frappe.whitelist()
def reorder_purchase(company=None):
	"""A new Purchase Invoice, not saved, with the items to reorder at their suggested quantity, each
	to its store and the stock updated: the manager picks the supplier, checks the prices and saves."""
	require_role("Accounts Manager")
	company = company or default_company()
	items = (reorder_items(company) or {}).get("rows") or []
	if not items:
		frappe.throw(_("No item is at or below its reorder level"))
	pi = frappe.new_doc("Purchase Invoice")
	pi.company = company
	pi.update_stock = 1
	pi.posting_date = nowdate()
	for r in items:
		pi.append(
			"items",
			{
				"item_code": r["item_code"],
				"item_name": r["item_name"],
				"qty": r["to_order"],
				"uom": r["uom"],
				"stock_uom": r["uom"],
				"conversion_factor": 1,
				"warehouse": r["warehouse"],
			},
		)
	try:
		# The prices and accounts ERPNext fills for each item, as when it is picked on the form.
		pi.set_missing_values()
	except Exception:
		frappe.clear_messages()
		frappe.log_error("Resto Today: reorder purchase defaults")
	_reorder_supplier(pi)
	_reorder_rates(pi)
	try:
		pi.calculate_taxes_and_totals()
	except Exception:
		frappe.clear_messages()
		frappe.log_error("Resto Today: reorder purchase totals")
	return pi.as_dict()


PARTY_FIELDS = (
	"supplier",
	"supplier_name",
	"supplier_address",
	"address_display",
	"contact_person",
	"contact_display",
	"contact_email",
	"contact_mobile",
)


def _reorder_supplier(pi):
	"""ERPNext puts the first item's default supplier on the invoice. Kept only when every item has
	that same default supplier; otherwise the manager picks it (D-330)."""
	defaults = {
		frappe.db.get_value("Item Default", {"parent": d.item_code, "company": pi.company}, "default_supplier")
		for d in pi.items
	}
	shared = next(iter(defaults)) if len(defaults) == 1 else None
	if shared:
		if pi.supplier != shared:
			pi.supplier = shared
			pi.supplier_name = frappe.db.get_value("Supplier", shared, "supplier_name")
		return
	for field in PARTY_FIELDS:
		if pi.meta.get_field(field):
			pi.set(field, None)


def _reorder_rates(pi):
	"""An item with no price from a buying price list is priced at its last purchase rate, or its
	latest buying price, per stock unit (D-330); the manager checks them before saving."""
	for d in pi.items:
		if flt(d.rate):
			continue
		rate = flt(frappe.db.get_value("Item", d.item_code, "last_purchase_rate"))
		if not rate:
			rate = flt(
				frappe.db.get_value(
					"Item Price",
					{"item_code": d.item_code, "buying": 1, "uom": ("in", (d.stock_uom, "", None))},
					"price_list_rate",
					order_by="modified desc",
				)
			)
		if rate:
			d.rate = rate * flt(d.conversion_factor or 1)
