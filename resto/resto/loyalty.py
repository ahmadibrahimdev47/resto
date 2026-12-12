"""Loyalty points (D-371), on ERPNext's own Loyalty Program: it keeps the points, posts what is paid with
them to the program's expense account, and takes them back when a bill is cancelled.

Resto only says which bills take part and takes the points at the payment. A bill earns for its
customer (D-322) when they are one of the customer list, never the walk-in customer. Points are a way
of paying, not a discount: the sale stays whole, the drawer expects that much less, and the shift and
the reports show them apart. Every use is logged, and may need a manager's approval.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, nowdate

from resto.resto import approval
from resto.resto.utils import MANAGER, get_settings, require_role

# Beside the payment methods in the reports and the invoice list.
LABEL = "Loyalty Points"


def enabled(settings=None):
	settings = settings or get_settings()
	return bool(cint(settings.get("loyalty_points")) and settings.get("loyalty_program"))


def program_of(customer, company, settings=None):
	"""The customer's own program, else Resto Settings'; None when points are off or it is not theirs to
	use here. One that has ended is still returned: its points can be used, and ERPNext gives no more."""
	settings = settings or get_settings()
	if not customer or not enabled(settings):
		return None
	name = frappe.db.get_value("Customer", customer, "loyalty_program") or settings.loyalty_program
	program = frappe.db.get_value(
		"Loyalty Program",
		name,
		["name", "company", "from_date", "to_date", "conversion_factor", "expense_account", "cost_center"],
		as_dict=True,
	)
	if not program or program.company != company or getdate(program.from_date) > getdate():
		return None
	return program


def _details(customer, program, company, bill_total=0):
	from erpnext.accounts.doctype.loyalty_program.loyalty_program import get_loyalty_program_details_with_points

	return get_loyalty_program_details_with_points(
		customer, program.name, company=company, current_transaction_amount=flt(bill_total), silent=True
	)


def most(points, value, total):
	"""The points that can pay a bill of this total: never more than it, as ERPNext refuses that."""
	if flt(value) <= 0 or flt(total) <= 0:
		return 0
	n = max(min(cint(points), int(flt(total) / flt(value) + 1e-6)), 0)
	while n and flt(n * flt(value)) > flt(total):
		n -= 1
	return n


def offer(si, customer, payable, settings=None):
	"""What the payment card shows of the customer's points, or None. customer: the bill's, when they
	are one of the customer list."""
	settings = settings or get_settings()
	program = program_of(customer, si.company, settings)
	if not program:
		return None
	d = _details(customer, program, si.company, si.grand_total)
	points = max(cint(d.loyalty_points), 0)
	ended = program.to_date and getdate(program.to_date) < getdate()
	can = program.expense_account and points >= cint(settings.get("loyalty_min_points"))
	return {
		"points": points,
		"value": flt(program.conversion_factor),
		"tier": d.tier_name if d.loyalty_program_type == "Multiple Tier Program" else None,
		"min_points": cint(settings.get("loyalty_min_points")),
		"most": most(points, program.conversion_factor, payable) if can else 0,
		# This bill's amount that earns one point; 0: it earns none.
		"spend_per_point": 0 if ended else (flt(d.collection_factor) or 1.0),
		"needs_approval": bool(cint(settings.get("loyalty_approval"))) and approval.pin_needed(),
	}


def value_of(order, customer, points):
	"""The money these points are worth to this customer on this order."""
	program = program_of(customer, order.company) if cint(points) > 0 else None
	return flt(cint(points) * flt(program.conversion_factor)) if program else 0


def put(si, order, customer, points=0, approver=None, pin=None):
	"""On a bill about to be paid (not saved yet): its customer's program, so ERPNext gives its points,
	and the points used on it. customer: the bill's, when they are one of the customer list."""
	settings = get_settings()
	points = cint(points)
	program = program_of(customer, si.company, settings)
	# Never a program that came from elsewhere (the walk-in customer's, or with points off).
	si.loyalty_program = si.flags.resto_loyalty_program = program.name if program else None
	if not points:
		return
	if points < 0 or not program:
		frappe.throw(_("This bill's customer has no loyalty points to use"))
	if not program.expense_account:
		frappe.throw(_("Set the Expense Account of the Loyalty Program {0} first").format(frappe.bold(program.name)))
	least = cint(settings.get("loyalty_min_points"))
	# Locked: two bills paid at once never use the same points.
	frappe.db.sql("select name from `tabCustomer` where name = %s for update", customer)
	held = cint(
		frappe.db.sql(
			"""select sum(loyalty_points) from `tabLoyalty Point Entry`
			where customer = %s and loyalty_program = %s and company = %s and posting_date <= %s and expiry_date >= %s
			lock in share mode""",
			(customer, program.name, si.company, nowdate(), nowdate()),
		)[0][0]
	)
	if held < least:
		frappe.throw(_("Points are used from {0} up: this customer has {1}").format(least, held))
	from resto.resto.billing import payable_amount

	can = most(held, program.conversion_factor, payable_amount(si))
	if points > can:
		frappe.throw(_("At most {0} points can be used on this bill").format(can))

	amount = flt(points * flt(program.conversion_factor))
	name = frappe.db.get_value("Customer", customer, "customer_name") or customer
	details = _("{0} points of {1}").format(points, name)
	if cint(settings.get("loyalty_approval")):
		approval.approve("loyalty", order.name, amount, approver, pin, details)
	else:
		approval.record("loyalty", order.name, amount, details)
	si.redeem_loyalty_points = 1
	si.loyalty_points = points
	si.loyalty_amount = amount
	si.loyalty_redemption_account = program.expense_account
	si.loyalty_redemption_cost_center = program.cost_center or si.cost_center


