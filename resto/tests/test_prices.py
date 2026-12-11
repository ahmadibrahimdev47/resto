"""Prices by order type (D-298) and the price grid (D-299).

bench --site test.resto run-tests --module resto.tests.test_prices
"""

import json

import frappe
from frappe.tests import IntegrationTestCase

from resto.resto import floor, pricing, prices
from resto.tests import fixtures as fx

DELIVERY = "Resto Test Delivery Prices"
TAKEAWAY = "Resto Test Takeaway Prices"
BUYING = "Resto Test Buying Only"
STOCK = ("auto_insert_price_list_rate_if_missing", "update_existing_price_list_rate", "update_price_list_based_on")


class TestPrices(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		fx.ensure_setup()
		currency = frappe.db.get_value("Price List", fx.PRICE_LIST, "currency")
		for name, selling in ((DELIVERY, 1), (TAKEAWAY, 1), (BUYING, 0)):
			fx.doc("Price List", name, price_list_name=name, currency=currency, selling=selling, buying=1 - selling, enabled=1)

	def setUp(self):
		frappe.set_user("Administrator")
		self._shift = frappe.db.get_single_value("Resto Settings", "require_pos_shift")
		frappe.db.set_single_value("Resto Settings", "require_pos_shift", 0)
		frappe.db.delete("Item Price", {"price_list": ("in", (DELIVERY, TAKEAWAY))})
		fx.doc("Item Price", item_code="DISH-FRIES", price_list=DELIVERY, price_list_rate=50)
		self.map(delivery=DELIVERY, takeaway=TAKEAWAY)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Resto Settings", "require_pos_shift", self._shift)
		self.map()

	def map(self, dine_in=None, takeaway=None, delivery=None):
		for field, value in (("dine_in_price_list", dine_in), ("takeaway_price_list", takeaway), ("delivery_price_list", delivery)):
			frappe.db.set_single_value("Resto Settings", field, value)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")

	def order(self, order_type):
		args = {"order_type": order_type}
		if order_type == "Dine In":
			args.update(table="T4", guests=2)
			for name in frappe.get_all("Resto Order", filters={"resto_table": "T4", "status": ("in", ("Open", "Bill Requested"))}, pluck="name"):
				frappe.db.set_value("Resto Order", name, "status", "Cancelled")
		else:
			args.update(customer_name="Price Guest", address="Street 1")
		order = floor.create_order(**args)
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": 2}, {"item_code": "DRK-COLA", "qty": 1}]))
		return order

	def rates(self, order):
		return {d.item_code: d.rate for d in frappe.get_doc("Resto Order", order).items}

	# ------------------------------------------------------------------ prices by order type (D-298)

	def test_each_order_type_prices_from_its_list_else_the_base(self):
		order = self.order("Takeaway")
		self.assertEqual(frappe.db.get_value("Resto Order", order, "price_list"), TAKEAWAY)
		self.assertEqual(self.rates(order), {"DISH-FRIES": 40, "DRK-COLA": 25})  # nothing in its list: base

		self.map(delivery=DELIVERY)
		order = self.order("Dine In")
		self.assertEqual(frappe.db.get_value("Resto Order", order, "price_list"), fx.PRICE_LIST)
		self.assertEqual(self.rates(order), {"DISH-FRIES": 40, "DRK-COLA": 25})

	def test_a_changed_order_type_reprices_every_line_and_the_invoice_bills_those_prices(self):
		order = self.order("Takeaway")
		floor.send_to_kitchen(order)  # sent lines take the new price too
		doc = frappe.get_doc("Resto Order", order)
		doc.order_type = "Delivery"
		doc.save()
		self.assertEqual(doc.price_list, DELIVERY)
		self.assertEqual(self.rates(order), {"DISH-FRIES": 50, "DRK-COLA": 25})  # cola: from the base list
		self.assertEqual(frappe.get_doc("Resto Order", order).net_total, 125)

		bill = floor.get_bill(order)
		result = floor.settle(order, json.dumps([{"mode_of_payment": "Cash", "amount": bill["payable"]}]))
		si = frappe.get_doc("Sales Invoice", result["sales_invoice"])
		# The header keeps the POS Profile's list (ERPNext sets it on every save); the rates are the order's.
		fries = next(d for d in si.items if d.item_code == "DISH-FRIES")
		self.assertEqual((fries.price_list_rate, fries.rate), (50, 50))

	def test_billing_writes_nothing_on_a_price_list(self):
		# A manager (here Administrator) may write Item Prices, so ERPNext would.
		kept = {f: frappe.db.get_single_value("Stock Settings", f) for f in STOCK}
		self.addCleanup(self.stock, **kept)
		self.stock(auto_insert_price_list_rate_if_missing=1, update_existing_price_list_rate=1, update_price_list_based_on="Rate")
		fee = frappe.db.get_single_value("Resto Settings", "delivery_fee_item")
		frappe.db.delete("Item Price", {"item_code": fee})
		order = self.order("Delivery")  # fries at 50 from its own list: 40 on the POS Profile's
		floor.set_delivery(order, delivery_fee=30)

		def prices():
			rows = frappe.get_all("Item Price", filters={"item_code": ("in", ("DISH-FRIES", "DRK-COLA", fee))}, fields=["name", "price_list_rate"])
			return {r.name: r.price_list_rate for r in rows}

		before = prices()
		frappe.clear_messages()
		floor.send_to_kitchen(order)
		bill = floor.get_bill(order)
		self.assertEqual(prices(), before)  # the bill shown, then the bill paid
		result = floor.settle(order, json.dumps([{"mode_of_payment": "Cash", "amount": bill["payable"]}]))
		self.assertEqual(prices(), before)
		self.assertFalse([m for m in frappe.message_log if fee in str(m.get("message"))])
		rates = {d.item_code: d.rate for d in frappe.get_doc("Sales Invoice", result["sales_invoice"]).items}
		self.assertEqual((rates["DISH-FRIES"], rates[fee]), (50, 30))

	def stock(self, **values):
		frappe.db.set_single_value("Stock Settings", values)
		frappe.clear_document_cache("Stock Settings", "Stock Settings")

	def test_the_menu_shows_each_order_types_own_price(self):
		menu = floor.get_menu()
		fries = next(i for i in menu["items"] if i["item_code"] == "DISH-FRIES")
		cola = next(i for i in menu["items"] if i["item_code"] == "DRK-COLA")
		self.assertEqual((fries["rate"], fries["rates"]), (40, {"Delivery": 50}))
		self.assertEqual(cola["rates"], {})

	def test_a_list_must_be_an_enabled_selling_list(self):
		settings = frappe.get_doc("Resto Settings")
		settings.delivery_price_list = BUYING
		self.assertRaisesRegex(frappe.ValidationError, "not a selling", settings.validate_price_lists)
		self.assertIn("not a selling", pricing.price_list_problem(BUYING, fx.PRICE_LIST))
		self.assertIsNone(pricing.price_list_problem(DELIVERY, fx.PRICE_LIST))

	# ------------------------------------------------------------------ the price grid (D-299)

	def grid_row(self, code="DISH-FRIES"):
		grid = prices.get_grid(search=code)
		return grid, next(i for i in grid["items"] if i.name == code)

	def test_the_grid_has_a_column_per_list_and_a_row_per_dish(self):
		grid, fries = self.grid_row()
		cols = {c["price_list"]: c for c in grid["columns"]}
		self.assertEqual(set(cols), {fx.PRICE_LIST, TAKEAWAY, DELIVERY})
		self.assertEqual((cols[fx.PRICE_LIST]["base"], cols[fx.PRICE_LIST]["types"]), (1, ["Dine In"]))
		self.assertEqual(cols[DELIVERY]["types"], ["Delivery"])
		self.assertEqual(fries.prices, {fx.PRICE_LIST: 40, TAKEAWAY: None, DELIVERY: 50})

	def test_the_grid_sets_changes_and_clears_prices(self):
		done = prices.save_prices(
			json.dumps(
				[
					{"item_code": "DISH-FRIES", "price_list": TAKEAWAY, "rate": 45},
					{"item_code": "DISH-FRIES", "price_list": DELIVERY, "rate": 55},
				]
			)
		)
		self.assertEqual(done, {"set": 2, "removed": 0})
		self.assertEqual(self.grid_row()[1].prices, {fx.PRICE_LIST: 40, TAKEAWAY: 45, DELIVERY: 55})
		row = frappe.get_all("Item Price", filters={"item_code": "DISH-FRIES", "price_list": TAKEAWAY}, fields=["selling", "uom"])
		self.assertEqual(len(row), 1)
		self.assertEqual((row[0].selling, row[0].uom), (1, frappe.db.get_value("Item", "DISH-FRIES", "stock_uom")))
		self.assertEqual(self.rates(self.order("Takeaway"))["DISH-FRIES"], 45)

		# Cleared: the dish sells at the base price again.
		done = prices.save_prices(json.dumps([{"item_code": "DISH-FRIES", "price_list": DELIVERY, "rate": None}]))
		self.assertEqual(done, {"set": 0, "removed": 1})
		self.assertEqual(pricing.order_rate("DISH-FRIES", DELIVERY, fx.PRICE_LIST), 40)
		# The base list keeps a price, and only the grid's lists are written.
		self.assertRaisesRegex(
			frappe.ValidationError, "base price list", prices.save_prices, json.dumps([{"item_code": "DISH-FRIES", "price_list": fx.PRICE_LIST, "rate": ""}])
		)
		self.assertRaises(
			frappe.ValidationError, prices.save_prices, json.dumps([{"item_code": "DISH-FRIES", "price_list": BUYING, "rate": 1}])
		)
		self.assertRaises(
			frappe.ValidationError, prices.save_prices, json.dumps([{"item_code": "DISH-FRIES", "price_list": TAKEAWAY, "rate": -1}])
		)
		self.assertEqual(pricing.item_price("DISH-FRIES", fx.PRICE_LIST), 40)

	def test_only_a_manager_sees_or_changes_the_grid(self):
		for user in ("cashier@resto.test", "waiter@resto.test", "kitchen@resto.test"):
			with self.subTest(user=user):
				frappe.set_user(user)
				self.assertFalse(prices.can_edit())
				self.assertRaises(frappe.PermissionError, prices.get_grid)
				self.assertRaises(
					frappe.PermissionError,
					prices.save_prices,
					json.dumps([{"item_code": "DISH-FRIES", "price_list": TAKEAWAY, "rate": 1}]),
				)
				frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists("Item Price", {"item_code": "DISH-FRIES", "price_list": TAKEAWAY}))
		page = {r.role for r in frappe.get_doc("Page", "resto-prices").roles}
		self.assertIn("Resto Manager", page)
		self.assertFalse(page & {"Resto Cashier", "Resto Waiter", "Resto Kitchen", "Resto Host"})
