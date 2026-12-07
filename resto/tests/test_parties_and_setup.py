"""The customers and suppliers pages (D-334) and the item setup sheet (D-335).

bench --site test.resto run-tests --module resto.tests.test_parties_and_setup
"""

import json
import random

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt

from resto.resto import floor, items, parties, prices, shift
from resto.tests import fixtures as fx


def _stock_entry(purpose, rows):
	se = frappe.get_doc(
		{
			"doctype": "Stock Entry",
			"stock_entry_type": purpose,
			"company": fx.COMPANY,
			"items": [{"item_code": c, "qty": q, "s_warehouse": s, "t_warehouse": t, "conversion_factor": 1} for c, q, s, t in rows],
		}
	)
	se.insert(ignore_permissions=True)
	se.submit()
	return se


class TestParties(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		fx.ensure_setup()

	def setUp(self):
		frappe.set_user("Administrator")
		self._add = frappe.db.get_single_value("Resto Settings", "cashier_add_supplier")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Resto Settings", "cashier_add_supplier", self._add)

	def test_names_are_compared_written_plainly(self):
		self.assertEqual(parties.normalize("  أحمـد   مُحمّد "), parties.normalize("احمد محمد"))
		self.assertEqual(parties.normalize("فاطمة"), parties.normalize("فاطمه"))
		self.assertEqual(parties.normalize("مصطفى"), parties.normalize("مصطفي"))

	def test_customers_add_ask_correct_and_stop(self):
		frappe.set_user("cashier@resto.test")
		n = random.randint(1000, 9999)  # the test site keeps what each run made
		name = f"عميل اختبار الصفحة {n}"
		phone = f"010{n}0001"
		first = parties.add_customer(name, phone, "شارع ١")["customer"]
		self.assertEqual((first.customer_name, first.mobile_no), (name, phone))
		# The same phone is that customer, as on the floor.
		again = parties.add_customer("اسم آخر", phone)
		self.assertEqual((again["existing"], again["customer"].name), (1, first.name))
		# The same name written another way is asked first; «إضافة جديد على أي حال» adds.
		asked = parties.add_customer(f"عميل إختبار الصفحه {n}", f"010{n}0002")
		self.assertEqual([r.name for r in asked["same_name"]], [first.name])
		second = parties.add_customer(f"عميل إختبار الصفحه {n}", f"010{n}0002", force=1)["customer"]
		self.assertNotEqual(second.name, first.name)

		# Another customer's phone is refused with their name.
		with self.assertRaises(frappe.ValidationError) as e:
			parties.update_customer(second.name, f"عميل ثان {n}", phone)
		self.assertIn(name, str(e.exception))
		parties.update_customer(second.name, f"عميل ثان {n}", f"010{n}0003", "شارع ٢")
		self.assertEqual(frappe.db.get_value("Customer", second.name, ["customer_name", "resto_address"]), (f"عميل ثان {n}", "شارع ٢"))
		self.assertEqual([r.name for r in floor.search_customers(f"010{n}0003")], [second.name])
		self.assertFalse(floor.search_customers(f"010{n}0002"))  # the old phone no longer finds them

		listed = parties.get_customers(f"010{n}0003")
		self.assertEqual([r.name for r in listed["rows"]], [second.name])
		self.assertIn("owed", listed["rows"][0])
		# «إيقاف»: out of the lists and the floor's search, in «إظهار الموقوفين»; nothing deleted.
		parties.set_customer_disabled(second.name, 1)
		self.assertFalse(parties.get_customers(f"010{n}0003")["rows"])
		self.assertFalse(floor.search_customers(f"010{n}0003"))
		self.assertEqual([r.name for r in parties.get_customers(f"010{n}0003", disabled=1)["rows"]], [second.name])
		parties.set_customer_disabled(second.name, 0)
		self.assertTrue(parties.get_customers(f"010{n}0003")["rows"])
		# The walk-in customer is not listed, and cannot be stopped.
		walk_in = parties._walk_in()
		self.assertNotIn(walk_in, [r.name for r in parties.get_customers()["rows"]])
		self.assertRaises(frappe.ValidationError, parties.set_customer_disabled, walk_in, 1)

		s = parties.get_statement("Customer", first.name)
		self.assertEqual((s["opening"], s["closing"], s["rows"]), (0, 0, []))

	def test_suppliers_add_ask_lock_and_rights(self):
		frappe.set_user("Administrator")
		n = random.randint(1000, 9999)
		made = parties.add_supplier(f"مورد اختبار الصفحة {n}", f"010{n}0010")["supplier"]
		self.assertEqual(frappe.db.get_value("Supplier", made.name, "supplier_type"), "Individual")
		self.assertFalse(frappe.db.get_value("Supplier Group", frappe.db.get_value("Supplier", made.name, "supplier_group"), "is_group"))
		# Same name another way, or the same phone: asked first.
		self.assertTrue(parties.add_supplier(f"مورد إختبار الصفحه {n}")["same_name"])
		self.assertEqual([r.name for r in parties.add_supplier("اسم مختلف", f"010{n}0010")["same_name"]], [made.name])
		listed = parties.get_suppliers(f"مورد اختبار الصفحة {n}")["rows"]
		self.assertEqual((listed[0].name, listed[0].locked, listed[0].owed), (made.name, 0, 0))

		# The cash supplier is listed, locked.
		cash = shift._cash_supplier()
		self.assertRaises(frappe.ValidationError, parties.update_supplier, cash, "اسم")
		self.assertRaises(frappe.ValidationError, parties.set_supplier_disabled, cash, 1)
		parties.set_supplier_disabled(made.name, 1)
		self.assertFalse(parties.get_suppliers(f"مورد اختبار الصفحة {n}")["rows"])

		# A cashier adds one from «شراء بضاعة» only while Resto Settings allows it.
		frappe.db.set_single_value("Resto Settings", "cashier_add_supplier", 0)
		frappe.set_user("cashier@resto.test")
		self.assertRaises(frappe.PermissionError, parties.add_supplier, f"مورد من الكاشير {n}")
		self.assertRaises(frappe.PermissionError, parties.get_suppliers)
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Resto Settings", "cashier_add_supplier", 1)
		frappe.set_user("cashier@resto.test")
		self.assertTrue(parties.can_add_supplier())
		self.assertTrue(parties.add_supplier(f"مورد من الكاشير {n}")["supplier"].name)


class TestItemSetup(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		fx.ensure_setup()
		fx.item("RESTO-SETUP-RAW", "Kg", sales=0)
		fx.item("RESTO-SETUP-SVC", stock=0, sales=0)

	def setUp(self):
		frappe.set_user("Administrator")

	def test_raw_materials_with_warehouse_reorder_and_stock(self):
		code = "RESTO-SETUP-RAW"
		frappe.db.delete("Item Reorder", {"parent": code})
		frappe.db.delete("Item Default", {"parent": code})
		grid = prices.get_grid(code, kind="raw")
		row = next(i for i in grid["items"] if i.name == code)
		# Not sold: no prices; stocked: the kitchen's figures until it has a default warehouse.
		self.assertIsNone(row.prices)
		self.assertEqual((row.warehouse, row.reorder_level, row.reorder_other), (None, None, 0))
		self.assertNotIn("RESTO-SETUP-RAW", [i.name for i in prices.get_grid(code, kind="menu")["items"]])
		self.assertIn(fx.MAIN, grid["warehouses"])

		items.set_reorder(code, fx.KITCHEN, level=2, qty=5)
		# The warehouse and the level in one save: the row for the new warehouse; the kitchen's stays.
		out = prices.save_setup(json.dumps([{"item_code": code, "warehouse": fx.MAIN}, {"item_code": code, "level": 4, "qty": None}]))
		self.assertEqual((out["saved"], out["errors"]), ([code], []))
		self.assertEqual(frappe.db.get_value("Item Default", {"parent": code, "company": fx.COMPANY}, "default_warehouse"), fx.MAIN)
		rows = {r.warehouse: r for r in items.reorder_levels([code])[code]}
		self.assertEqual((rows[fx.MAIN].level, rows[fx.MAIN].qty, rows[fx.KITCHEN].level), (4, 4, 2))
		row = next(i for i in prices.get_grid(code, kind="raw")["items"] if i.name == code)
		self.assertEqual((row.warehouse, row.reorder_level, row.reorder_other), (fx.MAIN, 4, 1))

		# One item failing does not stop the others: a price on an item not sold.
		fx.receive(fx.KITCHEN, [("RAW-POTATO", 1, 20)])
		out = prices.save_setup(
			json.dumps(
				[
					{"item_code": code, "price_list": fx.PRICE_LIST, "rate": 10},
					{"item_code": "RAW-POTATO", "level": 3, "qty": 6},
				]
			)
		)
		self.assertEqual(out["saved"], ["RAW-POTATO"])
		self.assertEqual([e["item_code"] for e in out["errors"]], [code])
		self.assertFalse(frappe.db.exists("Item Price", {"item_code": code}))

		# Both emptied: the row for its warehouse goes.
		prices.save_setup(json.dumps([{"item_code": code, "level": None, "qty": None}]))
		self.assertNotIn(fx.MAIN, {r.warehouse for r in items.reorder_levels([code])[code]})
		# Not a stock item: no warehouse.
		out = prices.save_setup(json.dumps([{"item_code": "RESTO-SETUP-SVC", "warehouse": fx.MAIN}]))
		self.assertEqual(out["saved"], [])

	def test_suggested_level_from_what_was_used(self):
		code = "RESTO-SETUP-RAW"
		fx.receive(fx.KITCHEN, [(code, 20, 50)])
		before = prices.suggest_levels(json.dumps([{"item_code": code, "warehouse": fx.KITCHEN}]), 3).get(code, 0)
		_stock_entry("Material Issue", [(code, 6, fx.KITCHEN, None)])
		_stock_entry("Material Transfer", [(code, 2, fx.KITCHEN, fx.MAIN)])  # moved, not used
		after = prices.suggest_levels(json.dumps([{"item_code": code, "warehouse": fx.KITCHEN}]), 3)[code]
		self.assertAlmostEqual(flt(after) - flt(before), 6 / 30 * 3, 2)
		self.assertNotIn("RESTO-SETUP-SVC", prices.suggest_levels(json.dumps([{"item_code": "RESTO-SETUP-SVC", "warehouse": fx.KITCHEN}])))