def keep_program(doc, method=None):
	"""Sales Invoice before validate: ERPNext fetches the program from the customer on every save, over
	what was set (D-375). A floor bill keeps the one put() chose, none included: the first bill earns,
	and with points off none does. A return of one has none, so on_return() takes the points back."""
	if cint(doc.is_return):
		if doc.return_against and frappe.db.get_value("Sales Invoice", doc.return_against, "resto_order"):
			doc.loyalty_program = None
	elif doc.get("resto_order"):
		if "resto_loyalty_program" in doc.flags:
			doc.loyalty_program = doc.flags.resto_loyalty_program
		else:  # saved again later: as it was
			doc.loyalty_program = None if doc.is_new() else frappe.db.get_value("Sales Invoice", doc.name, "loyalty_program")


def enroll(si):
	"""The customer's first bill with points: the program is theirs from then on, as on the desk."""
	if si.loyalty_program and not frappe.db.get_value("Customer", si.customer, "loyalty_program"):
		frappe.db.set_value("Customer", si.customer, "loyalty_program", si.loyalty_program, update_modified=False)


def on_return(doc, method=None):
	"""A return of a bill takes back the points it earned, in the returned part's share; the ones already
	used stay used. ERPNext does this only with the program on the return, and then also forgets the
	points the bill was paid with."""
	if not cint(doc.is_return) or not doc.return_against or doc.loyalty_program:
		return
	orig = frappe.db.get_value(
		"Sales Invoice", doc.return_against, ["grand_total", "redeem_loyalty_points", "loyalty_amount"], as_dict=True
	)
	used = flt(orig.loyalty_amount) if cint(orig.redeem_loyalty_points) else 0
	if used and not doc.flags.get("resto_refund_capped"):  # billing.cap_refund said it
		frappe.msgprint(
			_("{0} of the bill {1} was paid with loyalty points, so only the money paid is refunded: anything above it stays as credit on the customer's account.").format(
				frappe.format(used, "Currency"), doc.return_against
			),
			indicator="orange",
			alert=True,
		)
	entry = frappe.db.get_value(
		"Loyalty Point Entry",
		{"invoice": doc.return_against, "loyalty_points": (">", 0)},
		["name", "company", "customer", "loyalty_program", "loyalty_program_tier", "loyalty_points", "purchase_amount", "expiry_date"],
		as_dict=True,
	)
	if not entry or flt(entry.purchase_amount) <= 0:
		return
	returned = abs(
		flt(
			frappe.db.sql(
				"select sum(grand_total) from `tabSales Invoice` where docstatus = 1 and is_return = 1 and return_against = %s",
				doc.return_against,
			)[0][0]
		)
	)
	kept = int(entry.loyalty_points * max(1 - returned / flt(entry.purchase_amount), 0) + 1e-6)
	gone = frappe.db.sql(
		"""select -sum(lpe.loyalty_points), -sum(if(si.is_return = 1, lpe.loyalty_points, 0))
		from `tabLoyalty Point Entry` lpe join `tabSales Invoice` si on si.name = lpe.invoice
		where lpe.redeem_against = %s""",
		entry.name,
	)[0]
	back = min(entry.loyalty_points - kept - cint(gone[1]), entry.loyalty_points - cint(gone[0]))
	if back <= 0:
		return
	row = frappe.get_doc(
		{
			"doctype": "Loyalty Point Entry",
			"company": entry.company,
			"loyalty_program": entry.loyalty_program,
			"loyalty_program_tier": entry.loyalty_program_tier,
			"customer": entry.customer,
			"invoice_type": "Sales Invoice",
			"invoice": doc.name,
			# As a use of the points that bill gave: ERPNext then never offers them again.
			"redeem_against": entry.name,
			"loyalty_points": -back,
			"purchase_amount": flt(doc.grand_total),
			"expiry_date": entry.expiry_date,
			"posting_date": doc.posting_date,
		}
	)
	row.flags.ignore_permissions = True
	row.insert()


