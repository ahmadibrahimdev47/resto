"""Control report: voided items, discounts, item discounts, free extras, changed delivery fees,
cancelled orders and cancelled invoices."""

import frappe
from frappe import _
from frappe.utils import flt

from resto.resto.report_utils import cost_by_invoice_row, prepare_filters


def execute(filters=None):
	filters = prepare_filters(filters)
	kind = filters.get("type") or "Voided Items"
	return {
		"Voided Items": voided_items,
		"Discounts": discounts,
		"Item Discounts": item_discounts,
		"Free Extras": free_extras,
		"Delivery Fees": delivery_fees,
		"Open Price": open_prices,
		"Cancelled Orders": cancelled_orders,
		"Cancelled Invoices": cancelled_invoices,
	}[kind](filters)


def link(fieldname, label, options, width=130):
	return {"fieldname": fieldname, "label": label, "fieldtype": "Link", "options": options, "width": width}


def voided_items(filters):
	data = frappe.db.sql(
		"""
		select o.name as resto_order, date(o.opened_at) as date, o.resto_table, oi.item_code, oi.item_name,
			oi.qty, oi.amount, coalesce(nullif(trim(oi.void_reason), ''), '—') as void_reason, oi.voided_by,
			oi.modified as voided_on, o.waiter,
			if(oi.station is null or oi.station = '', 0, 1) as was_sent, o.status as order_status
		from `tabResto Order Item` oi join `tabResto Order` o on o.name = oi.parent
		where oi.kitchen_status = 'Void' and o.company = %(company)s
			and date(o.opened_at) between %(from_date)s and %(to_date)s
		order by o.opened_at
		""",
		filters,
		as_dict=True,
	)
	columns = [
		{"fieldname": "date", "label": _("Date"), "fieldtype": "Date", "width": 100},
		link("resto_order", _("Order"), "Resto Order"),
		link("resto_table", _("Table", context="Resto"), "Resto Table", 80),
		link("item_code", _("Item"), "Item"),
		{"fieldname": "item_name", "label": _("Item Name"), "fieldtype": "Data", "width": 150},
		{"fieldname": "qty", "label": _("Qty"), "fieldtype": "Float", "width": 70},
		{"fieldname": "amount", "label": _("Amount"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "was_sent", "label": _("Was Cooked"), "fieldtype": "Check", "width": 90},
		{"fieldname": "void_reason", "label": _("Void Reason"), "fieldtype": "Data", "width": 180},
		link("voided_by", _("Voided By"), "User"),
		# A voided line is not changed after: its last change is the void (D-312: shown when reasons are optional).
		{"fieldname": "voided_on", "label": _("Voided On"), "fieldtype": "Datetime", "width": 150},
		link("waiter", _("Waiter"), "User"),
		{"fieldname": "order_status", "label": _("Order Status"), "fieldtype": "Data", "width": 100},
	]
	summary = [
		{"label": _("Voided Lines"), "value": len(data), "datatype": "Int"},
		{"label": _("Voided Amount"), "value": sum(flt(d.amount) for d in data), "datatype": "Currency", "indicator": "Red"},
		{"label": _("Voided After Sending"), "value": sum(1 for d in data if d.was_sent), "datatype": "Int"},
	]
	return columns, data, None, None, summary


def discounts(filters):
	data = frappe.db.sql(
		"""
		select si.name as sales_invoice, si.posting_date as date, si.resto_order, si.resto_table,
			si.base_total as items_total, si.base_discount_amount as discount,
			if(si.base_total, si.base_discount_amount / si.base_total * 100, 0) as discount_pct,
			(select o.discount_reason from `tabResto Order` o where o.name = si.resto_order) as reason,
			ifnull(si.resto_waiter, si.owner) as waiter, si.owner as cashier
		from `tabSales Invoice` si
		where si.docstatus = 1 and si.company = %(company)s and si.base_discount_amount != 0
			and si.posting_date between %(from_date)s and %(to_date)s
		order by si.posting_date, si.name
		""",
		filters,
		as_dict=True,
	)
	columns = [
		{"fieldname": "date", "label": _("Date"), "fieldtype": "Date", "width": 100},
		link("sales_invoice", _("Sales Invoice"), "Sales Invoice"),
		link("resto_order", _("Order"), "Resto Order"),
		link("resto_table", _("Table", context="Resto"), "Resto Table", 80),
		{"fieldname": "items_total", "label": _("Items Total"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "discount", "label": _("Discount"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "discount_pct", "label": _("Discount %"), "fieldtype": "Percent", "width": 90},
		{"fieldname": "reason", "label": _("Discount Reason"), "fieldtype": "Data", "width": 180},
		link("waiter", _("Waiter"), "User"),
		link("cashier", _("Cashier"), "User"),
	]
	summary = [
		{"label": _("Discounted Bills"), "value": len(data), "datatype": "Int"},
		{"label": _("Total Discount"), "value": sum(flt(d.discount) for d in data), "datatype": "Currency", "indicator": "Orange"},
	]
	return columns, data, None, None, summary


def item_discounts(filters):
	"""Discounts given on one line (D-271): the row's price, what came off it, its cost, why and who
	gave or approved it. A 100% discount is a dish given free; its stock was issued all the same."""
	data = frappe.db.sql(
		"""
		select si.name as sales_invoice, si.posting_date as date, si.resto_order, si.resto_table,
			sii.name as row_name, sii.item_code, sii.description, sii.qty, sii.discount_percentage,
			sii.qty * sii.price_list_rate as value, sii.qty * sii.price_list_rate - sii.amount as discount,
			sii.resto_discount_reason as reason, sii.resto_discount_by as approved_by, si.owner as cashier
		from `tabSales Invoice Item` sii join `tabSales Invoice` si on si.name = sii.parent
		where si.docstatus = 1 and si.is_return = 0 and ifnull(sii.resto_discount_by, '') != ''
			and sii.discount_percentage > 0 and si.company = %(company)s
			and si.posting_date between %(from_date)s and %(to_date)s
		order by si.posting_date, si.name, sii.idx
		""",
		filters,
		as_dict=True,
	)
	costs = cost_by_invoice_row(filters) if data else {}
	for d in data:
		d.cost = flt(costs.get(d.pop("row_name")))
	columns = [
		{"fieldname": "date", "label": _("Date"), "fieldtype": "Date", "width": 100},
		link("sales_invoice", _("Sales Invoice"), "Sales Invoice"),
		link("resto_order", _("Order"), "Resto Order"),
		link("resto_table", _("Table", context="Resto"), "Resto Table", 80),
		link("item_code", _("Item"), "Item"),
		{"fieldname": "description", "label": _("Description"), "fieldtype": "Data", "width": 200},
		{"fieldname": "qty", "label": _("Qty"), "fieldtype": "Float", "width": 70},
		{"fieldname": "value", "label": _("Value at Price"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "discount_percentage", "label": _("Discount %"), "fieldtype": "Percent", "width": 90},
		{"fieldname": "discount", "label": _("Discount"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "cost", "label": _("Value at Cost"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "reason", "label": _("Discount Reason"), "fieldtype": "Data", "width": 180},
		link("approved_by", _("Given or Approved By"), "User"),
		link("cashier", _("Cashier"), "User"),
	]
	summary = [
		{"label": _("Discounted Lines"), "value": len(data), "datatype": "Int"},
		{"label": _("Total Discount"), "value": sum(flt(d.discount) for d in data), "datatype": "Currency", "indicator": "Orange"},
		{"label": _("Given Free (Value at Cost)"), "value": sum(flt(d.cost) for d in data if flt(d.discount_percentage) >= 100), "datatype": "Currency", "indicator": "Red"},
	]
	return columns, data, None, None, summary


def delivery_fees(filters):
	"""Delivery fees other than the area's or the default one (D-365): changed or waived, by whom."""
	data = frappe.db.sql(
		"""
		select date(o.opened_at) as date, o.name as resto_order, o.customer_name, o.delivery_zone,
			o.usual_delivery_fee as usual, o.delivery_fee as fee, o.usual_delivery_fee - o.delivery_fee as less_by,
			o.delivery_fee_by as changed_by, o.status as order_status
		from `tabResto Order` o
		where o.company = %(company)s and o.order_type = 'Delivery' and ifnull(o.delivery_fee_by, '') != ''
			and o.status not in ('Cancelled', 'Merged') and date(o.opened_at) between %(from_date)s and %(to_date)s
		order by o.opened_at
		""",
		filters,
		as_dict=True,
	)
	for d in data:
		d.change = _("Waived") if not flt(d.fee) else _("Changed")
	columns = [
		{"fieldname": "date", "label": _("Date"), "fieldtype": "Date", "width": 100},
		link("resto_order", _("Order"), "Resto Order"),
		{"fieldname": "customer_name", "label": _("Customer"), "fieldtype": "Data", "width": 150},
		{"fieldname": "delivery_zone", "label": _("Delivery Area"), "fieldtype": "Data", "width": 140},
		{"fieldname": "usual", "label": _("Usual Delivery Fee"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "fee", "label": _("Delivery Fee"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "less_by", "label": _("Less by"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "change", "label": _("Change", context="Resto Delivery"), "fieldtype": "Data", "width": 90},
		link("changed_by", _("Changed By"), "User"),
		{"fieldname": "order_status", "label": _("Order Status"), "fieldtype": "Data", "width": 100},
	]
	summary = [
		{"label": _("Delivery Fees Changed"), "value": len(data), "datatype": "Int"},
		{"label": _("Waived"), "value": sum(1 for d in data if not flt(d.fee)), "datatype": "Int"},
		{"label": _("Less than the areas' fees"), "value": sum(flt(d.less_by) for d in data), "datatype": "Currency", "indicator": "Orange"},
	]
	return columns, data, None, None, summary


def open_prices(filters):
	"""Dishes whose price the cashier typed (D-366), with who typed it and what for."""
	data = frappe.db.sql(
		"""
		select date(o.opened_at) as date, o.name as resto_order, oi.item_code, oi.item_name, oi.notes, oi.qty,
			oi.rate, oi.amount, oi.open_price_by as typed_by, o.status as order_status
		from `tabResto Order Item` oi join `tabResto Order` o on o.name = oi.parent
		where o.company = %(company)s and ifnull(oi.open_price_by, '') != '' and oi.kitchen_status != 'Void'
			and o.status not in ('Cancelled', 'Merged') and date(o.opened_at) between %(from_date)s and %(to_date)s
		order by o.opened_at, oi.idx
		""",
		filters,
		as_dict=True,
	)
	columns = [
		{"fieldname": "date", "label": _("Date"), "fieldtype": "Date", "width": 100},
		link("resto_order", _("Order"), "Resto Order"),
		link("item_code", _("Item"), "Item"),
		{"fieldname": "item_name", "label": _("Item Name"), "fieldtype": "Data", "width": 150},
		{"fieldname": "notes", "label": _("Kitchen Note"), "fieldtype": "Data", "width": 180},
		{"fieldname": "qty", "label": _("Qty"), "fieldtype": "Float", "width": 70},
		{"fieldname": "rate", "label": _("Price Typed"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "amount", "label": _("Amount"), "fieldtype": "Currency", "width": 110},
		link("typed_by", _("Price Typed By"), "User"),
		{"fieldname": "order_status", "label": _("Order Status"), "fieldtype": "Data", "width": 100},
	]
	summary = [
		{"label": _("Dishes with an Open Price"), "value": sum(flt(d.qty) for d in data), "datatype": "Float"},
		{"label": _("Amount"), "value": sum(flt(d.amount) for d in data), "datatype": "Currency"},
	]
	return columns, data, None, None, summary


def free_extras(filters):
	"""Extra portions given free (D-253): billed at no price with the stock issued, so their value
	at the extra price is income given away and their cost is food given away."""
	data = frappe.db.sql(
		"""
		select si.name as sales_invoice, si.posting_date as date, si.resto_order, si.resto_table,
			sii.name as row_name, sii.item_code, sii.description, sii.qty, sii.resto_free_value as value,
			sii.resto_free_by as given_by, si.owner as cashier
		from `tabSales Invoice Item` sii join `tabSales Invoice` si on si.name = sii.parent
		where si.docstatus = 1 and si.is_return = 0 and sii.resto_free_extra = 1 and si.company = %(company)s
			and si.posting_date between %(from_date)s and %(to_date)s
		order by si.posting_date, si.name, sii.idx
		""",
		filters,
		as_dict=True,
	)
	costs = cost_by_invoice_row(filters) if data else {}
	for d in data:
		d.cost = flt(costs.get(d.pop("row_name")))
	columns = [
		{"fieldname": "date", "label": _("Date"), "fieldtype": "Date", "width": 100},
		link("sales_invoice", _("Sales Invoice"), "Sales Invoice"),
		link("resto_order", _("Order"), "Resto Order"),
		link("resto_table", _("Table", context="Resto"), "Resto Table", 80),
		link("item_code", _("Item"), "Item"),
		{"fieldname": "description", "label": _("Description"), "fieldtype": "Data", "width": 200},
		{"fieldname": "qty", "label": _("Qty"), "fieldtype": "Float", "width": 70},
		{"fieldname": "value", "label": _("Value at Price"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "cost", "label": _("Value at Cost"), "fieldtype": "Currency", "width": 110},
		link("given_by", _("Given By"), "User"),
		link("cashier", _("Cashier"), "User"),
	]
	summary = [
		{"label": _("Free Extra Lines"), "value": len(data), "datatype": "Int"},
		{"label": _("Value at Price"), "value": sum(flt(d.value) for d in data), "datatype": "Currency", "indicator": "Orange"},
		{"label": _("Value at Cost"), "value": sum(flt(d.cost) for d in data), "datatype": "Currency", "indicator": "Red"},
	]
	return columns, data, None, None, summary


def cancelled_orders(filters):
	data = frappe.db.sql(
		"""
		select o.name as resto_order, date(o.opened_at) as date, o.order_type, o.resto_table, o.net_total,
			coalesce(nullif(trim(o.cancel_reason), ''), '—') as cancel_reason, o.waiter, o.modified_by as cancelled_by,
			o.modified as cancelled_on,
			(select count(*) from `tabResto Order Item` oi where oi.parent = o.name and ifnull(oi.station, '') != '') as sent_lines
		from `tabResto Order` o
		where o.status = 'Cancelled' and o.company = %(company)s
			and date(o.opened_at) between %(from_date)s and %(to_date)s
		order by o.opened_at
		""",
		filters,
		as_dict=True,
	)
	columns = [
		{"fieldname": "date", "label": _("Date"), "fieldtype": "Date", "width": 100},
		link("resto_order", _("Order"), "Resto Order"),
		{"fieldname": "order_type", "label": _("Order Type"), "fieldtype": "Data", "width": 100},
		link("resto_table", _("Table", context="Resto"), "Resto Table", 80),
		{"fieldname": "sent_lines", "label": _("Lines Sent to Kitchen"), "fieldtype": "Int", "width": 120},
		{"fieldname": "cancel_reason", "label": _("Cancel Reason"), "fieldtype": "Data", "width": 200},
		link("waiter", _("Waiter"), "User"),
		link("cancelled_by", _("Cancelled By"), "User"),
		{"fieldname": "cancelled_on", "label": _("Cancelled On"), "fieldtype": "Datetime", "width": 150},
	]
	return columns, data


def cancelled_invoices(filters):
	data = frappe.db.sql(
		"""
		select si.name as sales_invoice, si.posting_date as date, si.resto_order, si.base_grand_total as grand_total,
			si.owner as cashier, si.modified_by as cancelled_by, si.modified as cancelled_on
		from `tabSales Invoice` si
		where si.docstatus = 2 and si.company = %(company)s
			and si.posting_date between %(from_date)s and %(to_date)s
		order by si.posting_date
		""",
		filters,
		as_dict=True,
	)
	columns = [
		{"fieldname": "date", "label": _("Date"), "fieldtype": "Date", "width": 100},
		link("sales_invoice", _("Sales Invoice"), "Sales Invoice"),
		link("resto_order", _("Order"), "Resto Order"),
		{"fieldname": "grand_total", "label": _("Grand Total"), "fieldtype": "Currency", "width": 120},
		link("cashier", _("Cashier"), "User"),
		link("cancelled_by", _("Cancelled By"), "User"),
		{"fieldname": "cancelled_on", "label": _("Cancelled On"), "fieldtype": "Datetime", "width": 150},
	]
	summary = [
		{"label": _("Cancelled Invoices"), "value": len(data), "datatype": "Int"},
		{"label": _("Cancelled Amount"), "value": sum(flt(d.grand_total) for d in data), "datatype": "Currency", "indicator": "Red"},
	]
	return columns, data, None, None, summary
