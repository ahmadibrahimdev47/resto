"""Payment sources for the shift menu (D-310), equipment bought into an asset account (D-311), and the
manager's PIN and the reasons as settings (D-312).

bench --site test.resto run-tests --module resto.tests.test_payment_sources
"""

import json

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt, nowdate

from resto.resto import approval, drawer_cash, floor, shift, sources, staff_advance, today
from resto.tests import fixtures as fx
from resto.tests.test_drawer_cash import gl, safe_account
from resto.tests.test_floor_customers_shift import CASHIER
from resto.tests.test_staff_advance import advances_account, worker

FIELDS = (
	"require_pos_shift",
	"blind_shift_count",
	"main_safe_account",
	"staff_advance_account",
	"staff_advance_cap",
	"drawer_expense_cap",
	"drawer_expense_receipt",
	"drawer_purchase_cap",
	"require_manager_pin",
	"require_reasons",
	"asset_purchase",
)


def wallet_account():
	group = frappe.db.get_value("Account", {"company": fx.COMPANY, "root_type": "Asset", "is_group": 1, "account_name": "Current Assets"})
	return fx.account("Wallet Source Test", group, account_type="Bank")


def equipment_account():
	group = frappe.db.get_value("Account", {"company": fx.COMPANY, "root_type": "Asset", "is_group": 1, "account_name": "Fixed Assets"})
	return fx.account("Kitchen Equipment Test", group, account_type="Fixed Asset")


def expense_account():
	group = frappe.db.get_value("Account", {"company": fx.COMPANY, "account_name": "Indirect Expenses", "is_group": 1})
	return fx.account("Source Gas Test", group, account_type="Expense Account")


def set_rows(parentfield, doctype, rows):
	"""A child table of Resto Settings, written straight."""
	frappe.db.delete(doctype, {"parent": "Resto Settings", "parentfield": parentfield})
	for i, row in enumerate(rows, 1):
		frappe.get_doc({"doctype": doctype, "parent": "Resto Settings", "parenttype": "Resto Settings", "parentfield": parentfield, "idx": i, **row}).db_insert()
	frappe.clear_document_cache("Resto Settings", "Resto Settings")


