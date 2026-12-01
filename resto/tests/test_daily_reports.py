"""Daily sales (D-301), daily purchases (D-302) and the orders register (D-303).

bench --site test.resto run-tests --module resto.tests.test_daily_reports
"""

import json

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, flt, nowdate

from resto.resto import floor, shift
from resto.resto.report.resto_daily_purchases import resto_daily_purchases as purchases
from resto.resto.report.resto_daily_sales import resto_daily_sales as sales
from resto.resto.report.resto_daily_sales.resto_daily_sales import key
from resto.tests import fixtures as fx
from resto.tests.test_floor_customers_shift import CASHIER, _manager
from resto.tests.test_role_links import user_with

SUPPLIER = "Resto Daily Reports Supplier"


def today_row(data):
	return next(d for d in data if not d.get("is_total"))


class TestDailySales(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		fx.ensure_setup()

	def setUp(self):
		frappe.set_user("Administrator")
		self._shift = frappe.db.get_single_value("Resto Settings", "require_pos_shift")
		frappe.db.set_single_value("Resto Settings", "require_pos_shift", 0)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")
		self.base = {"company": fx.COMPANY, "from_date": nowdate(), "to_date": nowdate()}

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Resto Settings", "require_pos_shift", self._shift)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")

	def day(self):
		return today_row(sales.execute({**self.base, "view": "Days", "payments": 1})[1])

	def qty(self, item_code, show="Qty"):
		rows = sales.execute({**self.base, "view": "Items by Day", "show": show, "item_code": item_code})[1]
		row = next((r for r in rows if r.get("item_code") == item_code), None)
		return flt(row.get(key(nowdate()))) if row else 0

	def pay(self, order, lines=None):
		bill = floor.get_bill(order, json.dumps(lines) if lines else None)
		result = floor.settle(
			order, json.dumps([{"mode_of_payment": "Cash", "amount": bill["payable"]}]), json.dumps(lines) if lines else None
		)
		return frappe.get_doc("Sales Invoice", result["sales_invoice"])

	def test_an_order_paid_in_two_bills_is_one_order_and_a_return_is_taken_off(self):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		before, fries_before = self.day(), self.qty("DISH-FRIES")
		order = floor.create_order(order_type="Takeaway", customer_name="Daily Guest")
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": 2}, {"item_code": "DRK-COLA", "qty": 1}]))
		fries = next(d.name for d in frappe.get_doc("Resto Order", order).items if d.item_code == "DISH-FRIES")
		first = self.pay(order, {fries: 1})
		second = self.pay(order)
		after = self.day()
		self.assertEqual((after["orders"] - before["orders"], after["bills"] - before["bills"]), (1, 2))
		self.assertAlmostEqual(after["net_sales"] - before["net_sales"], flt(first.base_net_total) + flt(second.base_net_total), 2)
		self.assertAlmostEqual(self.qty("DISH-FRIES") - fries_before, 2, 6)

		ret = make_sales_return(second.name)
		ret.insert(ignore_permissions=True)
		ret.submit()
		after = self.day()
		self.assertEqual((after["orders"] - before["orders"], after["returns"] - before["returns"]), (1, 1))
		self.assertAlmostEqual(after["net_sales"] - before["net_sales"], flt(first.base_net_total), 2)
		self.assertAlmostEqual(self.qty("DISH-FRIES") - fries_before, 1, 6)  # the returned one is taken off

	def test_the_net_sales_of_a_day_tie_to_the_invoices_and_the_items(self):
		order = floor.create_order(order_type="Takeaway", customer_name="Daily Tie")
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": 1}]))
		self.pay(order)
		day = self.day()
		invoices = frappe.db.sql(
			"""select count(*), sum(base_net_total) from `tabSales Invoice`
			where docstatus = 1 and company = %s and posting_date = %s and is_return = 0""",
			(fx.COMPANY, nowdate()),
		)[0]
		returns = frappe.db.sql(
			"""select sum(base_net_total) from `tabSales Invoice`
			where docstatus = 1 and company = %s and posting_date = %s and is_return = 1""",
			(fx.COMPANY, nowdate()),
		)[0][0]
		self.assertEqual(day["bills"], invoices[0])
		self.assertAlmostEqual(day["net_sales"], flt(invoices[1]) + flt(returns), 2)
		# Items by day, in amounts: the lines of the day (packaging left out) add up to the same net sales
		# when no packaging was sold; at least they never exceed it.
		rows = sales.execute({**self.base, "view": "Items by Day", "show": "Net Sales"})[1]
		total = next(r for r in rows if r.get("is_total"))
		self.assertLessEqual(flt(total["total"]), flt(day["net_sales"]) + 0.01)

	def test_every_day_of_the_period_is_a_row_and_a_long_matrix_is_refused(self):
		start = add_days(nowdate(), -6)
		data = sales.execute({**self.base, "from_date": start, "view": "Days"})[1]
		self.assertEqual(len([d for d in data if not d.get("is_total")]), 7)
		self.assertTrue(data[-1]["is_total"])
		self.assertRaises(
			frappe.ValidationError, sales.execute, {**self.base, "from_date": add_days(nowdate(), -70), "view": "Items by Day"}
		)

	def test_each_mode_of_payment_less_the_change_adds_up_to_what_was_collected(self):
		before = self.day()
		order = floor.create_order(order_type="Takeaway", customer_name="Daily Drawer")
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": 2}]))
		bill = floor.get_bill(order)
		paid = [{"mode_of_payment": "Card", "amount": 10}, {"mode_of_payment": "Cash", "amount": flt(bill["payable"]) - 10 + 50}]
		si = frappe.get_doc("Sales Invoice", floor.settle(order, json.dumps(paid))["sales_invoice"])
		self.assertAlmostEqual(flt(si.change_amount), 50, 2)
		after = self.day()
		cash, card = sales.mode_field("Cash"), sales.mode_field("Card")
		self.assertAlmostEqual(flt(after.get(cash)) - flt(before.get(cash)), flt(bill["payable"]) - 10, 2)  # the change went back
		self.assertAlmostEqual(flt(after.get(card)) - flt(before.get(card)), 10, 2)
		self.assertAlmostEqual(after["collected"] - before["collected"], flt(bill["payable"]), 2)
		# Turned off, the page sends no payments key at all (a Check at 0 is left out): no column per mode.
		for off in ({}, {"payments": 0}):
			columns, data = sales.execute({**self.base, "view": "Days", **off})[:2]
			self.assertNotIn(cash, today_row(data))
			self.assertNotIn(cash, [c["fieldname"] for c in columns])

	def test_the_orders_register_ties_to_the_daily_sales(self):
		from resto.resto.report.resto_orders_register import resto_orders_register as register

		order = floor.create_order(order_type="Takeaway", customer_name="Register Split")
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": 2}]))
		fries = frappe.get_doc("Resto Order", order).items[0].name
		first = self.pay(order, {fries: 1})
		second = self.pay(order)
		cancelled = floor.create_order(order_type="Takeaway", customer_name="Register Cancelled")
		floor.add_items(cancelled, json.dumps([{"item_code": "DRK-COLA", "qty": 1}]))
		floor.cancel_order(cancelled, "Guest left")

		day = self.day()
		orders = register.execute({**self.base, "view": "Orders"})[1]
		bills = register.execute({**self.base, "view": "Invoices"})[1]
		total = lambda rows: next(r for r in rows if r.get("is_total"))  # noqa: E731
		# Every bill of the day, in either view, adds up to what the day collected.
		self.assertAlmostEqual(flt(total(bills)["grand_total"]), day["collected"], 2)
		self.assertAlmostEqual(flt(total(orders)["grand_total"]), day["collected"], 2)
		self.assertEqual(len([r for r in bills if not r.get("is_total")]), day["bills"] + day["returns"])

		split = next(r for r in orders if r.get("order") == order)
		self.assertEqual(sorted(split["invoices"].split(", ")), sorted([first.name, second.name]))
		self.assertAlmostEqual(split["grand_total"], flt(first.rounded_total or first.grand_total) + flt(second.rounded_total or second.grand_total), 2)
		self.assertAlmostEqual(split["items"], 2, 6)
		gone = next(r for r in orders if r.get("order") == cancelled)
		self.assertEqual((gone["invoices"], gone["grand_total"]), ("", 0))
		self.assertEqual([r["order"] for r in register.execute({**self.base, "status": "Cancelled"})[1] if r.get("order") == cancelled], [cancelled])
		# Each bill once, with its order.
		self.assertEqual({r["order"] for r in bills if r.get("invoice") in (first.name, second.name)}, {order})

	def test_a_bill_with_no_order_is_an_order_of_its_own(self):
		from resto.resto.report.resto_orders_register import resto_orders_register as register

		order = floor.create_order(order_type="Takeaway", customer_name="Register Counter")
		floor.add_items(order, json.dumps([{"item_code": "DRK-COLA", "qty": 1}]))
		si = self.pay(order)
		before = self.day()
		# As if it were sold at the counter, with no order behind it.
		frappe.db.set_value("Sales Invoice", si.name, "resto_order", None, update_modified=False)
		after = self.day()
		self.assertEqual(after["orders"], before["orders"])  # still an order: its own
		row = next(r for r in register.execute({**self.base, "view": "Orders"})[1] if r.get("invoices") == si.name)
		self.assertEqual(row["order"], "")
		self.assertAlmostEqual(row["grand_total"], flt(si.rounded_total or si.grand_total), 2)

	def test_sales_analysis_counts_orders_beside_bills(self):
		from resto.resto.report.resto_sales_analysis import resto_sales_analysis

		data = resto_sales_analysis.execute({**self.base, "group_by": "Day"})[1]
		self.assertTrue(all("orders" in d for d in data))
		self.assertEqual(sum(d["orders"] for d in data), self.day()["orders"])


