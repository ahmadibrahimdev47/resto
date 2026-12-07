"""Depreciation as an amount, with no Asset document (D-319).

A site that buys equipment straight into a fixed asset account (D-311) has no Asset documents for
ERPNext to depreciate. The manager books depreciation as an amount instead: a Journal Entry, debit the
company's Depreciation Expense Account, credit its Accumulated Depreciation Account, both read from the
Company. «تسجيل إهلاك» posts one now; «إهلاك شهري ثابت» in Resto Settings posts a fixed amount (or one
amount per asset account) on the last day of each month, once. Each one is logged in Resto Depreciation
Entry with its Journal Entry; cancelling the Journal Entry undoes it.
"""

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, get_first_day, get_last_day, getdate, nowdate

from resto.resto.utils import MANAGER, get_settings, require_role

LOG = "Resto Depreciation Entry"


def _on(settings=None):
	settings = settings or get_settings()
	if not cint(settings.get("asset_purchase")):
		frappe.throw(_("Asset purchases are off in Resto Settings"))


def company_accounts(company):
	"""(expense, accumulated, cost center) of the company; both accounts must be set on the Company."""
	expense, accumulated, cost_center, default_cc = frappe.get_cached_value(
		"Company",
		company,
		["depreciation_expense_account", "accumulated_depreciation_account", "depreciation_cost_center", "cost_center"],
	)
	if not expense or not accumulated:
		frappe.throw(
			_("Set the Depreciation Expense Account and the Accumulated Depreciation Account of company {0} first").format(
				frappe.bold(company)
			)
		)
	return expense, accumulated, cost_center or default_cc


def _asset_accounts(company):
	from resto.resto.shift import asset_accounts

	return asset_accounts(company)


def month_of(date):
	return getdate(date).strftime("%Y-%m")


def posted(company, month, monthly=None):
	"""The depreciation booked for a month whose Journal Entry still stands."""
	cond = "" if monthly is None else " and d.monthly = %(monthly)s"
	return frappe.db.sql(
		f"""select d.name, d.amount, d.asset_account, d.journal_entry from `tab{LOG}` d
		join `tabJournal Entry` je on je.name = d.journal_entry and je.docstatus = 1
		where d.company = %(company)s and d.month = %(month)s{cond}""",
		{"company": company, "month": month, "monthly": cint(monthly)},
		as_dict=True,
	)


def _post(company, amount, posting_date, asset_account=None, remarks=None, monthly=0, request_id=None):
	expense, accumulated, cost_center = company_accounts(company)
	amount = flt(amount, 2)
	what = frappe.get_cached_value("Account", asset_account, "account_name") if asset_account else None
	note = (remarks or "").strip()
	je = frappe.new_doc("Journal Entry")
	# ERPNext asks a Depreciation account to post in a Depreciation Entry; with no Asset row on it,
	# no Asset document is touched.
	je.update({"voucher_type": "Depreciation Entry", "company": company, "posting_date": posting_date})
	je.user_remark = (
		(_("Depreciation of {0}").format(what) if what else _("Depreciation"))
		+ (" · " + _("fixed monthly") if monthly else "")
		+ (f": {note}" if note else "")
	)
	je.append("accounts", {"account": expense, "debit_in_account_currency": amount, "cost_center": cost_center})
	je.append("accounts", {"account": accumulated, "credit_in_account_currency": amount, "cost_center": cost_center})
	je.flags.ignore_permissions = True
	je.insert()
	je.submit()
	frappe.get_doc(
		{
			"doctype": LOG,
			"company": company,
			"posting_date": posting_date,
			"month": month_of(posting_date),
			"amount": amount,
			"asset_account": asset_account,
			"journal_entry": je.name,
			"monthly": cint(monthly),
			"remarks": note or None,
			"request_id": request_id,
		}
	).insert(ignore_permissions=True)
	return je.name


@frappe.whitelist()
def depreciation_data():
	"""What «تسجيل إهلاك» needs: the asset accounts, the month end, and the two company accounts."""
	require_role(MANAGER)
	settings = get_settings()
	_on(settings)
	company = settings.company
	expense, accumulated, _cc = company_accounts(company)
	return {
		"company": company,
		"accounts": [{"name": a.name, "account_name": a.account_name} for a in _asset_accounts(company)],
		"posting_date": str(get_last_day(nowdate())),
		"expense_account": expense,
		"accumulated_account": accumulated,
	}


@frappe.whitelist(methods=["POST"])
def record(amount, posting_date=None, asset_account=None, remarks=None, request_id=None):
	"""«تسجيل إهلاك»: one amount of depreciation now, for the asset account chosen."""
	require_role(MANAGER)
	settings = get_settings()
	_on(settings)
	company = settings.company
	if request_id:
		done = frappe.db.get_value(LOG, {"request_id": request_id}, "journal_entry")
		if done:
			return done
	amount = flt(amount, 2)
	if amount <= 0:
		frappe.throw(_("The amount must be more than zero"))
	accounts = {a.name for a in _asset_accounts(company)}
	if accounts and asset_account not in accounts:
		frappe.throw(_("Choose the asset account this depreciation is for"))
	if not accounts:
		asset_account = None
	return _post(company, amount, getdate(posting_date or get_last_day(nowdate())), asset_account, remarks, 0, request_id)


def monthly_rows(settings):
	"""[(asset account or None, amount)] of «إهلاك شهري ثابت»: one per row of its table, else the one amount."""
	rows = [(r.account, flt(r.amount)) for r in settings.get("depreciation_accounts") or [] if flt(r.amount) > 0]
	if rows:
		return rows
	amount = flt(settings.get("monthly_depreciation_amount"))
	return [(None, amount)] if amount > 0 else []


def months_due(settings, today=None):
	"""The month ends to post: last month's (missed while the server was off) and this month's on its
	last day, never one before «Starting From»."""
	today = getdate(today or nowdate())
	start = getdate(settings.get("monthly_depreciation_from") or today)
	ends = [add_days(get_first_day(today), -1)]
	if today == getdate(get_last_day(today)):
		ends.append(getdate(get_last_day(today)))
	return [e for e in ends if e >= start]


def post_monthly(today=None, commit=True):
	"""Daily job: «إهلاك شهري ثابت», at most once a month."""
	settings = get_settings()
	if not (cint(settings.get("asset_purchase")) and cint(settings.get("monthly_depreciation"))):
		return
	company = settings.company
	rows = monthly_rows(settings)
	if not company or not rows:
		return
	for end in months_due(settings, today):
		if posted(company, month_of(end), monthly=1):
			continue
		try:
			for account, amount in rows:
				_post(company, amount, end, account, _("Fixed monthly depreciation"), monthly=1)
			if commit:
				frappe.db.commit()
		except Exception:
			if not commit:
				raise
			frappe.db.rollback()
			frappe.log_error(_("Resto monthly depreciation"))


def month_status(company):
	"""For «لوحة اليوم»: this month's depreciation, or None when asset purchases are off."""
	settings = get_settings()
	if not cint(settings.get("asset_purchase")):
		return None
	month = month_of(nowdate())
	rows = posted(company, month)
	return {
		"value": sum(flt(r.amount) for r in rows),
		"posted": int(bool(rows)),
		"monthly": cint(settings.get("monthly_depreciation")),
		"link": {"list": LOG, "filters": {"company": company, "month": month}},
	}