class TestPaymentSources(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		fx.ensure_setup()
		cls.safe = safe_account()
		cls.wallet = wallet_account()
		cls.equipment = equipment_account()
		cls.gas = expense_account()
		cls.advances = advances_account()
		cls.worker = worker("Source Worker")
		frappe.db.commit()

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.flags.pop("resto_approvals", None)
		self._kept = {f: frappe.db.get_single_value("Resto Settings", f) for f in FIELDS}
		frappe.db.set_single_value(
			"Resto Settings",
			{
				"require_pos_shift": 0,
				"blind_shift_count": 0,
				"main_safe_account": self.safe,
				"staff_advance_account": self.advances,
				"staff_advance_cap": 0,
				"drawer_expense_cap": 0,
				"drawer_expense_receipt": 0,
				"drawer_purchase_cap": 0,
				"require_manager_pin": 1,
				"require_reasons": 1,
				"asset_purchase": 0,
			},
		)
		set_rows("drawer_expense_accounts", "Resto Expense Account", [])
		set_rows("asset_accounts", "Resto Expense Account", [])
		set_rows(
			"payment_sources",
			"Resto Payment Source",
			[
				{"label": "Drawer", "affects_drawer": 1},
				{"label": "Safe", "affects_drawer": 0, "account": self.safe},
				{"label": "Wallet", "affects_drawer": 0, "account": self.wallet},
			],
		)
		if frappe.db.exists("POS Profile User", {"parent": fx.PROFILE, "parenttype": "POS Profile"}) and not frappe.db.exists(
			"POS Profile User", {"parent": fx.PROFILE, "parenttype": "POS Profile", "user": CASHIER}
		):
			frappe.get_doc(
				{"doctype": "POS Profile User", "parent": fx.PROFILE, "parenttype": "POS Profile", "parentfield": "applicable_for_users", "user": CASHIER}
			).db_insert()
		frappe.db.sql("update `tabResto Shift` set status = 'Closed' where status = 'Open'")
		frappe.set_user(CASHIER)
		self.shift = shift.open_shift(json.dumps({"Cash": 500}))

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Resto Settings", self._kept)
		set_rows("payment_sources", "Resto Payment Source", [])
		set_rows("asset_accounts", "Resto Expense Account", [])
		frappe.flags.pop("resto_approvals", None)

	def expected_cash(self):
		doc = frappe.get_doc("Resto Shift", self.shift)
		return next(r["expected_amount"] for r in shift.compute(doc)["rows"] if r["mode_of_payment"] == "Cash")

	def settings(self, **values):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Resto Settings", values)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")
		frappe.set_user(CASHIER)

	def test_a_bill_offers_the_sources_methods_only(self):
		"""D-316: the drawer gives the cash method; a source with no method takes no bill payments."""
		self.assertEqual(sources.bill_modes(["Cash", "Credit Card"]), ["Cash"])
		set_rows("payment_sources", "Resto Payment Source", [])
		self.assertEqual(sources.bill_modes(["Cash", "Credit Card"]), ["Cash", "Credit Card"])

	def test_the_buttons_offer_the_listed_sources(self):
		doc = frappe.get_doc("Resto Shift", self.shift)
		self.assertEqual([s["label"] for s in sources.public(doc, sources.OUT)], ["Drawer", "Safe", "Wallet"])
		# A transfer moves money between the drawer and another place: never the drawer itself.
		self.assertEqual([s["label"] for s in sources.public(doc, sources.TRANSFER)], ["Safe", "Wallet"])
		self.assertEqual(sources.resolve(doc, sources.OUT, "Drawer").mode_of_payment, "Cash")
		self.assertRaises(frappe.ValidationError, sources.resolve, doc, sources.OUT, "Nowhere")
		# None listed: the drawer's cash method, and the main safe for transfers, as before.
		set_rows("payment_sources", "Resto Payment Source", [])
		doc = frappe.get_doc("Resto Shift", self.shift)
		self.assertEqual([s["key"] for s in sources.public(doc, sources.OUT)], ["Cash"])
		self.assertEqual([s["key"] for s in sources.public(doc, sources.TRANSFER)], [sources.SAFE])

	def test_an_expense_from_the_safe_leaves_the_drawer_alone(self):
		before = self.expected_cash()
		je = shift.add_expense(None, self.gas, 70, "Gas cylinder", source="Safe")
		by, _count = gl(je)
		self.assertAlmostEqual(flt(by[self.gas].debit), 70, 2)
		self.assertAlmostEqual(flt(by[self.safe].credit), 70, 2)
		self.assertAlmostEqual(self.expected_cash(), before, 2)
		row = next(e for e in frappe.get_doc("Resto Shift", self.shift).expenses if e.journal_entry == je)
		self.assertEqual((row.mode_of_payment, row.source, row.source_account), (None, "Safe", self.safe))
		# From the drawer the shift counts it, as before.
		shift.add_expense(None, self.gas, 30, "Gas", source="Drawer")
		self.assertAlmostEqual(self.expected_cash(), before - 30, 2)
		# An older screen sends the payment method: still the drawer.
		shift.add_expense("Cash", self.gas, 10, "Gas")
		self.assertAlmostEqual(self.expected_cash(), before - 40, 2)

	def test_goods_bought_from_the_wallet_enter_the_stock_not_the_drawer(self):
		before = self.expected_cash()
		pi = shift.cash_purchase(json.dumps([{"item_code": "RAW-BUN", "qty": 2, "amount": 10}]), source="Wallet")
		doc = frappe.get_doc("Purchase Invoice", pi)
		self.assertEqual((doc.cash_bank_account, doc.update_stock, doc.is_paid), (self.wallet, 1, 1))
		self.assertAlmostEqual(self.expected_cash(), before, 2)
		frappe.set_user("Administrator")
		from resto.resto.report.resto_daily_purchases import resto_daily_purchases as report

		bills = report.execute({"company": fx.COMPANY, "from_date": nowdate(), "to_date": nowdate(), "view": "Bills"})[1]
		row = next(b for b in bills if b.get("doc") == pi)
		self.assertNotEqual(row["kind"], "Cash Purchase from the Drawer")

	def test_an_advance_from_the_safe(self):
		before = self.expected_cash()
		je = staff_advance.add_advance(self.worker, 40, source="Safe")
		by, _count = gl(je)
		self.assertAlmostEqual(flt(by[self.advances].debit), 40, 2)
		self.assertAlmostEqual(flt(by[self.safe].credit), 40, 2)
		self.assertAlmostEqual(self.expected_cash(), before, 2)

	def test_transfers_with_and_without_the_pin(self):
		# The PIN on: a cashier needs a manager.
		self.assertRaises(approval.ApprovalRequired, drawer_cash.add_cash_in, drawer_cash.CHANGE, 50, "Cash", source="Wallet")
		self.settings(require_manager_pin=0)
		frappe.flags.pop("resto_approvals", None)
		before = self.expected_cash()
		je = drawer_cash.add_cash_in(drawer_cash.CHANGE, 50, "Cash", source="Wallet")
		by, _count = gl(je)
		self.assertAlmostEqual(flt(by[self.wallet].credit), 50, 2)
		self.assertAlmostEqual(self.expected_cash(), before + 50, 2)
		# Still logged: who did it, the amount, and that no PIN was asked.
		log = frappe.get_all(
			"Resto Approval Log", filters={"requested_by": CASHIER, "reference": self.shift}, fields=["approver", "amount", "details"], order_by="creation desc", limit=1
		)[0]
		self.assertEqual(log.approver, CASHIER)
		self.assertAlmostEqual(flt(log.amount), 50, 2)
		self.assertIn("No PIN asked", log.details)
		je = drawer_cash.cash_drop(20, "Cash", source="Safe")
		by, _count = gl(je)
		self.assertAlmostEqual(flt(by[self.safe].debit), 20, 2)
		self.assertAlmostEqual(self.expected_cash(), before + 30, 2)
		self.assertEqual(frappe.get_doc("Resto Shift", self.shift).cash_moves[-1].source, "Safe")

	def test_equipment_goes_to_the_asset_account(self):
		self.assertRaises(frappe.ValidationError, shift.asset_purchase, self.equipment, 300, "Safe", "Fridge")
		self.settings(asset_purchase=1, require_manager_pin=0)
		frappe.flags.pop("resto_approvals", None)
		self.assertIn(self.equipment, [a.name for a in shift.asset_accounts(fx.COMPANY)])
		before = self.expected_cash()
		je = shift.asset_purchase(self.equipment, 300, "Safe", "Fridge")
		by, _count = gl(je)
		self.assertAlmostEqual(flt(by[self.equipment].debit), 300, 2)
		self.assertAlmostEqual(flt(by[self.safe].credit), 300, 2)
		self.assertAlmostEqual(self.expected_cash(), before, 2)
		doc = frappe.get_doc("Resto Shift", self.shift)
		self.assertTrue(next(e for e in doc.expenses if e.journal_entry == je).is_asset)
		# Not an expense: the drawer's cap and the board's expenses leave it out.
		self.assertEqual(shift._spent(doc), 0)
		frappe.set_user("Administrator")
		board = today.get_overview("today", fx.COMPANY)
		self.assertNotIn(je, board["expenses"]["link"]["filters"]["name"][1])
		# Only a fixed asset account.
		frappe.set_user(CASHIER)
		self.assertRaises(frappe.ValidationError, shift.asset_purchase, self.gas, 10, "Safe", "Not an asset")

	def test_reasons_are_optional_when_the_setting_says(self):
		order = floor.create_order(order_type="Takeaway", customer_name="No Reason")
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": 1}]))
		self.assertRaises(frappe.ValidationError, floor.cancel_order, order, "")
		self.settings(require_reasons=0)
		floor.cancel_order(order, "")
		self.assertEqual(frappe.db.get_value("Resto Order", order, "status"), "Cancelled")

	def test_quick_cancel_from_the_card(self):
		"""D-320: an empty order with no reason, an unsent one as the settings ask, a sent one never."""
		empty = floor.create_order(order_type="Takeaway", customer_name="Empty Card")
		self.assertEqual(floor.quick_cancel_data(empty)["state"], "empty")
		floor.quick_cancel(empty)
		self.assertEqual(frappe.db.get_value("Resto Order", empty, ["status", "cancel_reason"]), ("Cancelled", "Empty order"))

		unsent = floor.create_order(order_type="Takeaway", customer_name="Unsent Card")
		floor.add_items(unsent, json.dumps([{"item_code": "DISH-FRIES", "qty": 2}]))
		data = floor.quick_cancel_data(unsent)
		self.assertEqual((data["state"], [i["qty"] for i in data["items"]]), ("unsent", [2]))
		self.assertRaises(frappe.ValidationError, floor.quick_cancel, unsent, "")
		self.settings(require_reasons=0)
		floor.quick_cancel(unsent, "")
		self.assertEqual(frappe.db.get_value("Resto Order", unsent, "status"), "Cancelled")

		sent = floor.create_order(order_type="Takeaway", customer_name="Sent Card")
		floor.add_items(sent, json.dumps([{"item_code": "DISH-FRIES", "qty": 1}]))
		floor.send_to_kitchen(sent)
		self.assertEqual(floor.quick_cancel_data(sent)["state"], "open")
		self.assertRaises(frappe.ValidationError, floor.quick_cancel, sent, "changed their mind")
		self.assertNotEqual(frappe.db.get_value("Resto Order", sent, "status"), "Cancelled")

	def test_the_settings_check_the_sources(self):
		frappe.set_user("Administrator")
		s = frappe.get_single("Resto Settings")
		s.set("payment_sources", [{"label": "Safe", "account": self.safe}, {"label": "Safe", "account": self.wallet}])
		self.assertRaises(frappe.ValidationError, s.validate_payment_sources)
		s.set("payment_sources", [{"label": "No Account"}])
		self.assertRaises(frappe.ValidationError, s.validate_payment_sources)
		s.set("payment_sources", [{"label": "Gas", "account": self.gas}])
		self.assertRaises(frappe.ValidationError, s.validate_payment_sources)
		s.set("payment_sources", [{"label": "Drawer", "affects_drawer": 1, "account": self.safe}])
		s.validate_payment_sources()
		self.assertIsNone(s.payment_sources[0].account)
		s.set("asset_accounts", [{"account": self.safe}])
		self.assertRaises(frappe.ValidationError, s.validate_payment_sources)

	def test_the_board_shows_voids_and_cancellations_as_their_report(self):
		from frappe.desk.query_report import run

		order = floor.create_order(order_type="Takeaway", customer_name="Board Cancel")
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": 1}]))
		floor.cancel_order(order, "Changed mind")
		frappe.set_user("Administrator")
		board = today.get_overview("today", fx.COMPANY)
		for key in ("voided", "cancelled_orders", "cancelled_bills"):
			with self.subTest(figure=key):
				link = board[key]["link"]
				data = [d for d in run(link["report"], filters=link["filters"], ignore_prepared_report=True)["result"] if isinstance(d, dict)]
				self.assertEqual(board[key]["count"], len(data))
		self.assertGreaterEqual(board["cancelled_orders"]["value"], 1)