def on_return_cancel(doc, method=None):
	if cint(doc.is_return) and not doc.loyalty_program:
		frappe.db.delete("Loyalty Point Entry", {"invoice": doc.name, "invoice_type": "Sales Invoice"})


def of_bill(si):
	"""{used, amount, earned, balance} of a paid bill, for the receipt and the paid message; None when it
	has no part in the points. The balance is today's."""
	if not si.get("loyalty_program") or cint(si.is_return):
		return None
	earned = frappe.db.sql(
		"select sum(loyalty_points) from `tabLoyalty Point Entry` where invoice = %s and loyalty_points > 0", si.name
	)[0][0]
	from erpnext.accounts.doctype.loyalty_program.loyalty_program import get_loyalty_details

	return {
		"used": cint(si.loyalty_points) if cint(si.redeem_loyalty_points) else 0,
		"amount": flt(si.loyalty_amount) if cint(si.redeem_loyalty_points) else 0,
		"earned": cint(earned),
		"balance": max(cint(get_loyalty_details(si.customer, si.loyalty_program, company=si.company)["loyalty_points"]), 0),
	}


def receipt_points(name):
	"""of_bill for the receipt's print format (a Jinja method)."""
	if not frappe.has_permission("Sales Invoice", "read", name):
		return None
	return of_bill(frappe.get_doc("Sales Invoice", name))


def problem(settings=None):
	"""Why the points cannot work as set, or None."""
	settings = settings or get_settings()
	if not cint(settings.get("loyalty_points")):
		return None
	if not settings.get("loyalty_program"):
		return _("Loyalty points are on with no Loyalty Program: choose one, or press «Set Up Loyalty Points»")
	p = frappe.db.get_value(
		"Loyalty Program", settings.loyalty_program, ["company", "expense_account", "conversion_factor", "to_date"], as_dict=True
	)
	if not p or p.company != settings.company:
		return _("The Loyalty Program {0} is not of company {1}").format(settings.loyalty_program, settings.company)
	if not p.expense_account:
		return _("The Loyalty Program {0} has no Expense Account: points cannot be used").format(settings.loyalty_program)
	if flt(p.conversion_factor) <= 0:
		return _("The Loyalty Program {0} has no value for a point (Conversion Factor)").format(settings.loyalty_program)
	if p.to_date and getdate(p.to_date) < getdate():
		return _("The Loyalty Program {0} has ended: bills earn no more points").format(settings.loyalty_program)
	return None


@frappe.whitelist(methods=["POST"])
def create_program(spend_per_point, point_value, expense_account, expiry_days=0, name=None):
	"""«Set Up Loyalty Points» in Resto Settings: a Loyalty Program of one tier from three answers, set
	in Resto Settings and turned on. More tiers are added on the program itself."""
	require_role(MANAGER)
	frappe.has_permission("Resto Settings", "write", throw=True)
	settings = frappe.get_doc("Resto Settings")
	spend, value = flt(spend_per_point), flt(point_value)
	if spend <= 0 or value <= 0:
		frappe.throw(_("Enter what earns one point and what a point is worth, both more than zero"))
	if value >= spend:
		frappe.throw(_("A point would be worth {0} for every {1} spent: the guest would get the whole bill back").format(f"{value:g}", f"{spend:g}"))
	account = frappe.db.get_value("Account", expense_account, ["company", "is_group", "root_type"], as_dict=True)
	if not account or account.company != settings.company or account.is_group or account.root_type != "Expense":
		frappe.throw(_("Choose an expense account of company {0}, not a group").format(settings.company))
	title = (name or "").strip() or _("Loyalty Points")
	if frappe.db.exists("Loyalty Program", title):
		frappe.throw(_("The Loyalty Program {0} exists already: choose it in Resto Settings, or type another name").format(title))
	doc = frappe.get_doc(
		{
			"doctype": "Loyalty Program",
			"loyalty_program_name": title,
			"loyalty_program_type": "Single Tier Program",
			"from_date": nowdate(),
			"company": settings.company,
			"conversion_factor": value,
			"expense_account": expense_account,
			"cost_center": frappe.get_cached_value("Company", settings.company, "cost_center"),
			"expiry_duration": max(cint(expiry_days), 0),
			# Resto takes each customer in with their first bill.
			"auto_opt_in": 0,
			"collection_rules": [{"tier_name": title, "min_spent": 0, "collection_factor": spend}],
		}
	)
	doc.flags.ignore_permissions = True
	doc.insert()
	settings.loyalty_program = doc.name
	settings.loyalty_points = 1
	settings.save()
	return doc.name
