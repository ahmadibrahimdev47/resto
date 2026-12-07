"""Daily purchases (D-302): what was bought each day, from submitted Purchase Invoices and Purchase
Receipts, each bought line counted once.

- A Purchase Invoice line is counted at its invoice's net amount (after discount, before taxes). Billed
  from a Purchase Receipt, its day is the receipt's: the day the goods came in, as the stock ledger.
- The part of a Purchase Receipt line no submitted invoice bills yet is counted at the receipt's value.
- Cash purchases from the drawer (D-225) are Purchase Invoices too, shown apart as well.
- Returns are taken off on their own day.

Views: Days (a row per day), Suppliers by Day and Items by Day (a column per day, and the total), in
quantity (stock unit), amount or average rate.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt, formatdate, getdate

from resto.resto.report.resto_daily_sales.resto_daily_sales import day_columns, key, matrix, period_days, total_row
from resto.resto.report_utils import prepare_filters


def execute(filters=None):
	filters = prepare_filters(filters)
	view = filters.get("view") or "Days"
	lines = bought_lines(filters)
	if view == "Suppliers by Day":
		return suppliers_by_day(filters, lines)
	if view == "Items by Day":
		return items_by_day(filters, lines)
	if view == "Bills":
		return by_bill(filters, lines)
	return by_day(filters, lines)


def line_conditions(filters, alias):
	cond = ""
	if filters.get("item_group"):
		lft, rgt = frappe.db.get_value("Item Group", filters.item_group, ["lft", "rgt"])
		filters.ig_lft, filters.ig_rgt = lft, rgt
		cond += f""" and {alias}.item_group in (select name from `tabItem Group`
			where lft >= %(ig_lft)s and rgt <= %(ig_rgt)s)"""
	if filters.get("item_code"):
		cond += f" and {alias}.item_code = %(item_code)s"
	if filters.get("warehouse"):
		lft, rgt = frappe.db.get_value("Warehouse", filters.warehouse, ["lft", "rgt"])
		filters.wh_lft, filters.wh_rgt = lft, rgt
		cond += f""" and {alias}.warehouse in (select name from `tabWarehouse`
			where lft >= %(wh_lft)s and rgt <= %(wh_rgt)s)"""
	return cond


def bought_lines(filters):
	"""Every bought line of the period: day, document, supplier, item, stock qty, net amount, and
	whether it is a return or a cash purchase from the drawer."""
	supplier = " and {0}.supplier = %(supplier)s" if filters.get("supplier") else ""
	invoiced = frappe.db.sql(
		f"""
		select coalesce(pr.posting_date, pi.posting_date) as day, 'Purchase Invoice' as doctype, pi.name as doc,
			pi.supplier, pi.is_return, pii.item_code, pii.item_name, pii.item_group, pii.stock_uom as uom,
			pii.stock_qty as qty, pii.base_net_amount as amount,
			exists (select 1 from `tabResto Shift Purchase` sp where sp.purchase_invoice = pi.name
				and ifnull(sp.mode_of_payment, '') != '') as drawer
		from `tabPurchase Invoice Item` pii
		join `tabPurchase Invoice` pi on pi.name = pii.parent
		left join `tabPurchase Receipt` pr on pr.name = pii.purchase_receipt and pr.docstatus = 1
		where pi.docstatus = 1 and pi.company = %(company)s
			and coalesce(pr.posting_date, pi.posting_date) between %(from_date)s and %(to_date)s
			{supplier.format("pi")} {line_conditions(filters, "pii")}
		""",
		filters,
		as_dict=True,
	)
	received = frappe.db.sql(
		f"""
		select pr.posting_date as day, 'Purchase Receipt' as doctype, pr.name as doc, pr.supplier, pr.is_return,
			pri.item_code, pri.item_name, pri.item_group, pri.stock_uom as uom, pri.stock_qty, pri.base_net_amount,
			ifnull((select sum(pii.stock_qty) from `tabPurchase Invoice Item` pii
				join `tabPurchase Invoice` pi on pi.name = pii.parent
				where pii.pr_detail = pri.name and pi.docstatus = 1), 0) as billed_qty,
			0 as drawer
		from `tabPurchase Receipt Item` pri
		join `tabPurchase Receipt` pr on pr.name = pri.parent
		where pr.docstatus = 1 and pr.company = %(company)s
			and pr.posting_date between %(from_date)s and %(to_date)s
			{supplier.format("pr")} {line_conditions(filters, "pri")}
		""",
		filters,
		as_dict=True,
	)
	lines = list(invoiced)
	for r in received:
		# Only what no invoice bills yet; a part billed is counted on its invoice.
		left = flt(r.stock_qty) - flt(r.billed_qty)
		if abs(left) < 1e-9 or not flt(r.stock_qty) or (flt(r.stock_qty) > 0) != (left > 0):
			continue
		r.qty = left
		r.amount = flt(r.base_net_amount) * left / flt(r.stock_qty)
		lines.append(r)
	for r in lines:
		r.day = getdate(r.day)
	return lines


def by_day(filters, lines):
	days = {getdate(d): frappe._dict(docs=set(), drawer=set(), received=set(), returns=set(), suppliers=set(), amount=0, drawer_amount=0) for d in period_days(filters)}
	for r in lines:
		d = days.get(r.day)
		if d is None:
			continue
		d.amount += flt(r.amount)
		d.suppliers.add(r.supplier)
		if cint(r.is_return):
			d.returns.add((r.doctype, r.doc))
		elif r.doctype == "Purchase Receipt":
			d.received.add(r.doc)
		elif cint(r.drawer):
			d.drawer.add(r.doc)
		else:
			d.docs.add(r.doc)
		if cint(r.drawer):
			d.drawer_amount += flt(r.amount)
	data = [
		{
			"day": day,
			"invoices": len(d.docs),
			"drawer_purchases": len(d.drawer),
			"receipts": len(d.received),
			"returns": len(d.returns),
			"suppliers": len(d.suppliers),
			"drawer_amount": d.drawer_amount,
			"amount": d.amount,
		}
		for day, d in days.items()
	]
	columns = [
		{"fieldname": "day", "label": _("Date"), "fieldtype": "Date", "width": 110},
		{"fieldname": "invoices", "label": _("Purchase Invoices"), "fieldtype": "Int", "width": 110},
		{"fieldname": "drawer_purchases", "label": _("Cash Purchases from the Drawer"), "fieldtype": "Int", "width": 120},
		{"fieldname": "receipts", "label": _("Receipts Not Billed Yet"), "fieldtype": "Int", "width": 120},
		{"fieldname": "returns", "label": _("Returns"), "fieldtype": "Int", "width": 80},
		{"fieldname": "suppliers", "label": _("Suppliers"), "fieldtype": "Int", "width": 90},
		{"fieldname": "drawer_amount", "label": _("Paid from the Drawer"), "fieldtype": "Currency", "width": 130},
		{"fieldname": "amount", "label": _("Purchases (before Taxes)"), "fieldtype": "Currency", "width": 150},
	]
	total = sum(d["amount"] for d in data)
	drawer = sum(d["drawer_amount"] for d in data)
	summary = [
		{"label": _("Purchases (before Taxes)"), "value": total, "datatype": "Currency", "indicator": "Blue"},
		{"label": _("Paid from the Drawer"), "value": drawer, "datatype": "Currency"},
		{"label": _("Suppliers"), "value": len({r.supplier for r in lines}), "datatype": "Int"},
	]
	chart = {
		"data": {
			"labels": [formatdate(d["day"], "dd-MM") for d in data],
			"datasets": [{"name": _("Purchases (before Taxes)"), "values": [d["amount"] for d in data]}],
		},
		"type": "bar",
	}
	total = total_row(data, "day")
	# The suppliers of the whole period, not each day's count added up.
	total["suppliers"] = len({r.supplier for r in lines if r.day in days})
	data.append(total)
	return columns, data, None, chart, summary


def suppliers_by_day(filters, lines):
	_days, day_cols = day_columns(filters, "Currency")
	rows = [frappe._dict(supplier=r.supplier, day=r.day, value=r.amount) for r in lines]
	data = matrix(rows, ("supplier",))
	for d in data:
		d["supplier_name"] = frappe.get_cached_value("Supplier", d["supplier"], "supplier_name")
	# Suppliers named by their names: the name column would only repeat the supplier.
	names = any(d["supplier_name"] != d["supplier"] for d in data)
	if data:
		data.append(total_row(data, "supplier_name" if names else "supplier", [c["fieldname"] for c in day_cols]))
	columns = [
		{"fieldname": "supplier", "label": _("Supplier"), "fieldtype": "Link", "options": "Supplier", "width": 170},
		*([{"fieldname": "supplier_name", "label": _("Supplier Name"), "fieldtype": "Data", "width": 170}] if names else []),
		*day_cols,
	]
	return columns, data, None, None, None


def items_by_day(filters, lines):
	show = filters.get("show") or "Qty"
	_days, day_cols = day_columns(filters, "Float" if show == "Qty" else "Currency")
	qty, amount = {}, {}
	info = {}
	for r in lines:
		info.setdefault(r.item_code, {"item_code": r.item_code, "item_name": r.item_name, "uom": r.uom})
		k = (r.item_code, r.day)
		qty[k] = flt(qty.get(k)) + flt(r.qty)
		amount[k] = flt(amount.get(k)) + flt(r.amount)
	data = {}
	for (item_code, day), q in qty.items():
		row = data.setdefault(item_code, {**info[item_code], "total": 0, "_qty": 0, "_amount": 0})
		a = amount[(item_code, day)]
		row["_qty"] += q
		row["_amount"] += a
		row[key(day)] = q if show == "Qty" else a if show == "Amount" else (a / q if q else None)
	for row in data.values():
		row["total"] = row["_qty"] if show == "Qty" else row["_amount"] if show == "Amount" else (row["_amount"] / row["_qty"] if row["_qty"] else None)
	out = sorted(data.values(), key=lambda d: -abs(d["_amount"]))
	for row in out:
		row.pop("_qty")
		row.pop("_amount")
	if out and show != "Average Rate":
		# Different units do not add up to an average; quantities and amounts do.
		out.append(total_row(out, "item_name", [c["fieldname"] for c in day_cols]))
	columns = [
		{"fieldname": "item_code", "label": _("Item"), "fieldtype": "Link", "options": "Item", "width": 130},
		{"fieldname": "item_name", "label": _("Item Name"), "fieldtype": "Data", "width": 170},
		{"fieldname": "uom", "label": _("UOM"), "fieldtype": "Data", "width": 70},
		*day_cols,
	]
	return columns, out, None, None, None


def by_bill(filters, lines):
	"""One row per purchase bill (or receipt not billed yet) of the period, as the Days view counts
	it (D-308): its day, supplier, the supplier's own bill number, lines and amount; the document code last."""
	bills = {}
	for r in lines:
		b = bills.setdefault(
			(r.doctype, r.doc, r.day),
			frappe._dict(day=r.day, doctype=r.doctype, doc=r.doc, supplier=r.supplier, lines=0, amount=0, drawer=cint(r.drawer), is_return=cint(r.is_return)),
		)
		b.lines += 1
		b.amount += flt(r.amount)
	invoices = [d for t, d, _day in bills if t == "Purchase Invoice"]
	bill_nos = dict(frappe.get_all("Purchase Invoice", filters={"name": ("in", invoices or [""])}, fields=["name", "bill_no"], as_list=True))
	data = []
	for b in sorted(bills.values(), key=lambda b: (b.day, b.supplier or "", b.doc)):
		if b.is_return:
			kind = _("Return")
		elif b.drawer:
			kind = _("Cash Purchase from the Drawer", context="Resto Daily Reports")
		elif b.doctype == "Purchase Receipt":
			kind = _("Receipt Not Billed Yet", context="Resto Daily Reports")
		else:
			kind = _("Purchase Invoice")
		data.append(
			{
				"day": b.day,
				"supplier_name": frappe.get_cached_value("Supplier", b.supplier, "supplier_name") or b.supplier,
				"bill_no": bill_nos.get(b.doc) or "",
				"kind": kind,
				"lines": b.lines,
				"amount": b.amount,
				"doctype": b.doctype,
				"doc": b.doc,
			}
		)
	columns = [
		{"fieldname": "day", "label": _("Date"), "fieldtype": "Date", "width": 100},
		{"fieldname": "supplier_name", "label": _("Supplier"), "fieldtype": "Data", "width": 170},
		{"fieldname": "bill_no", "label": _("Supplier Invoice No"), "fieldtype": "Data", "width": 120},
		{"fieldname": "kind", "label": _("Type"), "fieldtype": "Data", "width": 150},
		{"fieldname": "lines", "label": _("Lines", context="Resto Daily Reports"), "fieldtype": "Int", "width": 70},
		{"fieldname": "amount", "label": _("Purchases (before Taxes)"), "fieldtype": "Currency", "width": 150},
		# The document code last: people read the supplier and the date.
		{"fieldname": "doctype", "label": _("Document Type"), "fieldtype": "Data", "width": 10, "hidden": 1},
		{"fieldname": "doc", "label": _("Document"), "fieldtype": "Dynamic Link", "options": "doctype", "width": 160},
	]
	if data:
		data.append(total_row(data, "day", ["lines", "amount"]))
	return columns, data, None, None, None
