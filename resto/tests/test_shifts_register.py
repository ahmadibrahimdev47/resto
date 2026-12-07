"""The shifts register and the cashiers' view (D-308), the main accounts (D-309), and «لوحة اليوم»
in shift mode with its money figures (D-307).

bench --site test.resto run-tests --module resto.tests.test_shifts_register
"""

import json

import frappe
from frappe.desk.query_report import run
from frappe.tests import IntegrationTestCase
from frappe.utils import flt, formatdate, getdate, nowdate

from resto.resto import floor, shift, today
from resto.tests import fixtures as fx

CASHIER = "cashier@resto.test"


def _total(data):
	return next(d for d in data if isinstance(d, dict) and d.get("is_total"))


def _rows(data):
	return [d for d in data if isinstance(d, dict) and not d.get("is_total")]


def report(name, **filters):
	return run(name, filters={"company": fx.COMPANY, **filters}, ignore_prepared_report=True)


class TestShiftsRegister(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		fx.ensure_setup()

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.sql("update `tabResto Shift` set status = 'Closed' where status = 'Open'")
		self._kept = {f: frappe.db.get_single_value("Resto Settings", f) for f in ("require_pos_shift", "blind_shift_count", "cash_over_short_account")}
		for field, value in (("require_pos_shift", 0), ("blind_shift_count", 0), ("cash_over_short_account", None)):
			frappe.db.set_single_value("Resto Settings", field, value)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")
		if frappe.db.exists("POS Profile User", {"parent": fx.PROFILE, "parenttype": "POS Profile"}) and not frappe.db.exists(
			"POS Profile User", {"parent": fx.PROFILE, "parenttype": "POS Profile", "user": CASHIER}
		):
			frappe.get_doc(
				{"doctype": "POS Profile User", "parent": fx.PROFILE, "parenttype": "POS Profile", "parentfield": "applicable_for_users", "user": CASHIER}
			).db_insert()
		frappe.set_user(CASHIER)
		self.shift = shift.open_shift(json.dumps({"Cash": 500}))
		self.bills = [self.sell(), self.sell()]
		frappe.set_user("Administrator")

	def tearDown(self):
		frappe.set_user("Administrator")
		for field, value in self._kept.items():
			frappe.db.set_single_value("Resto Settings", field, value)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")

	def sell(self):
		order = floor.create_order(order_type="Takeaway", customer_name="Shifts Register")
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": 1}]))
		bill = floor.get_bill(order)
		paid = [{"mode_of_payment": "Cash", "amount": bill["payable"]}]
		return floor.settle(order, json.dumps(paid))["sales_invoice"]

	def shift_row(self, **filters):
		data = report("Resto Shifts Register", from_date=nowdate(), to_date=nowdate(), view="Shifts", **filters)["result"]
		return next(r for r in _rows(data) if r["shift"] == self.shift)

	def close(self, short=0):
		frappe.set_user(CASHIER)
		counted = {r["mode_of_payment"]: r["expected_amount"] for r in shift.closing_data()["rows"]}
		counted["Cash"] = flt(counted["Cash"]) - short
		shift.close_shift(json.dumps(counted))
		frappe.set_user("Administrator")

	def test_a_shift_row_adds_up_its_bills(self):
		invoices = frappe.get_all(
			"Sales Invoice",
			filters={"resto_shift": self.shift, "docstatus": 1},
			fields=["name", "base_net_total", "base_rounded_total", "base_grand_total", "is_return"],
		)
		self.assertEqual(sorted(self.bills), sorted(i.name for i in invoices))
		row = self.shift_row()
		self.assertEqual(row["bills"], 2)
		self.assertEqual(row["orders"], 2)
		self.assertAlmostEqual(row["net_sales"], sum(flt(i.base_net_total) for i in invoices), 2)
		self.assertAlmostEqual(row["collected"], sum(flt(i.base_rounded_total or i.base_grand_total) for i in invoices), 2)
		# An open shift: the cash expected in the drawer now, nothing counted yet.
		expected = sum(
			flt(r["expected_amount"]) for r in shift.compute(frappe.get_doc("Resto Shift", self.shift))["rows"] if r["mode_of_payment"] == "Cash"
		)
		self.assertAlmostEqual(row["expected_cash"], expected, 2)
		self.assertIsNone(row["counted_cash"])
		# Named as people say it, the system code kept last.
		opened = getdate(frappe.db.get_value("Resto Shift", self.shift, "opening_time"))
		self.assertTrue(row["label"].startswith("Shift "), row["label"])
		self.assertIn(formatdate(opened, "dd-MM"), row["label"])
		self.assertIn(opened.strftime("%A"), row["label"])

	def test_the_bills_open_the_orders_register_of_the_shift(self):
		data = report(
			"Resto Orders Register", from_date=nowdate(), to_date=nowdate(), view="Invoices", shift=self.shift
		)["result"]
		self.assertEqual(sorted(r["invoice"] for r in _rows(data)), sorted(self.bills))
		row = self.shift_row()
		self.assertAlmostEqual(flt(_total(data)["grand_total"]), row["collected"], 2)
		for r in _rows(data):
			order_no = frappe.db.get_value("Resto Order", r["order"], "order_no")
			if order_no:
				self.assertEqual(r["ref"], f"Order {order_no}")

	def test_a_closed_shift_shows_the_count_and_the_difference(self):
		self.close(short=10)
		row = self.shift_row(status="Closed")
		self.assertAlmostEqual(row["cash_difference"], -10, 2)
		self.assertAlmostEqual(row["counted_cash"], row["expected_cash"] - 10, 2)
		cashiers = report("Resto Shifts Register", from_date=nowdate(), to_date=nowdate(), view="Cashiers", cashier=CASHIER)["result"]
		mine = next(r for r in _rows(cashiers) if r["user"] == CASHIER)
		self.assertGreaterEqual(mine["shifts"], 1)
		self.assertGreaterEqual(mine["bills"], 2)
		closed = frappe.get_all(
			"Resto Shift",
			filters={"user": CASHIER, "company": fx.COMPANY, "status": "Closed", "opening_time": (">=", f"{nowdate()} 00:00:00")},
			pluck="total_difference",
		)
		self.assertAlmostEqual(mine["cash_difference"], sum(flt(d) for d in closed), 2)

	def test_the_board_in_shift_mode_is_the_open_shifts_register(self):
		board = today.get_overview("shift", fx.COMPANY)
		self.assertEqual((board["period"], board["no_open_shift"], board["open_shifts"]), ("shift", 0, 1))
		link = board["net_sales"]["link"]
		self.assertEqual(link["report"], "Resto Shifts Register")
		total = _total(run(link["report"], filters=link["filters"], ignore_prepared_report=True)["result"])
		for key in ("net_sales", "orders", "bills", "collected", "discount"):
			self.assertAlmostEqual(board[key]["value"], flt(total[key]), 2, key)
		self.assertAlmostEqual(board["net_sales"]["value"], self.shift_row()["net_sales"], 2)
		# No shift open: the day instead, and the board says so.
		self.close()
		board = today.get_overview("shift", fx.COMPANY)
		self.assertEqual((board["period"], board["no_open_shift"]), ("today", 1))
		self.assertEqual(board["net_sales"]["link"]["report"], "Resto Daily Sales")


class TestMainAccounts(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		fx.ensure_setup()

	def setUp(self):
		frappe.set_user("Administrator")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.delete("Resto Expense Account", {"parent": "Resto Settings", "parentfield": "followed_accounts"})
		frappe.clear_document_cache("Resto Settings", "Resto Settings")

	def accounts(self):
		return _rows(report("Resto Main Accounts", date=nowdate())["result"])

	def test_every_cash_and_bank_account_by_type_with_its_ledger_balance(self):
		rows = self.accounts()
		cash = {r["account"]: r for r in rows if r["group_key"] == "cash"}
		expected = frappe.get_all(
			"Account", filters={"company": fx.COMPANY, "is_group": 0, "disabled": 0, "account_type": ("in", ("Cash", "Bank"))}, pluck="name"
		)
		self.assertEqual(sorted(cash), sorted(expected))
		for name, r in cash.items():
			gl = frappe.db.sql(
				"""select ifnull(sum(debit - credit), 0) from `tabGL Entry`
				where account = %s and is_cancelled = 0 and posting_date <= %s""",
				(name, nowdate()),
			)[0][0]
			self.assertAlmostEqual(r["balance"], flt(gl), 2, name)
		payable = frappe.get_all("Account", filters={"company": fx.COMPANY, "is_group": 0, "disabled": 0, "account_type": "Payable"}, pluck="name")
		self.assertEqual(sorted(r["account"] for r in rows if r["group_key"] == "payable"), sorted(payable))
		self.assertEqual(len({r["account"] for r in rows}), len(rows))

	def test_an_account_to_follow_is_listed(self):
		capital = frappe.db.get_value("Account", {"company": fx.COMPANY, "root_type": "Equity", "is_group": 0}, "name")
		s = frappe.get_single("Resto Settings")
		s.set("followed_accounts", [{"account": capital}])
		s.save(ignore_permissions=True)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")
		row = next(r for r in self.accounts() if r["account"] == capital)
		self.assertEqual(row["group_key"], "followed")
		gl = frappe.db.sql(
			"select ifnull(sum(credit - debit), 0) from `tabGL Entry` where account = %s and is_cancelled = 0 and posting_date <= %s",
			(capital, nowdate()),
		)[0][0]
		self.assertAlmostEqual(row["balance"], flt(gl), 2)

	def test_the_board_money_equals_the_reports(self):
		board = today.get_overview("today", fx.COMPANY)
		rows = self.accounts()
		self.assertAlmostEqual(board["cash_and_bank"]["value"], sum(r["balance"] for r in rows if r["group_key"] == "cash"), 2)
		self.assertAlmostEqual(board["supplier_dues"]["value"], sum(r["balance"] for r in rows if r["group_key"] == "payable"), 2)
		safe = frappe.db.get_single_value("Resto Settings", "main_safe_account")
		if safe:
			self.assertAlmostEqual(board["safe"]["value"], next((r["balance"] for r in rows if r["account"] == safe), 0), 2)
		stock = board["stock_value"]
		data = run(stock["link"]["report"], filters=stock["link"]["filters"], ignore_prepared_report=True)["result"]
		self.assertAlmostEqual(stock["value"], sum(flt(d.get("bal_val")) for d in data if isinstance(d, dict) and not d.get("is_total")), 2)

	def test_the_purchase_bills_add_up_to_the_days(self):
		start = getdate(nowdate()).replace(day=1)
		days = report("Resto Daily Purchases", from_date=str(start), to_date=nowdate(), view="Days")["result"]
		bills = report("Resto Daily Purchases", from_date=str(start), to_date=nowdate(), view="Bills")["result"]
		if not _rows(bills):
			return
		self.assertAlmostEqual(flt(_total(bills)["amount"]), flt(_total(days)["amount"]), 2)
		counted = sum(
			r.get("invoices", 0) + r.get("drawer_purchases", 0) + r.get("receipts", 0) + r.get("returns", 0) for r in _rows(days)
		)
		self.assertEqual(len(_rows(bills)), counted)