class TestDailyPurchases(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		fx.ensure_setup()
		_manager()
		group = frappe.db.get_value("Supplier Group", {"is_group": 0}, "name") or "All Supplier Groups"
		fx.doc("Supplier", SUPPLIER, supplier_name=SUPPLIER, supplier_group=group)

	def setUp(self):
		frappe.set_user("Administrator")
		self._kept = {f: frappe.db.get_single_value("Resto Settings", f) for f in ("require_pos_shift", "blind_shift_count", "drawer_purchase_cap")}
		frappe.db.set_single_value("Resto Settings", {"require_pos_shift": 0, "blind_shift_count": 0, "drawer_purchase_cap": 0})
		frappe.clear_document_cache("Resto Settings", "Resto Settings")
		self.base = {"company": fx.COMPANY, "from_date": nowdate(), "to_date": nowdate(), "supplier": SUPPLIER}
		self.cancel_mine()

	def tearDown(self):
		frappe.set_user("Administrator")
		self.cancel_mine()
		frappe.db.set_single_value("Resto Settings", self._kept)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")

	def cancel_mine(self):
		"""This supplier's purchases of other runs, so each test starts from nothing bought today."""
		for doctype in ("Purchase Invoice", "Purchase Receipt"):
			for name in frappe.get_all(doctype, filters={"supplier": SUPPLIER, "docstatus": 1}, pluck="name", order_by="creation desc"):
				frappe.get_doc(doctype, name).cancel()

	def receipt(self, item_code, qty, rate):
		pr = frappe.get_doc(
			{
				"doctype": "Purchase Receipt",
				"company": fx.COMPANY,
				"supplier": SUPPLIER,
				"set_warehouse": fx.KITCHEN,
				"items": [{"item_code": item_code, "qty": qty, "rate": rate, "warehouse": fx.KITCHEN}],
			}
		)
		pr.insert(ignore_permissions=True)
		pr.submit()
		return pr

	def invoice(self, item_code, qty, rate):
		pi = frappe.get_doc(
			{
				"doctype": "Purchase Invoice",
				"company": fx.COMPANY,
				"supplier": SUPPLIER,
				"update_stock": 1,
				"set_warehouse": fx.KITCHEN,
				"items": [{"item_code": item_code, "qty": qty, "rate": rate, "warehouse": fx.KITCHEN}],
			}
		)
		pi.insert(ignore_permissions=True)
		pi.submit()
		return pi

	def drawer_purchase(self):
		if frappe.db.exists("POS Profile User", {"parent": fx.PROFILE, "parenttype": "POS Profile"}) and not frappe.db.exists(
			"POS Profile User", {"parent": fx.PROFILE, "parenttype": "POS Profile", "user": CASHIER}
		):
			frappe.get_doc(
				{"doctype": "POS Profile User", "parent": fx.PROFILE, "parenttype": "POS Profile", "parentfield": "applicable_for_users", "user": CASHIER}
			).db_insert()
		frappe.db.sql("update `tabResto Shift` set status = 'Closed' where status = 'Open'")
		frappe.set_user(CASHIER)
		shift.open_shift(json.dumps({"Cash": 500}))
		name = shift.cash_purchase(json.dumps([{"item_code": "RAW-BEEF", "qty": 0.5, "amount": 150}]), "Cash", supplier=SUPPLIER)
		frappe.set_user("Administrator")
		return name

	def ledger(self, vouchers):
		return frappe.db.sql(
			"""select sum(actual_qty), sum(stock_value_difference) from `tabStock Ledger Entry`
			where is_cancelled = 0 and voucher_no in %s""",
			[tuple(vouchers)],
		)[0]

	def test_each_line_bought_once_tied_to_the_stock_ledger(self):
		from erpnext.stock.doctype.purchase_receipt.purchase_receipt import make_purchase_invoice

		pr = self.receipt("RAW-POTATO", 10, 20)
		billed = make_purchase_invoice(pr.name)
		billed.items[0].qty = 6  # 4 kg not billed yet
		billed.insert(ignore_permissions=True)
		billed.submit()
		pi = self.invoice("RAW-BUN", 20, 5)
		drawer = self.drawer_purchase()

		day = today_row(purchases.execute({**self.base, "view": "Days"})[1])
		self.assertEqual(
			(day["invoices"], day["drawer_purchases"], day["receipts"], day["returns"], day["suppliers"]), (2, 1, 1, 0, 1)
		)
		self.assertAlmostEqual(day["amount"], 120 + 80 + 100 + 150, 2)
		self.assertAlmostEqual(day["drawer_amount"], 150, 2)
		# A week of it: the total counts the suppliers of the week, not each day's count added up.
		week = purchases.execute({**self.base, "from_date": add_days(nowdate(), -6), "view": "Days"})[1]
		self.assertEqual(next(r for r in week if r.get("is_total"))["suppliers"], 1)
		# The stock ledger: the receipt (not its invoice), the invoice that updates stock, the drawer's.
		_qty, value = self.ledger((pr.name, pi.name, drawer))
		self.assertAlmostEqual(day["amount"], flt(value), 2)

		items = {r["item_code"]: r for r in purchases.execute({**self.base, "view": "Items by Day", "show": "Qty"})[1] if r.get("item_code")}
		self.assertEqual({k: flt(v[key(nowdate())]) for k, v in items.items()}, {"RAW-POTATO": 10, "RAW-BUN": 20, "RAW-BEEF": 0.5})
		rates = {r["item_code"]: r for r in purchases.execute({**self.base, "view": "Items by Day", "show": "Average Rate"})[1] if r.get("item_code")}
		self.assertAlmostEqual(flt(rates["RAW-POTATO"]["total"]), 20, 2)
		self.assertAlmostEqual(flt(rates["RAW-BEEF"]["total"]), 300, 2)
		suppliers = purchases.execute({**self.base, "view": "Suppliers by Day"})[1]
		self.assertAlmostEqual(flt(next(r for r in suppliers if r.get("supplier") == SUPPLIER)["total"]), 450, 2)

		# Fully billed: the receipt is no longer counted apart, and the total stays.
		rest = make_purchase_invoice(pr.name)
		rest.insert(ignore_permissions=True)
		rest.submit()
		day = today_row(purchases.execute({**self.base, "view": "Days"})[1])
		self.assertEqual((day["invoices"], day["receipts"]), (3, 0))
		self.assertAlmostEqual(day["amount"], 450, 2)

	def test_a_return_is_taken_off_and_the_filters_hold(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		pi = self.invoice("RAW-BUN", 20, 5)
		ret = make_return_doc("Purchase Invoice", pi.name)
		row = ret.items[0]
		# The copied row keeps the invoice's received quantity; a part return moves them all.
		row.qty = row.received_qty = row.stock_qty = -4
		row.rejected_qty = 0
		ret.insert(ignore_permissions=True)
		ret.submit()
		day = today_row(purchases.execute({**self.base, "view": "Days"})[1])
		self.assertEqual((day["invoices"], day["returns"]), (1, 1))
		self.assertAlmostEqual(day["amount"], 80, 2)
		self.assertAlmostEqual(day["amount"], flt(self.ledger((pi.name, ret.name))[1]), 2)
		# Another warehouse, another item group: nothing of it.
		main = today_row(purchases.execute({**self.base, "view": "Days", "warehouse": fx.MAIN})[1])
		self.assertEqual(main["amount"], 0)
		food = today_row(purchases.execute({**self.base, "view": "Days", "item_group": "Resto Drinks"})[1])
		self.assertEqual(food["amount"], 0)

	def test_only_the_managers_open_the_reports(self):
		reports = ("Resto Daily Sales", "Resto Daily Purchases", "Resto Orders Register")
		for role in ("Resto Kitchen", "Resto Waiter", "Resto Cashier"):
			frappe.set_user(user_with(role))
			for name in reports:
				with self.subTest(report=name, role=role):
					self.assertFalse(frappe.get_doc("Report", name).is_permitted())
		frappe.set_user(user_with("Resto Manager"))
		for name in reports:
			self.assertTrue(frappe.get_doc("Report", name).is_permitted())
		frappe.set_user("Administrator")
		from frappe.desk.query_report import run

		for name, views in (
			("Resto Daily Sales", [{"view": "Days"}, {"view": "Items by Day", "show": "Qty"}, {"view": "Items by Day", "show": "Net Sales"}]),
			(
				"Resto Daily Purchases",
				[{"view": "Days"}, {"view": "Suppliers by Day"}, *({"view": "Items by Day", "show": s} for s in ("Qty", "Amount", "Average Rate"))],
			),
			("Resto Orders Register", [{"view": "Orders"}, {"view": "Invoices"}, {"status": "Paid", "mode_of_payment": "Cash"}]),
		):
			for f in views:
				run(name, filters={"company": fx.COMPANY, "from_date": nowdate(), "to_date": nowdate(), **f}, ignore_prepared_report=True)
