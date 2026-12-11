"""«التقارير» (D-306): every restaurant report in one page, grouped by what it is about, each with
the one question it answers. A user sees only the reports they may open."""

import frappe
from frappe import _
from frappe.utils import add_days, nowdate

# (group, [(report, the question it answers)]), in the order the page shows them.
GROUPS = (
	(
		"Sales",
		(
			("Resto Daily Sales", "How much did I sell each day, and how was it paid?"),
			("Resto Orders Register", "Which orders were served, and how was each one paid?"),
			("Resto Shifts Register", "How did each shift and each cashier do, and was the drawer right?"),
			("Resto Sales Analysis", "Which dishes, hours and order types bring in the sales?"),
			("Resto Menu Engineering", "Which dishes sell well and earn well, and which need a rethink?"),
			("Resto Demand Patterns", "Which dishes sell on which days and at which hours?"),
			("Resto Table Analysis", "How busy are the tables, and how long do guests stay?"),
			("Resto Kitchen Times", "How long does the kitchen take to get the orders out?"),
			("Resto Voids and Discounts", "What was voided, discounted or given free, and by whom?"),
		),
	),
	(
		# D-323: managers only (the reports' roles), the base for loyalty later.
		"Who Are Our Customers?",
		(
			("Resto Returning Customers", "How many customers came back, day by day?"),
			("Resto Customer Insights", "Who are our customers: visits, what they paid, first and last visit?"),
		),
	),
	(
		"Money",
		(("Resto Main Accounts", "How much is in the safe and the banks, and what do I owe and am owed?"),),
	),
	(
		"Purchases",
		(
			("Resto Daily Purchases", "What did I buy each day, from whom, and for how much?"),
			("Resto Purchase Price Changes", "Which purchase prices went up, and which recipes do they hit?"),
			("Accounts Payable Summary", "How much do I owe each supplier?"),
		),
	),
	(
		"Stock",
		(
			("Resto Current Stock", "What does each store hold now, and what is short?"),
			("Resto Prep Forecast", "How much should the kitchen prepare for the coming day?"),
			("Resto Waste Analysis", "What was wasted, and what did it cost?"),
			("Resto Negative Prepared Stock", "Which prepared items were sold beyond what was prepared?"),
			("Stock Projected Qty", "How much stock will be left after what is ordered and reserved?"),
			("Itemwise Recommended Reorder Level", "What reorder level suits each item, from what it uses?"),
		),
	),
	(
		"Profit and Cost",
		(
			("Resto Daily Profit and Loss", "Did the restaurant make a profit, and on which days?"),
			("Resto Food Cost", "What did the food cost against what it sold for?"),
			("Resto Kitchen vs Invoices", "Was everything the kitchen made billed?"),
			("Resto Offline Orders", "Was everything printed with no connection saved and billed?"),
			("Resto Offers and Discounts", "What did each offer and coupon sell, give away and leave?"),
			("Resto Delivery by Area", "Which areas order delivery, and what fees do they bring?"),
			("Resto Worker Salaries", "What was each worker paid, month by month?"),
			("Resto Open Staff Advances", "Which workers still owe part of an advance?"),
		),
	),
)

CONTEXT = "Resto Reports Hub"

# ERPNext reports under the names the restaurant sidebar gives them.
TITLES = {"Accounts Payable Summary": "Supplier Dues", "Itemwise Recommended Reorder Level": "Suggested Reorder Level"}

# More words the search finds a report by (D-346): the cashier's words for what it shows.
KEYWORDS = {
	"Resto Daily Sales": "drawer cash payment methods",
	"Resto Shifts Register": "drawer cash shift difference",
	"Resto Main Accounts": "drawer safe bank cash",
	"Accounts Payable Summary": "supplier dues owed",
	"Resto Returning Customers": "customers regulars new loyalty",
	"Resto Customer Insights": "customers phone visits spending",
	"Resto Offers and Discounts": "offers coupons combos discounts points",
}


def _defaults(name):
	"""Filters a report needs to open at all (D-347): ERPNext's reorder level wants a period and an
	item group (it has no company filter); the root group takes every item."""
	if name == "Itemwise Recommended Reorder Level":
		from frappe.utils.nestedset import get_root_of

		return {"item_group": get_root_of("Item Group"), "from_date": add_days(nowdate(), -30), "to_date": nowdate()}
	return None


@frappe.whitelist()
def get_reports():
	groups = []
	for group, reports in GROUPS:
		rows = []
		for name, question in reports:
			if not frappe.db.exists("Report", name):
				continue
			report = frappe.get_doc("Report", name)
			if report.disabled or not report.is_permitted():
				continue
			row = {"report": name, "title": _(TITLES.get(name, name)), "question": _(question, context=CONTEXT)}
			if name in KEYWORDS:
				row["keywords"] = _(KEYWORDS[name], context=CONTEXT)
			if filters := _defaults(name):
				row["filters"] = filters
			rows.append(row)
		if rows:
			groups.append({"group": _(group, context=CONTEXT), "reports": rows})
	return groups
