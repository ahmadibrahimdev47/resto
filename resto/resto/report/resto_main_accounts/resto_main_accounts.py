"""Main accounts (D-309): the balances a manager follows, on a date, read from the general ledger.

- Cash and bank: every cash and bank account of the company (the main safe, the drawers, banks and
  wallets), by account type, never by number.
- Supplier dues: the payable accounts; customer debts: the receivable accounts.
- Staff advances: the account of Resto Settings.
- Accounts to follow: any other account the manager lists in Resto Settings (the owner's current
  account, say).

A balance reads the way the account is used: what an asset holds (debit less credit), what a
liability owes (credit less debit). Each row opens the General Ledger for that account.
"""

import frappe
from frappe import _
from frappe.utils import flt, getdate, nowdate

from resto.resto.utils import get_settings


def execute(filters=None):
	filters = frappe._dict(filters or {})
	filters.company = filters.company or get_settings().company
	filters.date = getdate(filters.get("date") or nowdate())
	data = rows(filters.company, filters.date)
	columns = [
		{"fieldname": "group", "label": _("Group", context="Resto Main Accounts"), "fieldtype": "Data", "width": 160},
		{"fieldname": "account", "label": _("Account"), "fieldtype": "Link", "options": "Account", "width": 260},
		{"fieldname": "balance", "label": _("Balance"), "fieldtype": "Currency", "width": 150},
	]
	totals = {}
	for d in data:
		totals[d["group_key"]] = flt(totals.get(d["group_key"])) + d["balance"]
	summary = [
		{"label": _(GROUP_LABELS["cash"], context="Resto Main Accounts"), "value": totals.get("cash", 0), "datatype": "Currency", "indicator": "Green"},
		{"label": _(GROUP_LABELS["payable"], context="Resto Main Accounts"), "value": totals.get("payable", 0), "datatype": "Currency", "indicator": "Orange"},
		{"label": _(GROUP_LABELS["receivable"], context="Resto Main Accounts"), "value": totals.get("receivable", 0), "datatype": "Currency"},
	]
	return columns, data, None, None, summary


GROUP_LABELS = {
	"cash": "Cash and Bank",
	"payable": "Supplier Dues",
	"receivable": "Customer Debts",
	"advances": "Staff Advances",
	"followed": "Accounts to Follow",
}


def accounts(company):
	"""[(group key, account, root type)] in the order the report shows them, each account once."""
	settings = get_settings()
	staff = settings.get("staff_advance_account")
	followed = [r.account for r in settings.get("followed_accounts") or []]
	found = frappe.get_all(
		"Account",
		filters={"company": company, "is_group": 0, "disabled": 0, "account_type": ("in", ("Cash", "Bank", "Payable", "Receivable"))},
		fields=["name", "account_type", "root_type"],
		order_by="lft",
	)
	out, seen = [], set()

	def add(key, name, root_type):
		if name and name not in seen:
			seen.add(name)
			out.append((key, name, root_type))

	for kind, key in (("Cash", "cash"), ("Bank", "cash"), ("Payable", "payable")):
		for a in found:
			if a.account_type == kind:
				add(key, a.name, a.root_type)
	for a in found:
		if a.account_type == "Receivable" and a.name != staff:
			add("receivable", a.name, a.root_type)
	if staff and frappe.db.get_value("Account", staff, "company") == company:
		add("advances", staff, frappe.db.get_value("Account", staff, "root_type"))
	for name in followed:
		acc = frappe.db.get_value("Account", name, ["company", "root_type"], as_dict=True)
		if acc and acc.company == company:
			add("followed", name, acc.root_type)
	return out


def balances(company, date, names):
	if not names:
		return {}
	return {
		r.account: (flt(r.debit), flt(r.credit))
		for r in frappe.db.sql(
			"""select account, sum(debit) as debit, sum(credit) as credit from `tabGL Entry`
			where is_cancelled = 0 and company = %s and posting_date <= %s and account in %s
			group by account""",
			(company, date, tuple(names)),
			as_dict=True,
		)
	}


def rows(company, date):
	listed = accounts(company)
	amounts = balances(company, date, [a for _k, a, _r in listed])
	data = []
	for key, account, root_type in listed:
		debit, credit = amounts.get(account, (0, 0))
		# A liability, equity or income account is read as what it owes.
		balance = credit - debit if root_type in ("Liability", "Equity", "Income") else debit - credit
		data.append(
			{
				"group": _(GROUP_LABELS[key], context="Resto Main Accounts"),
				"group_key": key,
				"account": account,
				"balance": flt(balance, 2),
			}
		)
	return data
