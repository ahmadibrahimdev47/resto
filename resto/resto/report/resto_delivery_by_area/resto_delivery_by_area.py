"""«التوصيل حسب المنطقة» (D-365): the paid delivery orders of each area, their sales without the fee, the
fees charged, and what fees changed or waived came to less than the area's own."""

import frappe
from frappe import _
from frappe.utils import cint, flt

from resto.resto.report_utils import prepare_filters


def execute(filters=None):
	filters = prepare_filters(filters)
	data = frappe.db.sql(
		"""
		select ifnull(nullif(o.delivery_zone, ''), '') as zone, count(*) as orders,
			sum(o.net_total - ifnull(o.discount_amount, 0)) as sales,
			sum(o.delivery_fee) as fees,
			sum(if(ifnull(o.delivery_fee_by, '') != '', 1, 0)) as changed,
			sum(if(ifnull(o.delivery_fee_by, '') != '', o.usual_delivery_fee - o.delivery_fee, 0)) as less_by
		from `tabResto Order` o
		where o.company = %(company)s and o.order_type = 'Delivery' and o.status = 'Paid'
			and date(o.opened_at) between %(from_date)s and %(to_date)s
		group by zone order by orders desc, zone
		""",
		filters,
		as_dict=True,
	)
	total = sum(cint(d.orders) for d in data)
	for d in data:
		d.zone = d.zone or _("No area")
		d.share = flt(d.orders) / total * 100
		d.average = flt(d.sales) / d.orders
	columns = [
		{"fieldname": "zone", "label": _("Delivery Area"), "fieldtype": "Data", "width": 180},
		{"fieldname": "orders", "label": _("Orders", context="Resto Daily Reports"), "fieldtype": "Int", "width": 90},
		{"fieldname": "share", "label": _("% of Orders", context="Resto Delivery"), "fieldtype": "Percent", "width": 100},
		{"fieldname": "sales", "label": _("Sales without the Fee"), "fieldtype": "Currency", "width": 140},
		{"fieldname": "average", "label": _("Average Order", context="Resto Delivery"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "fees", "label": _("Delivery Fees"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "changed", "label": _("Delivery Fees Changed"), "fieldtype": "Int", "width": 130},
		{"fieldname": "less_by", "label": _("Less than the areas' fees"), "fieldtype": "Currency", "width": 150},
	]
	summary = [
		{"label": _("Delivery Orders"), "value": total, "datatype": "Int"},
		{"label": _("Delivery Fees"), "value": sum(flt(d.fees) for d in data), "datatype": "Currency", "indicator": "Green"},
		{"label": _("Less than the areas' fees"), "value": sum(flt(d.less_by) for d in data), "datatype": "Currency", "indicator": "Orange"},
	]
	return columns, data, None, None, summary
