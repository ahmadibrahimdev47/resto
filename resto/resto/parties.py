"""Customers and suppliers pages (D-334): find, add, correct, stop and see the account of a customer or
a supplier, on ERPNext's own Customer and Supplier. Nothing is deleted: «إيقاف» disables, «تفعيل»
brings back.

A name is compared written plainly (أ إ آ as ا, ة as ه, ى as ي, no tatweel or short vowels, one space):
the same name, or the same phone, as an active one is asked about before a new one is added.
"""

import re

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, getdate

from resto.resto.floor import MIN_PHONE_DIGITS, _customer_by_phone, _leaf, _new_customer, _phone, customer_match
from resto.resto.utils import CASHIER, MANAGER, get_settings, has_role, require_role

PAGE = 50
STATEMENT_ROWS = 300

_DIACRITICS = re.compile("[ً-ْـٰ]")


def normalize(text):
	"""A name as compared: أ إ آ → ا, ة → ه, ى → ي, no tatweel or short vowels, spaces collapsed."""
	text = _DIACRITICS.sub("", (text or "").strip().lower())
	text = re.sub("[أإآ]", "ا", text).replace("ة", "ه").replace("ى", "ي")
	return re.sub(r"\s+", " ", text)


def _same_name(doctype, label_field, name, exclude=None):
	"""Active rows of doctype whose name reads the same."""
	want = normalize(name)
	if not want:
		return []
	return [
		r
		for r in frappe.get_all(doctype, filters={"disabled": 0}, fields=["name", label_field], limit=0)
		if r.name != exclude and normalize(r.get(label_field)) == want
	]


# --------------------------------------------------------------------------- customers


def _walk_in():
	settings = get_settings()
	return frappe.db.get_value("POS Profile", settings.pos_profile, "customer") if settings.get("pos_profile") else None


def _customer_dues(names):
	"""{customer: what they still owe on submitted Sales Invoices}."""
	if not names:
		return {}
	return {
		r[0]: flt(r[1])
		for r in frappe.db.sql(
			"""select customer, sum(outstanding_amount) from `tabSales Invoice`
			where docstatus = 1 and customer in %s group by customer""",
			[list(names)],
		)
	}


@frappe.whitelist()
def get_customers(search=None, disabled=0, start=0):
	"""A page of customers: those the search finds (as the floor's customer search), else the latest.
	The walk-in customer is left out."""
	require_role(CASHIER)
	start = max(cint(start), 0)
	where, args = ["c.disabled = %(disabled)s"], {"disabled": 1 if cint(disabled) else 0}
	walk_in = _walk_in()
	if walk_in:
		where.append("c.name != %(walk_in)s")
		args["walk_in"] = walk_in
	if (search or "").strip():
		match = customer_match(search)
		if not match:
			return {"rows": [], "more": 0}
		where.append(f"({match[0]})")
		args["t"] = match[1]
	rows = frappe.db.sql(
		f"""select c.name, c.customer_name, c.mobile_no, c.resto_address, c.disabled
		from `tabCustomer` c where {" and ".join(where)}
		order by c.modified desc limit {PAGE + 1} offset {start}""",
		args,
		as_dict=True,
	)
	more = len(rows) > PAGE
	rows = rows[:PAGE]
	dues = _customer_dues([r.name for r in rows])
	for r in rows:
		r.owed = dues.get(r.name, 0)
	return {"rows": rows, "more": int(more), "can_disable": int(has_role(CASHIER))}


def _customer_dupes(name, phone, exclude=None):
	"""The active customers a new or changed one would repeat: by phone (always refused), by name
	(asked)."""
	owner = _customer_by_phone(phone) if phone else None
	return (owner if owner and owner != exclude else None), _same_name("Customer", "customer_name", name, exclude)


@frappe.whitelist(methods=["POST"])
def add_customer(customer_name=None, phone=None, address=None, force=0):
	"""«+ عميل جديد». A phone already a customer's gives that customer (existing=1), as on the floor;
	the same name as an active customer is asked first (same_name) unless force."""
	require_role(CASHIER)
	phone = _phone(phone)
	owner, same = _customer_dupes(customer_name, phone)
	if owner:
		return {"existing": 1, "customer": _row("Customer", owner)}
	if same and not cint(force):
		return {"same_name": [_row("Customer", r.name) for r in same]}
	return {"customer": _row("Customer", _new_customer(customer_name, phone, address))}


