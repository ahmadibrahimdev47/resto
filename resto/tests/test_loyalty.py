"""Loyalty points (D-371): a registered customer earns them on a bill and pays with them later.

bench --site test.resto run-tests --module resto.tests.test_loyalty
"""

import json
import random

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, cint, flt, nowdate

from resto.resto import approval, floor, loyalty, shift
from resto.tests import fixtures as fx
from resto.tests.test_floor_customers_shift import CASHIER, MANAGER_USER, _manager

PIN = "4321"
FIELDS = ("require_pos_shift", "require_manager_pin", "loyalty_points", "loyalty_program", "loyalty_min_points", "loyalty_approval")


def expense_account():
	return frappe.db.get_single_value("Resto Settings", "waste_account")


class TestLoyalty(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		fx.ensure_setup()
		_manager()

	def setUp(self):
		frappe.set_user(MANAGER_USER)
		approval.set_my_pin(PIN)
		frappe.set_user("Administrator")
		frappe.flags.pop("resto_approvals", None)
		self._kept = {f: frappe.db.get_single_value("Resto Settings", f) for f in FIELDS}
		self.settings(require_pos_shift=0, require_manager_pin=1, loyalty_min_points=0, loyalty_approval=0)
		if frappe.db.exists("POS Profile User", {"parent": fx.PROFILE, "parenttype": "POS Profile"}) and not frappe.db.exists(
			"POS Profile User", {"parent": fx.PROFILE, "parenttype": "POS Profile", "user": CASHIER}
		):
			frappe.get_doc(
				{"doctype": "POS Profile User", "parent": fx.PROFILE, "parenttype": "POS Profile", "parentfield": "applicable_for_users", "user": CASHIER}
			).db_insert()
		# 1 point for each 10, worth 0.5.
		self.program = loyalty.create_program(10, 0.5, expense_account(), name=f"Points {frappe.generate_hash(length=8)}")
		self.guest = floor.add_customer(f"Points Guest {frappe.generate_hash(length=5)}", f"0108{random.randint(1000000, 9999999)}").name

	def tearDown(self):
		frappe.set_user("Administrator")
		self.settings(**self._kept)

	def settings(self, **values):
		frappe.db.set_single_value("Resto Settings", values)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")

	def order(self, qty=5, customer="guest"):
		order = floor.create_order(order_type="Takeaway", customer=self.guest if customer == "guest" else customer)
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": qty}]))  # 40 each
		return order

	def pay(self, order, points=0, cash=None, **kw):
		bill = floor.get_bill(order)
		value = points * flt((bill["loyalty"] or {}).get("value"))
		r = floor.settle(
			order,
			json.dumps([{"mode_of_payment": "Cash", "amount": flt(bill["payable"] - value, 2) if cash is None else cash}]),
			expected=bill["payable"],
			customer=bill["customer"],
			points=points,
			**kw,
		)
		return frappe.get_doc("Sales Invoice", r["sales_invoice"]), r

	def balance(self):
		return cint(
			frappe.db.sql("select sum(loyalty_points) from `tabLoyalty Point Entry` where customer = %s", self.guest)[0][0]
		)

	def earned(self, points=40):
		"""The guest holds this many points."""
		frappe.get_doc(
			{
				"doctype": "Loyalty Point Entry", "company": fx.COMPANY, "customer": self.guest, "loyalty_program": self.program,
				"invoice_type": "Sales Invoice", "loyalty_points": points, "purchase_amount": points * 10,
				"posting_date": nowdate(), "expiry_date": add_days(nowdate(), 90),
			}
		).insert()

	def test_a_bill_earns_and_the_next_one_is_paid_with_them(self):
		first, r = self.pay(self.order())
		points = int(flt(first.grand_total) / 10)
		self.assertGreater(points, 0)
		self.assertEqual((first.loyalty_program, self.balance()), (self.program, points))
		self.assertEqual((r["loyalty"]["earned"], r["loyalty"]["used"], r["loyalty"]["balance"]), (points, 0, points))
		self.assertEqual(frappe.db.get_value("Customer", self.guest, "loyalty_program"), self.program, "theirs from then on")

		order = self.order()
		offer = floor.get_bill(order)["loyalty"]
		self.assertEqual((offer["points"], offer["value"], offer["most"], offer["spend_per_point"]), (points, 0.5, points, 10))
		second, r = self.pay(order, points=points)
		worth = flt(points * 0.5)
		self.assertEqual((flt(second.loyalty_amount), flt(second.outstanding_amount), flt(second.change_amount)), (worth, 0, 0))
		posted = frappe.db.get_value(
			"GL Entry", {"voucher_no": second.name, "account": expense_account(), "is_cancelled": 0}, "debit"
		)
		self.assertEqual(flt(posted), worth)
		# The sale itself is whole: points pay, they are no discount.
		self.assertEqual(flt(second.grand_total), flt(first.grand_total))
		self.assertEqual(r["loyalty"]["used"], points)
		self.assertEqual(r["loyalty"]["balance"], self.balance())
		log = frappe.get_all("Resto Approval Log", filters={"reference": order}, fields=["amount"])
		self.assertEqual([flt(x.amount) for x in log], [worth])

	def test_the_walk_in_customer_and_points_off_take_no_part(self):
		order = self.order(customer=None)
		self.assertIsNone(floor.get_bill(order)["loyalty"])
		si, r = self.pay(order)
		self.assertFalse(si.loyalty_program)
		self.assertIsNone(r["loyalty"])
		self.settings(loyalty_points=0)
		order = self.order()
		self.assertIsNone(floor.get_bill(order)["loyalty"])
		self.assertFalse(self.pay(order)[0].loyalty_program)
		self.assertEqual(self.balance(), 0)

	def test_points_off_or_not_for_here_earn_nothing_for_one_who_has_the_program(self):
		self.pay(self.order())
		held = self.balance()
		self.assertGreater(held, 0)
		self.assertEqual(frappe.db.get_value("Customer", self.guest, "loyalty_program"), self.program)
		self.settings(loyalty_points=0)
		si, r = self.pay(self.order())
		self.assertFalse(frappe.db.get_value("Sales Invoice", si.name, "loyalty_program"))
		self.assertIsNone(r["loyalty"])
		self.assertEqual(self.balance(), held)
		# Their program has not started yet: not one to use here.
		self.settings(loyalty_points=1)
		frappe.db.set_value("Loyalty Program", self.program, "from_date", add_days(nowdate(), 5))
		self.assertFalse(self.pay(self.order())[0].loyalty_program)
		self.assertEqual(self.balance(), held)

	def test_never_more_points_than_held_or_than_the_bill(self):
		self.earned(40)
		self.assertRaises(frappe.ValidationError, self.pay, self.order(), points=41)
		self.assertRaises(frappe.ValidationError, self.pay, self.order(), points=-5)
		self.earned(5000)
		order = self.order(qty=1)
		bill = floor.get_bill(order)
		self.assertEqual(bill["loyalty"]["most"], int(bill["payable"] / 0.5))
		# The whole bill on points: no money at all.
		si, _r = self.pay(order, points=bill["loyalty"]["most"], cash=flt(bill["payable"] - bill["loyalty"]["most"] * 0.5, 2))
		self.assertEqual((flt(si.outstanding_amount), flt(si.change_amount)), (0, 0))
		self.assertEqual(frappe.db.get_value("Resto Order", order, "status"), "Paid")

	def test_the_payments_cover_what_the_points_leave(self):
		self.earned(40)
		order = self.order()
		self.assertRaises(frappe.ValidationError, self.pay, order, points=40, cash=100)
		payable = floor.get_bill(order)["payable"]
		si, _r = self.pay(order, points=40, cash=payable)  # 20 more than what is left
		self.assertEqual(flt(si.change_amount), 20)

	def test_least_points_and_the_managers_approval(self):
		self.earned(40)
		self.settings(loyalty_min_points=50)
		order = self.order()
		offer = floor.get_bill(order)["loyalty"]
		self.assertEqual((offer["points"], offer["most"], offer["min_points"]), (40, 0, 50))
		self.assertRaises(frappe.ValidationError, self.pay, order, points=10)
		self.settings(loyalty_min_points=0, loyalty_approval=1)
		frappe.set_user(CASHIER)
		self.assertTrue(floor.get_bill(order)["loyalty"]["needs_approval"])
		with self.assertRaises(approval.ApprovalRequired):
			self.pay(order, points=10)
		si, _r = self.pay(order, points=10, approver=MANAGER_USER, pin=PIN)
		self.assertEqual(flt(si.loyalty_amount), 5)

	def test_the_shift_and_the_reports_keep_points_apart_from_money(self):
		from resto.resto.report.resto_daily_sales.resto_daily_sales import paid_by_mode

		self.earned(40)
		frappe.db.sql("update `tabResto Shift` set status = 'Closed' where status = 'Open'")
		frappe.set_user(CASHIER)
		name = shift.open_shift(json.dumps({"Cash": 100}))
		order = self.order()
		payable = floor.get_bill(order)["payable"]
		si, _r = self.pay(order, points=40)
		data = shift.compute(frappe.get_doc("Resto Shift", name))
		cash = next(r for r in data["rows"] if r["mode_of_payment"] == "Cash")
		self.assertEqual(flt(cash["expected_amount"]), flt(100 + payable - 20, 2))
		s = data["summary"]
		self.assertEqual((s["points_count"], flt(s["points_total"]), flt(s["collected"])), (40, 20, flt(payable - 20, 2)))
		self.assertEqual([flt(i["on_account"]) for i in data["invoices"]], [0])
		self.assertEqual(shift.shift_print_data(name)["points"], {"count": 40, "amount": 20})
		frappe.set_user("Administrator")
		paid = paid_by_mode([frappe._dict(name=si.name, change_amount=0)])[si.name]
		self.assertEqual((flt(paid["Cash"]), flt(paid[loyalty.LABEL])), (flt(payable - 20, 2), 20))

	def test_a_return_takes_back_what_the_bill_earned_and_not_what_was_used(self):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		self.earned(40)
		si, _r = self.pay(self.order(), points=10)
		self.assertGreater(self.balance(), 30)
		ret = make_sales_return(si.name)
		ret.insert()
		ret.submit()
		self.assertFalse(ret.loyalty_program)
		self.assertEqual(self.balance(), 30)
		ret.cancel()
		self.assertGreater(self.balance(), 30)

	def returned(self, si, qty=None, cash=None):
		"""A return as the desk form sends it: the payment row filled with the whole amount again."""
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		ret = make_sales_return(si.name)
		if qty:
			for d in ret.items:
				d.qty = -qty
			ret.calculate_taxes_and_totals()
		ret.set("payments", [{"mode_of_payment": "Cash", "amount": -cash if cash else flt(ret.rounded_total or ret.grand_total)}])
		ret.insert()
		ret.submit()
		ret.reload()
		return ret

	def cash_back(self, ret):
		"""What left the drawer's account, by the ledger."""
		account = frappe.db.get_value("Sales Invoice Payment", {"parent": ret.return_against}, "account")
		return flt(
			frappe.db.sql(
				"select sum(credit) - sum(debit) from `tabGL Entry` where voucher_no = %s and account = %s and is_cancelled = 0",
				(ret.name, account),
			)[0][0],
			2,
		)

	def test_what_was_paid_with_points_is_never_refunded_as_cash(self):
		self.earned(40)
		si, _r = self.pay(self.order(), points=10)  # worth 5
		total = flt(si.rounded_total or si.grand_total)
		ret = self.returned(si)
		self.assertEqual(-sum(flt(p.amount) for p in ret.payments), flt(total - 5, 2))
		self.assertEqual(self.cash_back(ret), flt(total - 5, 2))
		self.assertEqual(flt(ret.outstanding_amount), -5, "credit on the customer's account")

	def test_returns_in_parts_pay_back_no_more_than_the_bill_received(self):
		self.earned(40)
		si, _r = self.pay(self.order(qty=4), points=10)
		total = flt(si.rounded_total or si.grand_total)
		first, second = self.returned(si, qty=2), self.returned(si, qty=2)
		self.assertEqual(self.cash_back(first), -flt(first.rounded_total or first.grand_total), "covered by the money received")
		self.assertEqual(self.cash_back(second), flt(total - 5 - self.cash_back(first), 2))

	def test_a_lower_refund_and_a_bill_with_no_points_stay_as_they_are(self):
		self.earned(40)
		si, _r = self.pay(self.order(), points=10)
		self.assertEqual(self.cash_back(self.returned(si, cash=50)), 50)
		si, _r = self.pay(self.order(), cash=500)  # with change
		self.assertGreater(flt(si.change_amount), 0)
		self.assertEqual(self.cash_back(self.returned(si)), flt(si.rounded_total or si.grand_total))

	def test_a_bill_on_account_is_not_refunded_as_cash(self):
		was = frappe.db.get_value("POS Profile", fx.PROFILE, "allow_partial_payment")
		self.addCleanup(lambda: frappe.db.set_value("POS Profile", fx.PROFILE, "allow_partial_payment", was))
		frappe.db.set_value("POS Profile", fx.PROFILE, "allow_partial_payment", 1)
		si, _r = self.pay(self.order(), cash=50, on_account=1)
		self.assertGreater(flt(si.outstanding_amount), 0)
		self.assertEqual(self.cash_back(self.returned(si)), 50)

	def test_a_cancelled_bill_gives_the_points_back(self):
		self.earned(40)
		si, _r = self.pay(self.order(), points=10)
		si.reload()
		si.cancel()
		self.assertEqual(self.balance(), 40)

	def test_the_program_is_made_from_three_answers(self):
		p = frappe.get_doc("Loyalty Program", self.program)
		self.assertEqual((flt(p.conversion_factor), flt(p.collection_rules[0].collection_factor), p.company), (0.5, 10, fx.COMPANY))
		s = frappe.get_doc("Resto Settings")
		self.assertEqual((s.loyalty_program, cint(s.loyalty_points)), (self.program, 1))
		self.assertIsNone(loyalty.problem(s))
		for spend, value in ((0, 1), (10, 0), (10, 10)):
			self.assertRaises(frappe.ValidationError, loyalty.create_program, spend, value, expense_account(), name="Bad Points")
		frappe.db.set_value("Loyalty Program", self.program, "expense_account", None)
		self.assertIn(self.program, loyalty.problem(s))
