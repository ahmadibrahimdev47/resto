"""Offers set ahead by the manager (D-361): applied by themselves to a dish added while they run, as
the line's item discount, outside the cashier's limit, on the bill and the invoice.

bench --site test.resto run-tests --module resto.tests.test_offers
"""

import datetime
import json

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, flt, get_datetime, now_datetime

from resto.resto import approval, floor, offers
from resto.tests import fixtures as fx
from resto.tests.test_floor_customers_shift import CASHIER, MANAGER_USER, _manager

PIN = "4321"
MONDAY_17 = datetime.datetime(2026, 12, 7, 17, 0)  # a Monday


class OfferCase(IntegrationTestCase):
	"""Offers made for one test and turned off after it (shared with test_set_offers)."""

	SETTINGS = {
		"require_pos_shift": 0,
		"cashier_discount_limit": 10,
		"require_manager_pin": 1,
		"item_offers": 1,
		"time_offers": 1,
		"quantity_offers": 0,
	}

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		fx.ensure_setup()
		_manager()

	def setUp(self):
		frappe.set_user(MANAGER_USER)
		approval.set_my_pin(PIN)
		frappe.set_user("Administrator")
		self._kept = {f: frappe.db.get_single_value("Resto Settings", f) for f in self.SETTINGS}
		frappe.db.set_single_value("Resto Settings", self.SETTINGS)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")
		self.made = []

	def tearDown(self):
		frappe.set_user("Administrator")
		for name in self.made:
			frappe.db.set_value("Resto Offer", name, "enabled", 0)
		frappe.db.set_single_value("Resto Settings", self._kept)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")
		# Kept off even if a call of the test committed the offer: no later test's dish takes it.
		frappe.db.commit()  # nosemgrep
		frappe.cache.delete_value(offers.CACHE_KEY)

	def offer(self, name, rows, **kw):
		doc = frappe.get_doc(
			{
				"doctype": "Resto Offer",
				# Its own name each time (an offer used on an order is disabled at the end, never deleted).
				"offer_name": f"{name} {frappe.generate_hash(length=8)}",
				"discount_type": "Offer Price" if "offer_price" in kw else "Percentage",
				"items": [{"item_code": r} if r.isupper() else {"item_group": r} for r in rows],
				**kw,
			}
		).insert()
		self.made.append(doc.name)
		return doc.name

	def order(self, *rows, order_type="Takeaway"):
		order = floor.create_order(order_type=order_type, customer_name="Offer Guest")
		if rows:
			floor.add_items(order, json.dumps([{"item_code": c, "qty": q} for c, q in rows]))
		return order

	def lines(self, order, code):
		return [d for d in frappe.get_doc("Resto Order", order).items if d.item_code == code]


