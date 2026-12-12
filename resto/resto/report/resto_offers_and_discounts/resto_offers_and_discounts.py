"""«العروض والخصومات» (D-372): what each offer, combo and coupon brought in and what it gave away,
beside the discounts given by hand.

Two views of the submitted bills of a period (returns taken off): a row per offer, or a row per bill it
was on. The discounts add up to the daily sales report's. What is left after cost is the dishes' net
sales less their real cost from the stock ledger: for a coupon or an order discount, the whole bill's;
for a gift («buy 2 get 1»), the dishes bought to earn it too, on whichever bill of the order they are.
Loyalty points are a way of paying, not a discount: they are in the figures on top only.
"""

import math

import frappe
from frappe import _
from frappe.utils import cint, flt

from resto.resto.report.resto_daily_sales.resto_daily_sales import ORDER_KEY, total_row
from resto.resto.report_utils import cost_by_invoice_row, invoice_condition, prepare_filters

HAND_ITEM = "Item Discounts by Hand"
HAND_ORDER = "Order Discounts by Hand"
GIFT = "Buy and Get"


def execute(filters=None):
	filters = prepare_filters(filters)
	entries = [e for e in _entries(filters) if not filters.get("offer") or e.offer == filters.offer]
	if filters.get("view") == "Bills":
		return _bill_columns(), _by_bill(entries), None, None, _summary(filters, entries)
	data = _by_offer(entries)
	shown = [d for d in data if flt(d["discount"]) > 0][:10]
	chart = {
		"data": {"labels": [d["label"] for d in shown], "datasets": [{"name": _("Discount Given"), "values": [d["discount"] for d in shown]}]},
		"type": "bar",
	}
	if data:
		data.append(total_row(data, "label", ("qty", "net_sales", "discount", "cost", "left")))
	return _offer_columns(), data, None, chart if shown else None, _summary(filters, entries)


