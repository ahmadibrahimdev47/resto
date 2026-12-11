"""Dishes with an open price (D-366): the cashier types the price, within the dish's highest one.

bench --site test.resto run-tests --module resto.tests.test_open_price
"""

import json

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt, nowdate

from resto.resto import approval, floor
from resto.resto.report.resto_voids_and_discounts.resto_voids_and_discounts import execute as voids
from resto.tests import fixtures as fx
from resto.tests.test_floor_customers_shift import CASHIER, MANAGER_USER, _manager

PIN = "4321"
FISH = "DISH-OPEN-FISH"
SETTINGS = {"require_pos_shift": 0, "require_manager_pin": 1, "open_price_items": 1}


class TestOpenPrice(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		fx.ensure_setup()
		_manager()
		fx.item(FISH, stock=0, group="Resto Food")  # no price on any list
		frappe.db.set_value("Item", FISH, {"resto_open_price": 1, "resto_open_price_max": 500})
		frappe.clear_document_cache("Item", FISH)

	def setUp(self):
		frappe.set_user(MANAGER_USER)
		approval.set_my_pin(PIN)
		frappe.set_user("Administrator")
		self._kept = {f: frappe.db.get_single_value("Resto Settings", f) for f in SETTINGS}
		self.settings(**SETTINGS)

	def tearDown(self):
		frappe.set_user("Administrator")
		self.settings(**self._kept)

	def settings(self, **values):
		frappe.db.set_single_value("Resto Settings", values)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")

	def order(self, *items, **kw):
		name = floor.create_order(order_type="Takeaway")
		if items:
			floor.add_items(name, json.dumps(list(items)), **kw)
		return name

	def lines(self, order):
		return frappe.get_doc("Resto Order", order).items

	def logs(self, order):
		return frappe.get_all("Resto Approval Log", filters={"reference": order}, fields=["amount", "approver", "details"])

	def on_menu(self):
		return next((i for i in floor.get_menu()["items"] if i["item_code"] == FISH), None)

	def test_on_the_menu_with_no_price_only_while_allowed(self):
		row = self.on_menu()
		self.assertEqual((row["open_price"], flt(row["open_price_max"]), row["rate"]), (1, 500, None))
		self.settings(open_price_items=0)
		self.assertIsNone(self.on_menu())
		with self.assertRaises(frappe.ValidationError):
			self.order({"item_code": FISH, "price": 100})

	def test_the_price_typed_is_the_lines_and_is_logged(self):
		frappe.set_user(CASHIER)
		order = self.order({"item_code": FISH, "qty": 2, "price": 180, "notes": "1.5 kg, grilled"})
		(row,) = self.lines(order)
		self.assertEqual((flt(row.rate), flt(row.amount), row.open_price_by), (180, 360, CASHIER))
		(log,) = self.logs(order)
		self.assertEqual((flt(log.amount), log.approver), (360, CASHIER))
		self.assertIn("1.5 kg, grilled", log.details)
		# Another one is another line: its price is its own.
		floor.add_items(order, json.dumps([{"item_code": FISH, "price": 90}]))
		self.assertEqual([flt(d.rate) for d in self.lines(order)], [180, 90])

	def test_the_price_stays_when_the_order_changes(self):
		order = self.order({"item_code": FISH, "price": 180})
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES"}]))
		doc = frappe.get_doc("Resto Order", order)
		doc.order_type = "Delivery"
		doc.customer_name, doc.address = "Guest", "Street 1"
		doc.flags.resto_api = True
		doc.save()
		self.assertEqual(flt(self.lines(order)[0].rate), 180)
		floor.update_line(order, self.lines(order)[0].name, step=1)
		row = self.lines(order)[0]
		self.assertEqual((flt(row.qty), flt(row.amount)), (2, 360))

	def test_above_the_highest_price_a_manager_approves(self):
		frappe.set_user(CASHIER)
		fish = {"item_code": FISH, "price": 650}
		with self.assertRaises(approval.ApprovalRequired):
			self.order(fish)
		order = self.order(fish, approver=MANAGER_USER, pin=PIN)
		self.assertEqual(flt(self.lines(order)[0].rate), 650)
		(log,) = self.logs(order)
		self.assertEqual(log.approver, MANAGER_USER)

	def test_a_price_is_needed_and_only_for_an_open_dish(self):
		for item in (
			{"item_code": FISH},
			{"item_code": FISH, "price": 0},
			{"item_code": FISH, "price": -5},
			{"item_code": "DISH-FRIES", "price": 1},
		):
			with self.subTest(item), self.assertRaises(frappe.ValidationError):
				self.order(item)

	def test_only_a_cashier_types_it(self):
		from unittest.mock import patch

		from resto.resto import open_price

		order = frappe.get_doc("Resto Order", self.order())
		with patch.object(open_price, "has_role", return_value=False), self.assertRaises(frappe.PermissionError):
			open_price.typed(order, {"item_code": FISH, "price": 100})

	def test_billed_at_the_price_typed_and_reported(self):
		order = self.order({"item_code": FISH, "price": 180, "notes": "1.5 kg"})
		bill = floor.get_bill(order)
		res = floor.settle(order, json.dumps([{"mode_of_payment": "Cash", "amount": bill["payable"]}]))
		si = frappe.get_doc("Sales Invoice", res["sales_invoice"])
		row = next(d for d in si.items if d.item_code == FISH)
		self.assertEqual(flt(row.rate), 180)
		self.assertIn("1.5 kg", row.description)
		self.assertFalse(frappe.db.exists("Item Price", {"item_code": FISH}))
		filters = {"company": fx.COMPANY, "from_date": nowdate(), "to_date": nowdate(), "type": "Open Price"}
		line = next(d for d in voids(filters)[1] if d.resto_order == order)
		self.assertEqual((flt(line.rate), line.typed_by), (180, "Administrator"))