class TestOffers(OfferCase):
	def test_a_percent_offer_is_on_the_line_and_on_the_invoice(self):
		name = self.offer("Fries 20", ["DISH-FRIES"], discount_percentage=20)
		order = self.order(("DISH-FRIES", 2))  # 2 × 40
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": 1}]))
		(row,) = self.lines(order, "DISH-FRIES")  # one more joins the same line
		self.assertEqual((flt(row.qty), flt(row.amount), row.resto_offer), (3, 96, name))
		self.assertEqual((flt(row.line_discount_percentage), row.line_discount_reason, row.line_discount_by), (20, name, None))
		bill = floor.get_bill(order)
		res = floor.settle(order, json.dumps([{"mode_of_payment": "Cash", "amount": bill["payable"]}]))
		si = frappe.get_doc("Sales Invoice", res["sales_invoice"])
		item = next(d for d in si.items if d.item_code == "DISH-FRIES")
		self.assertEqual((flt(item.price_list_rate), flt(item.rate), flt(item.discount_percentage), item.resto_offer), (40, 32, 20, name))

	def test_the_offer_taking_most_off_wins_and_a_group_counts(self):
		self.offer("Drinks 10", ["Resto Drinks"], discount_percentage=10)
		price = self.offer("Cola at 20", ["DRK-COLA"], offer_price=20)
		self.offer("Cola above its price", ["DRK-COLA"], offer_price=30)
		order = self.order(("DRK-COLA", 1))  # 25
		(row,) = self.lines(order, "DRK-COLA")
		self.assertEqual((row.resto_offer, flt(row.amount)), (price, 20))

	def test_order_types_dates_and_the_settings(self):
		name = self.offer("Fries dine in", ["DISH-FRIES"], discount_percentage=50, takeaway=0, delivery=0)
		(row,) = self.lines(self.order(("DISH-FRIES", 1)), "DISH-FRIES")
		self.assertIsNone(row.resto_offer, "a takeaway order")
		frappe.db.set_value("Resto Offer", name, {"takeaway": 1, "valid_upto": add_to_date(now_datetime(), days=-1).date()})
		frappe.cache.delete_value(offers.CACHE_KEY)
		(row,) = self.lines(self.order(("DISH-FRIES", 1)), "DISH-FRIES")
		self.assertIsNone(row.resto_offer, "ended yesterday")
		frappe.db.set_value("Resto Offer", name, "valid_upto", None)
		frappe.cache.delete_value(offers.CACHE_KEY)
		frappe.db.set_single_value("Resto Settings", "item_offers", 0)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")
		(row,) = self.lines(self.order(("DISH-FRIES", 1)), "DISH-FRIES")
		self.assertIsNone(row.resto_offer, "item offers off")
		frappe.db.set_single_value("Resto Settings", "item_offers", 1)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")
		(row,) = self.lines(self.order(("DISH-FRIES", 1)), "DISH-FRIES")
		self.assertEqual(row.resto_offer, name)

	def test_a_time_offer_runs_on_its_days_and_hours_past_midnight_too(self):
		self.offer("Happy hour", ["DISH-FRIES"], discount_percentage=25, from_time="16:00:00", to_time="18:00:00", monday=1)
		late = self.offer("Late night", ["DRK-COLA"], discount_percentage=30, from_time="22:00:00", to_time="02:00:00", friday=1)
		best = lambda code, group, at: offers.best(code, group, "Takeaway", 40, at)[1]  # noqa: E731
		self.assertEqual(best("DISH-FRIES", "Resto Food", MONDAY_17), 25)
		self.assertEqual(best("DISH-FRIES", "Resto Food", MONDAY_17.replace(hour=18, minute=30)), 0)
		self.assertEqual(best("DISH-FRIES", "Resto Food", MONDAY_17 + datetime.timedelta(days=1)), 0)
		friday_23 = MONDAY_17 + datetime.timedelta(days=4, hours=6)
		self.assertEqual(offers.best("DRK-COLA", "Resto Drinks", "Takeaway", 25, friday_23)[0], late)
		self.assertEqual(best("DRK-COLA", "Resto Drinks", friday_23 + datetime.timedelta(hours=2)), 30)  # Saturday 01:00
		self.assertEqual(best("DRK-COLA", "Resto Drinks", friday_23 + datetime.timedelta(days=1)), 0)  # Saturday 23:00
		frappe.db.set_single_value("Resto Settings", "time_offers", 0)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")
		self.assertEqual(best("DISH-FRIES", "Resto Food", MONDAY_17), 0)

	def test_a_dish_ordered_with_no_connection_takes_the_offer_running_then(self):
		before = add_to_date(now_datetime(), minutes=-60)
		start = (before - datetime.timedelta(minutes=30)).time().replace(microsecond=0)
		end = (before + datetime.timedelta(minutes=20)).time().replace(microsecond=0)
		name = self.offer("Earlier", ["DISH-FRIES"], discount_percentage=40, from_time=str(start), to_time=str(end))
		order = self.order()
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": 1}]))
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": 1}]), made_at=str(before))
		rows = self.lines(order, "DISH-FRIES")
		self.assertEqual(sorted((r.resto_offer or "") for r in rows), ["", name])

	def test_the_cashier_limit_counts_only_above_the_offer(self):
		self.offer("Fries 20", ["DISH-FRIES"], discount_percentage=20)
		order = self.order(("DISH-FRIES", 10))  # 400, 320 with the offer
		(row,) = self.lines(order, "DISH-FRIES")
		frappe.set_user(CASHIER)
		floor.set_line_discount(order, row.name, 25)  # 5% above the offer: within the 10%
		(row,) = self.lines(order, "DISH-FRIES")
		self.assertEqual((flt(row.line_discount_percentage), row.resto_offer, row.line_discount_by), (25, None, CASHIER))
		order2 = self.order(("DISH-FRIES", 10))
		(row2,) = self.lines(order2, "DISH-FRIES")
		self.assertRaises(approval.ApprovalRequired, floor.set_line_discount, order2, row2.name, 35)

	def test_one_more_dish_keeps_a_running_offer_and_a_new_type_reworks_it(self):
		name = self.offer("Fries 20", ["DISH-FRIES"], discount_percentage=20, delivery=0)
		order = self.order(("DISH-FRIES", 1))
		(row,) = self.lines(order, "DISH-FRIES")
		floor.update_line(order, row.name, step=1)
		(row,) = self.lines(order, "DISH-FRIES")
		self.assertEqual((flt(row.qty), row.resto_offer, flt(row.amount)), (2, name, 64))
		doc = frappe.get_doc("Resto Order", order)
		doc.order_type = "Delivery"
		doc.address = "Street 1"
		floor._save(doc)
		(row,) = self.lines(order, "DISH-FRIES")
		self.assertEqual((row.resto_offer, flt(row.line_discount_percentage)), (None, 0))

	def test_the_menu_carries_the_offers(self):
		name = self.offer("Fries 20", ["DISH-FRIES"], discount_percentage=20)
		menu = floor.get_menu()
		o = next(x for x in menu["offers"] if x["name"] == name)
		self.assertEqual((o["percent"], o["items"], o["types"]), (20, ["DISH-FRIES"], ["Dine In", "Takeaway", "Delivery"]))

	def test_a_wrong_offer_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			self.offer("Bad", ["DISH-FRIES"], discount_percentage=0)
		with self.assertRaises(frappe.ValidationError):
			self.offer("Bad hours", ["DISH-FRIES"], discount_percentage=10, from_time="10:00:00")
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc(
				{"doctype": "Resto Offer", "offer_name": f"Both {frappe.generate_hash(length=8)}", "discount_percentage": 10, "items": [{"item_code": "DISH-FRIES", "item_group": "Resto Food"}]}
			).insert()