@frappe.whitelist(methods=["POST"])
def update_customer(name, customer_name=None, phone=None, address=None, force=0):
	"""The name, phone and delivery address of a customer. A phone that is another customer's is
	refused; a name the same as another active customer's is asked first."""
	require_role(CASHIER)
	customer_name = (customer_name or "").strip()
	if not customer_name:
		frappe.throw(_("Enter the customer's name"))
	phone = _phone(phone)
	if phone and len(phone) < MIN_PHONE_DIGITS:
		frappe.throw(_("Phone {0} looks incomplete: correct it, or clear it to save the customer without a phone").format(phone))
	owner, same = _customer_dupes(customer_name, phone, exclude=name)
	if owner:
		frappe.throw(
			_("Phone {0} is the phone of customer {1}").format(phone, frappe.bold(frappe.db.get_value("Customer", owner, "customer_name")))
		)
	if same and not cint(force):
		return {"same_name": [_row("Customer", r.name) for r in same]}
	doc = frappe.get_doc("Customer", name)
	doc.customer_name = customer_name
	doc.resto_address = (address or "").strip() or None
	_set_phone(doc, phone)
	doc.flags.ignore_permissions = True
	doc.save()
	return {"customer": _row("Customer", name)}


def _set_phone(doc, phone):
	"""The phone on the party and on its primary contact, so the floor's search by phone finds the new
	one and not the old."""
	doc.mobile_no = phone
	field = "customer_primary_contact" if doc.doctype == "Customer" else "supplier_primary_contact"
	contact_name = doc.get(field)
	if not contact_name or not frappe.db.exists("Contact", contact_name):
		return
	contact = frappe.get_doc("Contact", contact_name)
	row = next((p for p in contact.phone_nos if p.is_primary_mobile_no), None) or (contact.phone_nos[0] if contact.phone_nos else None)
	if phone and row:
		row.phone = phone
		row.is_primary_mobile_no = 1
	elif phone:
		contact.append("phone_nos", {"phone": phone, "is_primary_mobile_no": 1})
	elif row:
		contact.remove(row)
	contact.flags.ignore_permissions = True
	contact.save()


@frappe.whitelist(methods=["POST"])
def set_customer_disabled(name, disabled=1):
	"""«إيقاف» / «تفعيل»: a stopped customer leaves the searches and the floor's picker; nothing is
	deleted."""
	require_role(CASHIER)
	if name == _walk_in():
		frappe.throw(_("The walk-in customer cannot be stopped"))
	frappe.db.set_value("Customer", name, "disabled", 1 if cint(disabled) else 0)
	return _row("Customer", name)


# --------------------------------------------------------------------------- suppliers


def can_add_supplier():
	"""The manager always; a cashier from «شراء بضاعة» when Resto Settings allows it."""
	return has_role(MANAGER) or (has_role(CASHIER) and bool(cint(get_settings().get("cashier_add_supplier"))))


def _cash_supplier():
	return get_settings().get("cash_supplier")


@frappe.whitelist()
def get_suppliers(search=None, disabled=0, start=0):
	"""A page of suppliers with what is owed to each and their last purchase."""
	require_role(MANAGER)
	start = max(cint(start), 0)
	where, args = ["s.disabled = %(disabled)s"], {"disabled": 1 if cint(disabled) else 0}
	search = (search or "").strip()
	if search:
		phone = _phone(search) if all(ch.isdigit() or ch in " -+()" for ch in search) else None
		if phone:
			where.append("s.mobile_no like %(t)s")
			args["t"] = f"%{phone}%"
		else:
			where.append("(s.name like %(t)s or s.supplier_name like %(t)s)")
			args["t"] = f"%{search}%"
	rows = frappe.db.sql(
		f"""select s.name, s.supplier_name, s.mobile_no, s.disabled,
			(select sum(pi.outstanding_amount) from `tabPurchase Invoice` pi where pi.docstatus = 1 and pi.supplier = s.name) as owed,
			(select max(pi.posting_date) from `tabPurchase Invoice` pi where pi.docstatus = 1 and pi.supplier = s.name) as last_purchase
		from `tabSupplier` s where {" and ".join(where)}
		order by last_purchase is null, last_purchase desc, s.supplier_name asc limit {PAGE + 1} offset {start}""",
		args,
		as_dict=True,
	)
	more = len(rows) > PAGE
	rows = rows[:PAGE]
	cash = _cash_supplier()
	for r in rows:
		r.owed = flt(r.owed)
		r.locked = int(r.name == cash)
	return {"rows": rows, "more": int(more)}


def _supplier_dupes(name, phone, exclude=None):
	same = _same_name("Supplier", "supplier_name", name, exclude)
	if phone:
		names = {r.name for r in same}
		same += [
			r
			for r in frappe.get_all("Supplier", filters={"disabled": 0, "mobile_no": phone}, fields=["name", "supplier_name"])
			if r.name != exclude and r.name not in names
		]
	return same


def _check_phone(phone):
	if phone and len(phone) < MIN_PHONE_DIGITS:
		frappe.throw(_("Phone {0} looks incomplete: correct it, or clear it to save without a phone").format(phone))