def _entries(filters):
	"""One per bill and per offer on it (or kind of discount by hand): its dishes, net sales, discount and
	cost."""
	bills = {
		b.name: b
		for b in frappe.db.sql(
			f"""select si.name, si.posting_date, si.posting_time, si.is_return, si.customer_name, si.owner,
				{ORDER_KEY} as order_key, coalesce(si.resto_coupon, orig.resto_coupon) as coupon,
				si.base_net_total as net_sales, si.base_discount_amount as discount
			from `tabSales Invoice` si
			left join `tabSales Invoice` orig on si.is_return = 1 and orig.name = si.return_against
			where {invoice_condition()} and (si.base_discount_amount != 0 or exists (
				select 1 from `tabSales Invoice Item` d where d.parent = si.name
					and (d.discount_percentage > 0 or ifnull(d.resto_offer, '') != '' or ifnull(d.resto_set_offer, '') != '')))
			order by si.posting_date, si.posting_time, si.name""",
			filters,
			as_dict=True,
		)
	}
	if not bills:
		return []
	cost = cost_by_invoice_row(filters)
	offers = {o.name: o for o in frappe.get_all("Resto Offer", fields=["name", "offer_type", "buy_qty", "get_qty"])}
	types = {name: o.offer_type for name, o in offers.items()}
	gifts, bought = {}, {}  # (order, offer) -> gifts given; the rows bought for them
	out, bill_cost = {}, {}

	def entry(bill, offer, kind):
		key = (bill.name, offer, kind)
		if key not in out:
			out[key] = frappe._dict(bill=bill, offer=offer, kind=kind, qty=0, net_sales=0, discount=0, cost=0, notes=[])
		return out[key]

	rows = frappe.db.sql(
		"""select sii.name, sii.parent, sii.item_name, sii.stock_qty as qty, sii.base_net_amount as net_sales,
			if(sii.discount_percentage > 0, sii.qty * sii.price_list_rate - sii.amount, 0) * si.conversion_rate as discount,
			sii.discount_percentage, sii.resto_offer, sii.resto_set_offer, sii.resto_discount_reason
		from `tabSales Invoice Item` sii join `tabSales Invoice` si on si.name = sii.parent
		where sii.parent in %s order by sii.parent, sii.idx""",
		[tuple(bills)],
		as_dict=True,
	)
	for r in rows:
		c = flt(cost.get(r.name))
		bill_cost[r.parent] = flt(bill_cost.get(r.parent)) + c
		if r.resto_offer and types.get(r.resto_offer) == GIFT:
			key = (bills[r.parent].order_key, r.resto_offer)
			gifts[key] = flt(gifts.get(key)) + abs(flt(r.qty))
		elif r.resto_set_offer and types.get(r.resto_set_offer) == GIFT:
			bought.setdefault((bills[r.parent].order_key, r.resto_set_offer), []).append((r, c))
		if not r.resto_offer and flt(r.discount_percentage) <= 0:
			continue
		e = entry(bills[r.parent], r.resto_offer or None, types.get(r.resto_offer) if r.resto_offer else HAND_ITEM)
		e.qty += flt(r.qty)
		e.net_sales += flt(r.net_sales)
		e.discount += flt(r.discount)
		e.cost += c
		note = r.item_name if r.resto_offer else " · ".join(filter(None, [r.item_name, r.resto_discount_reason]))
		if note not in e.notes:
			e.notes.append(note)
	# The dearest dishes are the ones the gift was earned with, as the offer is worked out; what was
	# ordered beyond its sets is an ordinary sale.
	for key, given in gifts.items():
		offer = offers[key[1]]
		need = math.ceil(given / max(cint(offer.get_qty), 1) - 1e-6) * cint(offer.buy_qty)
		for r, c in sorted(bought.get(key, []), key=lambda x: -flt(x[0].net_sales) / (flt(x[0].qty) or 1)):
			have = abs(flt(r.qty))
			part = min(have, need) / have if have else 0
			if part <= 0:
				continue
			need -= have * part
			e = entry(bills[r.parent], offer.name, GIFT)
			e.qty += flt(r.qty) * part
			e.net_sales += flt(r.net_sales) * part
			e.cost += c * part
			if r.item_name not in e.notes:
				e.notes.append(r.item_name)
	for b in bills.values():
		if not flt(b.discount):
			continue
		e = entry(b, b.coupon or None, "Coupon" if b.coupon else HAND_ORDER)
		e.net_sales = flt(b.net_sales)
		e.discount = flt(b.discount)
		e.cost = flt(bill_cost.get(b.name))
	return list(out.values())


def _by_offer(entries):
	groups = {}
	for e in entries:
		g = groups.setdefault(
			(e.offer, e.kind), frappe._dict(orders=set(), qty=0, net_sales=0, discount=0, cost=0)
		)
		if not cint(e.bill.is_return):
			g.orders.add(e.bill.order_key)
		for f in ("qty", "net_sales", "discount", "cost"):
			g[f] += flt(e[f])
	data = []
	for (offer, kind), g in sorted(groups.items(), key=lambda x: (not x[0][0], -x[1].discount, x[0][0] or x[0][1])):
		before = g.net_sales + g.discount
		data.append(
			{
				"label": offer or _(kind),
				"offer": offer,
				"kind": _(kind) if offer and kind else _("By Hand"),
				"orders": len(g.orders),
				"qty": g.qty,
				"net_sales": g.net_sales,
				"discount": g.discount,
				"discount_share": g.discount / before * 100 if before > 0 else 0,
				"cost": g.cost,
				"left": g.net_sales - g.cost,
				"left_share": (g.net_sales - g.cost) / g.net_sales * 100 if g.net_sales > 0 else 0,
			}
		)
	return data


