"""Depreciation as an amount, with no Asset document (D-319).

bench --site test.resto run-tests --module resto.tests.test_depreciation
"""

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, get_first_day, get_last_day, getdate, nowdate

from resto.resto import depreciation
from resto.tests import fixtures as fx
from resto.tests.test_payment_sources import equipment_account, set_rows

FIELDS = ("asset_purchase", "monthly_depreciation", "monthly_depreciation_from", "monthly_depreciation_amount")


def company_depreciation_accounts():
	expense_group = frappe.db.get_value("Account", {"company": fx.COMPANY, "account_name": "Indirect Expenses", "is_group": 1})
	asset_group = frappe.db.get_value("Account", {"company": fx.COMPANY, "root_type": "Asset", "is_group": 1, "account_name": "Fixed Assets"})
	expense = fx.account("Depreciation Test Expense", expense_group, account_type="Depreciation")
	accumulated = fx.account("Accumulated Depreciation Test", asset_group, account_type="Accumulated Depreciation")
	return expense, accumulated


def gl(je):
	return {
		r.account: (r.debit, r.credit)
		for r in frappe.get_all("GL Entry", filters={"voucher_no": je, "is_cancelled": 0}, fields=["account", "debit", "credit"])
	}


class TestDepreciation(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		fx.ensure_setup()

	def setUp(self):
		frappe.set_user("Administrator")
		self._kept = {f: frappe.db.get_single_value("Resto Settings", f) for f in FIELDS}
		self._company = frappe.db.get_value(
			"Company", fx.COMPANY, ["depreciation_expense_account", "accumulated_depreciation_account"], as_dict=True
		)
		self.expense, self.accumulated = company_depreciation_accounts()
		frappe.db.set_value(
			"Company", fx.COMPANY, {"depreciation_expense_account": self.expense, "accumulated_depreciation_account": self.accumulated}
		)
		frappe.clear_document_cache("Company", fx.COMPANY)
		self.equipment = equipment_account()
		set_rows("asset_accounts", "Resto Expense Account", [{"account": self.equipment}])
		set_rows("depreciation_accounts", "Resto Depreciation Account", [])
		self.settings(asset_purchase=1, monthly_depreciation=0, monthly_depreciation_amount=0, monthly_depreciation_from=None)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Resto Settings", self._kept)
		set_rows("asset_accounts", "Resto Expense Account", [])
		set_rows("depreciation_accounts", "Resto Depreciation Account", [])
		frappe.db.set_value("Company", fx.COMPANY, self._company)
		frappe.clear_document_cache("Company", fx.COMPANY)

	def settings(self, **values):
		frappe.db.set_single_value("Resto Settings", values)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")

	def test_record_posts_expense_against_accumulated(self):
		je = depreciation.record(250, nowdate(), self.equipment, "Oven, this month", request_id="depr-test-1")
		self.assertEqual(gl(je), {self.expense: (250, 0), self.accumulated: (0, 250)})
		log = frappe.get_doc(depreciation.LOG, {"journal_entry": je})
		self.assertEqual((log.amount, log.asset_account, log.monthly), (250, self.equipment, 0))
		# The same click again gives the same entry.
		self.assertEqual(depreciation.record(250, nowdate(), self.equipment, request_id="depr-test-1"), je)
		# An account that is not one of the asset accounts is refused.
		self.assertRaises(frappe.ValidationError, depreciation.record, 10, nowdate(), self.expense)

	def test_off_without_asset_purchases(self):
		self.settings(asset_purchase=0)
		self.assertRaises(frappe.ValidationError, depreciation.record, 10, nowdate(), self.equipment)
		self.assertIsNone(depreciation.month_status(fx.COMPANY))

	def test_the_months_due(self):
		mid = getdate("2026-12-15")
		end = getdate("2026-12-31")
		s = frappe._dict(monthly_depreciation_from="2026-01-01")
		self.assertEqual(depreciation.months_due(s, mid), [getdate("2026-11-30")])
		self.assertEqual(depreciation.months_due(s, end), [getdate("2026-11-30"), end])
		# Never a month that ended before «Starting From».
		self.assertEqual(depreciation.months_due(frappe._dict(monthly_depreciation_from="2026-12-01"), end), [end])
		self.assertEqual(depreciation.months_due(frappe._dict(monthly_depreciation_from="2026-12-01"), mid), [])

	def test_fixed_monthly_posts_once_a_month(self):
		today = getdate(get_last_day(nowdate()))
		start = get_first_day(today)
		self.settings(monthly_depreciation=1, monthly_depreciation_from=start, monthly_depreciation_amount=0)
		set_rows("depreciation_accounts", "Resto Depreciation Account", [{"account": self.equipment, "amount": 120}])
		month = depreciation.month_of(today)
		before = len(depreciation.posted(fx.COMPANY, month, monthly=1))
		depreciation.post_monthly(today, commit=False)
		rows = depreciation.posted(fx.COMPANY, month, monthly=1)
		self.assertEqual(len(rows) - before, 1)
		self.assertEqual(gl(rows[-1].journal_entry), {self.expense: (120, 0), self.accumulated: (0, 120)})
		# Run again (the job is daily): nothing more.
		depreciation.post_monthly(today, commit=False)
		self.assertEqual(len(depreciation.posted(fx.COMPANY, month, monthly=1)), len(rows))
		status = depreciation.month_status(fx.COMPANY)
		self.assertTrue(status["posted"])
		# Its Journal Entry cancelled: the month counts as not posted, and is posted again.
		for r in depreciation.posted(fx.COMPANY, month, monthly=1):
			frappe.get_doc("Journal Entry", r.journal_entry).cancel()
		self.assertFalse(depreciation.posted(fx.COMPANY, month, monthly=1))
		depreciation.post_monthly(today, commit=False)
		self.assertEqual(len(depreciation.posted(fx.COMPANY, month, monthly=1)), 1)
		for r in depreciation.posted(fx.COMPANY, month, monthly=1):
			frappe.get_doc("Journal Entry", r.journal_entry).cancel()

	def test_settings_check_the_monthly_rows(self):
		doc = frappe.get_single("Resto Settings")
		doc.asset_purchase = 1
		doc.monthly_depreciation = 1
		doc.monthly_depreciation_from = nowdate()
		doc.monthly_depreciation_amount = 0
		doc.set("depreciation_accounts", [])
		self.assertRaises(frappe.ValidationError, doc.validate_monthly_depreciation)
		doc.append("depreciation_accounts", {"account": self.expense, "amount": 10})
		self.assertRaises(frappe.ValidationError, doc.validate_monthly_depreciation)
		doc.set("depreciation_accounts", [{"account": self.equipment, "amount": 10}])
		doc.validate_monthly_depreciation()
		# Turned off on the Company: the setting says which accounts are missing.
		frappe.db.set_value("Company", fx.COMPANY, "depreciation_expense_account", None)
		frappe.clear_document_cache("Company", fx.COMPANY)
		self.assertRaises(frappe.ValidationError, depreciation.company_accounts, fx.COMPANY)
