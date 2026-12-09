"""«العملاء المتكررون» (D-323): how many customers came back. For each business day, week, month or
shift: the customers billed, the new ones (their first bill ever fell in it), the returning ones,
and the share that came back. The walk-in customer and returns are left out (customers.py)."""

from frappe import _
from frappe.utils import flt, formatdate, getdate

from resto.resto.customers import GROUPS, bills, first_bills, period_key
from resto.resto.report_utils import prepare_filters, shift_labels


def execute(filters=None):
	filters = prepare_filters(filters)
	group = filters.get("group_by") if filters.get("group_by") in GROUPS else "Day"
	rows = [r for r in bills(filters.company, filters.from_date, filters.to_date) if not r.is_return]
	first = first_bills(filters.company, {r.customer for r in rows})

	periods = {}
	for r in rows:
		key = period_key(r, group)
		p = periods.setdefault(key, {"key": key, "start": r.sold_at, "day": getdate(r.bday), "customers": set(), "bills": 0})
		p["customers"].add(r.customer)
		p["bills"] += 1
	labels = shift_labels([k for k in periods if isinstance(k, str)]) if group == "Shift" else {}

	data = []
	for p in sorted(periods.values(), key=lambda p: p["start"]):
		new = {c for c in p["customers"] if c in first and period_key(first[c], group) == p["key"]}
		count = len(p["customers"])
		data.append(
			{
				"period": _label(p, group, labels),
				"from": p["day"] if group == "Shift" else p["key"],
				"customers": count,
				"new": len(new),
				"returning": count - len(new),
				"returning_percent": flt(100 * (count - len(new)) / count, 1) if count else 0,
				"bills": p["bills"],
			}
		)

	columns = [
		{"fieldname": "period", "label": _(group, context="Resto"), "fieldtype": "Data", "width": 190},
		{"fieldname": "from", "label": _("From"), "fieldtype": "Date", "width": 100, "hidden": int(group == "Day")},
		{"fieldname": "customers", "label": _("Customers"), "fieldtype": "Int", "width": 100},
		{"fieldname": "new", "label": _("New Customers"), "fieldtype": "Int", "width": 110},
		{"fieldname": "returning", "label": _("Returning Customers"), "fieldtype": "Int", "width": 120},
		{"fieldname": "returning_percent", "label": _("Returning %"), "fieldtype": "Percent", "width": 110},
		{"fieldname": "bills", "label": _("Bills"), "fieldtype": "Int", "width": 80},
	]

	# The whole range: a customer counts once, new when their first bill ever is in it.
	everyone = {r.customer for r in rows}
	new_in_range = {c for c in everyone if c in first and getdate(filters.from_date) <= getdate(first[c].bday) <= getdate(filters.to_date)}
	returning = len(everyone) - len(new_in_range)
	summary = [
		{"label": _("Customers"), "value": len(everyone), "datatype": "Int"},
		{"label": _("New Customers"), "value": len(new_in_range), "datatype": "Int", "indicator": "Green"},
		{"label": _("Returning Customers"), "value": returning, "datatype": "Int", "indicator": "Blue"},
		{
			"label": _("Returning %"),
			"value": flt(100 * returning / len(everyone), 1) if everyone else 0,
			"datatype": "Percent",
			"indicator": "Blue",
		},
	]
	chart = {
		"data": {
			"labels": [d["period"] for d in data],
			"datasets": [
				{"name": _("New Customers"), "values": [d["new"] for d in data]},
				{"name": _("Returning Customers"), "values": [d["returning"] for d in data]},
			],
		},
		"type": "bar",
		"barOptions": {"stacked": 1},
		"colors": ["#48bb78", "#4299e1"],
	}
	return columns, data, None, chart, summary


def _label(p, group, labels):
	key = p["key"]
	if group == "Shift":
		return labels.get(key) or _("No Shift") + " – " + formatdate(p["day"], "dd-MM")
	if group == "Month":
		return formatdate(key, "MM-yyyy")
	if group == "Week":
		return _("Week of {0}").format(formatdate(key, "dd-MM"))
	return f"{_(key.strftime('%A'))} {formatdate(key, 'dd-MM')}"