def _by_bill(entries):
	data = []
	for e in entries:
		b = e.bill
		data.append(
			{
				"posting_date": b.posting_date,
				"sales_invoice": b.name,
				"customer_name": b.customer_name,
				"label": e.offer or _(e.kind),
				"offer": e.offer,
				"kind": _(e.kind) if e.offer and e.kind else _("By Hand"),
				"is_return": cint(b.is_return),
				"notes": "، ".join(e.notes),
				"qty": e.qty,
				"net_sales": e.net_sales,
				"discount": e.discount,
				"cashier": frappe.utils.get_fullname(b.owner),
			}
		)
	return data


def _summary(filters, entries):
	def given(test):
		return sum(flt(e.discount) for e in entries if test(e))

	out = [
		{"label": _("Discount Given"), "value": given(lambda e: True), "datatype": "Currency", "indicator": "Red"},
		{"label": _("By Offers and Combos"), "value": given(lambda e: e.offer and e.kind != "Coupon"), "datatype": "Currency"},
		{"label": _("By Coupons"), "value": given(lambda e: e.offer and e.kind == "Coupon"), "datatype": "Currency"},
		{"label": _("By Hand"), "value": given(lambda e: not e.offer), "datatype": "Currency", "indicator": "Orange"},
	]
	if filters.get("offer"):
		return out
	total = flt(frappe.db.sql(f"select sum(si.base_net_total) from `tabSales Invoice` si where {invoice_condition()}", filters)[0][0])
	discount = out[0]["value"]
	out.append(
		{
			"label": _("Discount % of Sales"),
			"value": discount / (total + discount) * 100 if total + discount > 0 else 0,
			"datatype": "Percent",
		}
	)
	points = flt(
		frappe.db.sql(
			f"""select sum(si.loyalty_amount) from `tabSales Invoice` si
			where {invoice_condition()} and si.redeem_loyalty_points = 1""",
			filters,
		)[0][0]
	)
	if points:
		out.append({"label": _("Paid with Loyalty Points"), "value": points, "datatype": "Currency", "indicator": "Blue"})
	return out


def _offer_columns():
	return [
		{"fieldname": "label", "label": _("Offer"), "fieldtype": "Data", "width": 230},
		{"fieldname": "kind", "label": _("Offer Type"), "fieldtype": "Data", "width": 150},
		{"fieldname": "orders", "label": _("Orders", context="Resto Daily Reports"), "fieldtype": "Int", "width": 80},
		{"fieldname": "qty", "label": _("Dishes"), "fieldtype": "Float", "width": 80},
		{"fieldname": "net_sales", "label": _("Net Sales"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "discount", "label": _("Discount Given"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "discount_share", "label": _("Discount %"), "fieldtype": "Percent", "width": 90},
		{"fieldname": "cost", "label": _("Cost"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "left", "label": _("Left After Cost"), "fieldtype": "Currency", "width": 130},
		{"fieldname": "left_share", "label": _("Left %"), "fieldtype": "Percent", "width": 90},
	]


def _bill_columns():
	return [
		{"fieldname": "posting_date", "label": _("Date"), "fieldtype": "Date", "width": 100},
		{"fieldname": "sales_invoice", "label": _("Invoice"), "fieldtype": "Link", "options": "Sales Invoice", "width": 170},
		{"fieldname": "label", "label": _("Offer"), "fieldtype": "Data", "width": 200},
		{"fieldname": "kind", "label": _("Offer Type"), "fieldtype": "Data", "width": 140},
		{"fieldname": "notes", "label": _("Dishes"), "fieldtype": "Data", "width": 240},
		{"fieldname": "qty", "label": _("Qty"), "fieldtype": "Float", "width": 70},
		{"fieldname": "net_sales", "label": _("Net Sales"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "discount", "label": _("Discount Given"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "customer_name", "label": _("Customer"), "fieldtype": "Data", "width": 150},
		{"fieldname": "cashier", "label": _("Cashier"), "fieldtype": "Data", "width": 130},
	]
