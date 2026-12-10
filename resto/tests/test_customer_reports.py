"""«العملاء المتكررون» and «بيانات العملاء» (D-323).

bench --site test.resto run-tests --module resto.tests.test_customer_reports
"""

import json
import random

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, flt, getdate

from resto.resto import floor
from resto.resto.report.resto_customer_insights import resto_customer_insights as insights
from resto.resto.report.resto_returning_customers import resto_returning_customers as returning
from resto.tests import fixtures as fx


def phone():
	return f"0106{random.randint(1000000, 9999999)}"


class TestCustomerReports(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		fx.ensure_setup()
		cls.walk_in = frappe.db.get_value("POS Profile", fx.PROFILE, "customer")

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Resto Settings", "require_pos_shift", 0)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")
		for name in frappe.get_all("Resto Order", filters={"status": ("in", ("Open", "Bill Requested"))}, pluck="name"):
			frappe.db.set_value("Resto Order", name, "status", "Cancelled")
		# Days of their own, far back: no other test's bills fall on them.
		self.d0 = add_days(getdate("1995-01-01"), random.randint(0, 3000))
		self.d2 = add_days(self.d0, 2)
		self.first = floor.add_customer("Comes Back", phone()).name
		self.second = floor.add_customer("Comes Once", phone()).name

	def visit(self, table, customer, day, order_type="Dine In"):
		"""A bill paid on the floor, moved to `day` (its order opened at noon that day)."""
		order = floor.create_order(order_type=order_type, table=table if order_type == "Dine In" else None, guests=2)
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": 1}]))
		floor.send_to_kitchen(order)
		if customer:
			floor.update_order_info(order, customer=customer)
		bill = floor.get_bill(order)
		r = floor.settle(order, json.dumps([{"mode_of_payment": "Cash", "amount": bill["payable"]}]), None, bill["payable"])
		frappe.db.set_value("Resto Order", order, "opened_at", f"{day} 12:00:00", update_modified=False)
		frappe.db.set_value("Sales Invoice", r["sales_invoice"], "posting_date", day, update_modified=False)
		return frappe.get_doc("Sales Invoice", r["sales_invoice"])

	def run_report(self, report, **filters):
		columns, data, _m, _c, summary = report.execute({"company": fx.COMPANY, **filters})[:5]
		return data, {s["label"]: s["value"] for s in summary}

	def bills(self):
		"""The first customer on d0 and d2, the second on d2 only, a walk-in bill on d2."""
		a0 = self.visit("T1", self.first, self.d0)
		a2 = self.visit("T2", self.first, self.d2, "Takeaway")
		b2 = self.visit("T3", self.second, self.d2)
		self.visit("T4", None, self.d2)
		return a0, a2, b2

	def test_returning_customers_by_day_and_month(self):
		a0, a2, b2 = self.bills()
		data, summary = self.run_report(returning, from_date=self.d2, to_date=self.d2, group_by="Day")
		self.assertEqual(len(data), 1)
		# The walk-in bill is not a customer: two customers, one new, one back.
		self.assertEqual((data[0]["customers"], data[0]["new"], data[0]["returning"], data[0]["bills"]), (2, 1, 1, 2))
		self.assertEqual(data[0]["returning_percent"], 50)
		self.assertEqual((summary[frappe._("New Customers")], summary[frappe._("Returning Customers")]), (1, 1))

		data, _s = self.run_report(returning, from_date=self.d0, to_date=self.d2, group_by="Day")
		self.assertEqual([(d["from"], d["customers"], d["new"]) for d in data], [(self.d0, 1, 1), (self.d2, 2, 1)])
		# A month with both visits: both customers are new in it.
		data, _s = self.run_report(returning, from_date=self.d0, to_date=self.d2, group_by="Month")
		if self.d0.month == self.d2.month:
			self.assertEqual((data[0]["customers"], data[0]["new"], data[0]["returning"]), (2, 2, 0))
		for group in ("Week", "Shift"):
			self.run_report(returning, from_date=self.d0, to_date=self.d2, group_by=group)

	def test_a_bill_after_midnight_counts_for_the_business_day(self):
		kept = frappe.db.get_single_value("Resto Settings", "business_day_start_hour")
		frappe.db.set_single_value("Resto Settings", "business_day_start_hour", 6)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")
		try:
			late = self.visit("T1", self.second, self.d2)
			# Opened at 2 at night on the day after: still the business day d2.
			frappe.db.set_value("Resto Order", late.resto_order, "opened_at", f"{add_days(self.d2, 1)} 02:00:00", update_modified=False)
			data, _s = self.run_report(returning, from_date=self.d2, to_date=self.d2)
			self.assertEqual((data[0]["customers"], data[0]["new"]), (1, 1))
		finally:
			frappe.db.set_single_value("Resto Settings", "business_day_start_hour", kept)
			frappe.clear_document_cache("Resto Settings", "Resto Settings")

	def test_customer_details(self):
		a0, a2, b2 = self.bills()
		data, summary = self.run_report(insights, from_date=self.d0, to_date=self.d2)
		rows = {d["customer"]: d for d in data}
		self.assertEqual(set(rows), {self.first, self.second})
		a = rows[self.first]
		paid = flt(a0.rounded_total or a0.grand_total) + flt(a2.rounded_total or a2.grand_total)
		self.assertEqual((a["visits"], a["first_visit"], a["last_visit"], a["is_new"]), (2, self.d0, self.d2, 1))
		self.assertAlmostEqual(a["total_paid"], paid, 2)
		self.assertAlmostEqual(a["avg_bill"], paid / 2, 2)
		# The most paid first.
		self.assertEqual(data[0]["customer"], self.first)
		# Only d2: the first customer is returning, first seen on d0.
		data, _s = self.run_report(insights, from_date=self.d2, to_date=self.d2)
		a = next(d for d in data if d["customer"] == self.first)
		self.assertEqual((a["visits"], a["first_visit"], a["is_new"]), (1, self.d0, 0))
		self.assertEqual(a["order_type"], frappe._("Takeaway", context="Resto"))
		b = next(d for d in data if d["customer"] == self.second)
		self.assertEqual((b["is_new"], b["order_type"]), (1, frappe._("Dine In", context="Resto")))
		# The walk-in customer only when asked for.
		data, _s = self.run_report(insights, from_date=self.d2, to_date=self.d2, include_walk_in=1)
		self.assertIn(self.walk_in, {d["customer"] for d in data})
