"""One customer per bill (D-322): a dine-in order may have a customer like takeaway and delivery,
the walk-in customer when none, and each bill of a split its own customer.

bench --site test.resto run-tests --module resto.tests.test_bill_customers
"""

import json
import random

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt

from resto.resto import billing, floor
from resto.tests import fixtures as fx


def phone():
	return f"0107{random.randint(1000000, 9999999)}"


def receivable_parties(si):
	"""The parties of the invoice's receivable rows: whom the ledger says the bill was for."""
	return set(
		frappe.get_all(
			"GL Entry",
			filters={"voucher_no": si.name, "account": si.debit_to, "is_cancelled": 0},
			pluck="party",
		)
	)


class TestBillCustomers(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		fx.ensure_setup()
		cls.walk_in = frappe.db.get_value("POS Profile", fx.PROFILE, "customer")

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Resto Settings", "require_pos_shift", 0)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")
		# Free all tables between tests.
		for name in frappe.get_all("Resto Order", filters={"status": ("in", ("Open", "Bill Requested"))}, pluck="name"):
			frappe.db.set_value("Resto Order", name, "status", "Cancelled")

	def tearDown(self):
		frappe.set_user("Administrator")

	def customer(self, name):
		return floor.add_customer(name, phone()).name

	def dine_in(self, table="T1", items=None):
		order = floor.create_order(order_type="Dine In", table=table, guests=2)
		floor.add_items(order, json.dumps(items or [{"item_code": "DISH-FRIES", "qty": 2}, {"item_code": "DRK-COLA", "qty": 2}]))
		floor.send_to_kitchen(order)
		return order

	def pay(self, order, lines=None, customer=None):
		lines = json.dumps(lines) if lines else None
		bill = floor.get_bill(order, lines, customer)
		r = floor.settle(
			order,
			json.dumps([{"mode_of_payment": "Cash", "amount": bill["payable"]}]),
			lines,
			bill["payable"],
			customer=bill["customer"],
		)
		return frappe.get_doc("Sales Invoice", r["sales_invoice"]), bill

	def line(self, order, item_code):
		return next(d.name for d in frappe.get_doc("Resto Order", order).items if d.item_code == item_code)

	def tickets(self, order):
		return frappe.get_all("Resto Kitchen Ticket", filters={"resto_order": order}, fields=["name", "status"], order_by="name")

	def test_a_dine_in_order_without_a_customer_bills_the_walk_in_customer(self):
		order = self.dine_in("T1")
		self.assertFalse(frappe.db.get_value("Resto Order", order, "customer"))
		si, bill = self.pay(order)
		self.assertEqual((bill["customer"], bill["registered_customer"], bill["per_bill"]), (self.walk_in, None, 0))
		self.assertEqual(si.customer, self.walk_in)

	def test_a_dine_in_customer_chosen_after_the_kitchen_got_the_order(self):
		order = self.dine_in("T2")
		tickets = self.tickets(order)
		stock = frappe.db.count("Stock Ledger Entry", {"is_cancelled": 0})
		# Searched and chosen, or added with a name and phone, as on takeaway and delivery.
		guest = self.customer("Table Guest")
		floor.update_order_info(order, customer=guest)
		# The kitchen and the stock do not see it.
		self.assertEqual(self.tickets(order), tickets)
		self.assertEqual(frappe.db.count("Stock Ledger Entry", {"is_cancelled": 0}), stock)
		si, bill = self.pay(order)
		self.assertEqual((bill["registered_customer"], bill["customer_name"]), (guest, "Table Guest"))
		self.assertEqual(si.customer, guest)
		self.assertEqual(receivable_parties(si), {guest})

	def test_a_split_with_two_customers(self):
		order = self.dine_in("T3")
		first, second = self.customer("First Guest"), self.customer("Second Guest")
		floor.update_order_info(order, customer=first)
		fries, cola = self.line(order, "DISH-FRIES"), self.line(order, "DRK-COLA")
		# The first bill takes the order's customer.
		si1, bill = self.pay(order, {fries: 1, cola: 1})
		self.assertEqual((bill["customer"], bill["per_bill"]), (first, 1))
		self.assertEqual(si1.customer, first)
		# The rest: the walk-in customer unless another one is chosen for it.
		self.assertEqual(floor.get_bill(order)["customer"], self.walk_in)
		si2, bill = self.pay(order, customer=second)
		self.assertEqual((bill["customer"], bill["registered_customer"]), (second, second))
		self.assertEqual(si2.customer, second)
		self.assertEqual(receivable_parties(si2), {second})
		# The order keeps its own customer; each one's spend is its bill.
		self.assertEqual(frappe.db.get_value("Resto Order", order, ("customer", "status")), (first, "Paid"))
		self.assertAlmostEqual(flt(si1.grand_total) + flt(si2.grand_total), sum(flt(d.grand_total) for d in frappe.get_doc("Resto Order", order).invoices), 2)

	def test_a_split_with_a_customer_and_a_walk_in_bill(self):
		order = self.dine_in("T4")
		guest = self.customer("Regular Guest")
		floor.update_order_info(order, customer=guest)
		fries = self.line(order, "DISH-FRIES")
		si1, _bill = self.pay(order, {fries: 2})
		si2, bill = self.pay(order)
		self.assertEqual((si1.customer, si2.customer), (guest, self.walk_in))
		self.assertEqual(bill["registered_customer"], None)

	def test_the_first_bill_can_be_the_walk_in_customers_and_a_wrong_customer_is_refused(self):
		order = self.dine_in("T1")
		guest = self.customer("Pays Later")
		floor.update_order_info(order, customer=guest)
		fries = self.line(order, "DISH-FRIES")
		self.assertRaises(frappe.ValidationError, floor.get_bill, order, json.dumps({fries: 1}), "No Such Customer")
		si1, _bill = self.pay(order, {fries: 1}, customer=self.walk_in)
		self.assertEqual(si1.customer, self.walk_in)
		# The order's customer was not billed yet: the next bill is theirs.
		self.assertEqual(floor.get_bill(order)["customer"], guest)
		frappe.db.set_value("Customer", guest, "disabled", 1)
		try:
			self.assertRaises(frappe.ValidationError, billing.bill_customer, frappe.get_doc("Resto Order", order), guest)
		finally:
			frappe.db.set_value("Customer", guest, "disabled", 0)