class TestOneStore(IntegrationTestCase):
	"""A restaurant with one store, the kitchen (D-313): nothing needs a second warehouse."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		fx.ensure_setup()

	def setUp(self):
		frappe.set_user("Administrator")
		self._main = frappe.db.get_single_value("Resto Settings", "main_warehouse")
		frappe.db.set_single_value("Resto Settings", "main_warehouse", fx.KITCHEN)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")

	def tearDown(self):
		frappe.db.set_single_value("Resto Settings", "main_warehouse", self._main)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")

	def test_prep_and_forecast_work_from_the_kitchen_alone(self):
		from resto.resto.report.resto_prep_forecast import resto_prep_forecast as forecast

		recipe = frappe.db.get_value("Resto Recipe", {"item": "PREP-PATTY", "is_active": 1}, "name")
		prep = frappe.get_doc(
			{"doctype": "Resto Prep", "company": fx.COMPANY, "warehouse": fx.KITCHEN, "source_warehouse": fx.KITCHEN, "items": [{"recipe": recipe, "qty": 1}]}
		)
		prep.insert(ignore_permissions=True)
		self.assertFalse(prep.source_warehouse)
		self.assertRaises(frappe.ValidationError, prep.make_raw_material_transfer)
		f = forecast.prepare({"company": fx.COMPANY})
		self.assertEqual((f.kitchen, f.main), (fx.KITCHEN, None))
		forecast.execute({"company": fx.COMPANY, "view": "Ingredients"})
		from resto.resto.setup_check import SetupCheck

		frappe.db.set_single_value("Resto Settings", "main_warehouse", None)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")
		messages = [r["message"] for r in SetupCheck().run() if r["level"] == "error"]
		self.assertFalse([m for m in messages if "Main Store" in m])
		prep.delete(ignore_permissions=True)