@frappe.whitelist(methods=["POST"])
def add_supplier(supplier_name=None, phone=None, force=0):
	"""«+ مورد جديد», on the suppliers page or from «شراء بضاعة». The same name or phone as an active
	supplier is asked first (same) unless force."""
	if not can_add_supplier():
		frappe.throw(_("You are not allowed to add a supplier"), frappe.PermissionError)
	supplier_name = (supplier_name or "").strip()
	if not supplier_name:
		frappe.throw(_("Enter the supplier's name"))
	phone = _phone(phone)
	_check_phone(phone)
	same = _supplier_dupes(supplier_name, phone)
	if same and not cint(force):
		return {"same_name": [_row("Supplier", r.name) for r in same]}
	doc = frappe.new_doc("Supplier")
	doc.supplier_name = supplier_name
	doc.supplier_type = "Individual"
	doc.supplier_group = _leaf("Supplier Group", frappe.db.get_single_value("Buying Settings", "supplier_group"))
	doc.mobile_no = phone
	# Bought at the market as the cash supplier is: no purchase order or receipt before the invoice.
	for field in ("allow_purchase_invoice_creation_without_purchase_order", "allow_purchase_invoice_creation_without_purchase_receipt"):
		if doc.meta.has_field(field):
			doc.set(field, 1)
	doc.flags.ignore_permissions = True
	doc.insert()
	return {"supplier": _row("Supplier", doc.name)}


def _not_cash(name):
	if name == _cash_supplier():
		frappe.throw(_("The cash supplier is used by the shift's purchases: it is not changed here"))


@frappe.whitelist(methods=["POST"])
def update_supplier(name, supplier_name=None, phone=None, force=0):
	require_role(MANAGER)
	_not_cash(name)
	supplier_name = (supplier_name or "").strip()
	if not supplier_name:
		frappe.throw(_("Enter the supplier's name"))
	phone = _phone(phone)
	_check_phone(phone)
	same = _supplier_dupes(supplier_name, phone, exclude=name)
	if same and not cint(force):
		return {"same_name": [_row("Supplier", r.name) for r in same]}
	doc = frappe.get_doc("Supplier", name)
	doc.supplier_name = supplier_name
	_set_phone(doc, phone)
	doc.flags.ignore_permissions = True
	doc.save()
	return {"supplier": _row("Supplier", name)}


@frappe.whitelist(methods=["POST"])
def set_supplier_disabled(name, disabled=1):
	require_role(MANAGER)
	_not_cash(name)
	frappe.db.set_value("Supplier", name, "disabled", 1 if cint(disabled) else 0)
	return _row("Supplier", name)


# --------------------------------------------------------------------------- both


def _row(doctype, name):
	if doctype == "Customer":
		return frappe.db.get_value(doctype, name, ["name", "customer_name", "mobile_no", "resto_address", "disabled"], as_dict=True)
	return frappe.db.get_value(doctype, name, ["name", "supplier_name", "mobile_no", "disabled"], as_dict=True)


@frappe.whitelist()
def get_statement(party_type, party, from_date=None):
	"""«كشف حساب»: the party's ledger entries from from_date (90 days back by default), with the
	balance carried in and a running balance (what they owe us is positive, what we owe them negative)."""
	if party_type == "Customer":
		require_role(CASHIER)
	elif party_type == "Supplier":
		require_role(MANAGER)
	else:
		frappe.throw(_("Not a customer or a supplier"))
	company = get_settings().company
	from_date = getdate(from_date) if from_date else add_days(getdate(), -90)
	args = {"pt": party_type, "p": party, "c": company, "d": from_date}
	opening = flt(
		frappe.db.sql(
			"""select sum(debit - credit) from `tabGL Entry` where party_type = %(pt)s and party = %(p)s
			and company = %(c)s and is_cancelled = 0 and posting_date < %(d)s""",
			args,
		)[0][0]
	)
	rows = frappe.db.sql(
		f"""select posting_date, voucher_type, voucher_no, sum(debit) as debit, sum(credit) as credit
		from `tabGL Entry` where party_type = %(pt)s and party = %(p)s and company = %(c)s and is_cancelled = 0
			and posting_date >= %(d)s
		group by posting_date, voucher_type, voucher_no
		order by posting_date asc, min(creation) asc limit {STATEMENT_ROWS}""",
		args,
		as_dict=True,
	)
	balance = opening
	for r in rows:
		balance += flt(r.debit) - flt(r.credit)
		r.balance = balance
	return {
		"from_date": from_date,
		"opening": opening,
		"rows": rows,
		"closing": balance,
		"currency": frappe.get_cached_value("Company", company, "default_currency"),
		"ledger": {"report": "General Ledger", "filters": {"company": company, "party_type": party_type, "party": [party], "from_date": str(from_date), "to_date": str(getdate()), "group_by": "Group by Voucher (Consolidated)"}}
		if frappe.has_permission("GL Entry", "read")
		else None,
	}
