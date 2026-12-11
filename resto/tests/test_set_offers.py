"""Offers on a number of dishes (D-363): buy and get, any number for a price, a % off from a number up;
worked out on the server as on the floor screen, kept on the order's lines, and billed as rows of
their own at the menu price.

bench --site test.resto run-tests --module resto.tests.test_set_offers
"""

import json
import os

import frappe
from frappe.utils import add_to_date, flt, now_datetime

from resto.resto import floor, set_offers
from resto.tests import test_offers


class TestSetOffers(test_offers.OfferCase):
	SETTINGS = {"require_pos_shift": 0, "cashier_discount_limit": 10, "item_offers": 1, "time_offers": 1, "quantity_offers": 1}

	def buy_get(self, rows, buy=2, get=1, gifts=(), **kw):
		return self.offer(
			"Buy and get",
			rows,
			offer_type="Buy and Get",
			buy_qty=buy,
			get_qty=get,
			get_items=[{"item_code": r} if r.isupper() else {"item_group": r} for r in gifts],
			**kw,
		)

	def total(self, order):
		return flt(frappe.db.get_value("Resto Order", order, "net_total"))

	def row(self, order, code):
		(row,) = self.lines(order, code)
		return row

	def pay(self, order, lines=None):
		lines = json.dumps(lines) if lines else None
		bill = floor.get_bill(order, lines=lines)
		res = floor.settle(order, json.dumps([{"mode_of_payment": "Cash", "amount": bill["payable"]}]), lines=lines)
		return frappe.get_doc("Sales Invoice", res["sales_invoice"])

	def test_every_case_comes_out_as_on_the_screen(self):
		with open(os.path.join(os.path.dirname(__file__), "set_offer_cases.json"), encoding="utf-8") as f:
			cases = json.load(f)
		for case in cases:
			with self.subTest(case["about"]):
				lines = [{"key": i, **line} for i, line in enumerate(case["lines"])]
				got = set_offers.work_out(lines, case["offers"], lambda o, at: "ran" not in o or at in o["ran"])
				shown = {str(k): [v["offer"], v["units"], v["off"]] for k, v in got.items()}
				self.assertEqual(shown, case["expect"])

	def test_the_gift_is_a_row_of_its_own_at_the_menu_price(self):
		name = self.buy_get(["DISH-FRIES"])
		order = self.order(("DISH-FRIES", 2))
		self.assertEqual(self.total(order), 80)
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": 1}]))
		row = self.row(order, "DISH-FRIES")  # one line for the kitchen
		self.assertEqual((flt(row.qty), flt(row.amount), flt(row.set_offer_amount), row.set_offer), (3, 80, 40, name))
		si = self.pay(order)
		rows = [(flt(d.qty), flt(d.price_list_rate), flt(d.rate), flt(d.discount_percentage), d.resto_offer) for d in si.items if d.item_code == "DISH-FRIES"]
		self.assertEqual(rows, [(2, 40, 40, 0, None), (1, 40, 0, 100, name)])
		# The gift's ingredients leave the stock with it.
		used = sum(flt(p.qty) for p in si.packed_items if p.item_code == "RAW-POTATO")
		self.assertAlmostEqual(used, 0.75)
		self.assertEqual(frappe.db.get_value("Resto Order", order, "status"), "Paid")

	def test_the_gift_goes_when_a_dish_is_taken_off_or_voided(self):
		self.buy_get(["DISH-FRIES"])
		order = self.order(("DISH-FRIES", 3))
		floor.update_line(order, self.row(order, "DISH-FRIES").name, step=-1)
		row = self.row(order, "DISH-FRIES")
		self.assertEqual((flt(row.amount), row.set_offer, flt(row.set_offer_amount)), (80, None, 0))
		# Sent, and completed by a dish sent after it; then that one is voided.
		floor.send_to_kitchen(order)
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": 1}]))
		floor.send_to_kitchen(order)
		self.assertEqual(self.total(order), 80)
		late = next(d for d in self.lines(order, "DISH-FRIES") if flt(d.qty) == 1)
		floor.void_line(order, late.name, "Wrong dish")
		self.assertEqual(self.total(order), 80)
		self.assertFalse(any(d.set_offer for d in self.lines(order, "DISH-FRIES")))

	def test_a_gift_from_other_dishes(self):
		self.buy_get(["DISH-FRIES"], buy=2, gifts=["Resto Drinks"])
		order = self.order(("DISH-FRIES", 2), ("DRK-COLA", 2))
		cola = self.row(order, "DRK-COLA")
		self.assertEqual((flt(cola.amount), flt(cola.set_offer_amount)), (25, 25))
		self.assertEqual(self.total(order), 105)

	def test_a_bill_split_among_guests_gives_the_offer_once(self):
		self.buy_get(["DISH-FRIES"])
		order = self.order(("DISH-FRIES", 3))
		line = self.row(order, "DISH-FRIES").name
		self.assertEqual(flt(self.pay(order, {line: 1}).total), 40)
		second = self.pay(order, {line: 1})
		self.assertEqual(flt(second.total), 40)
		last = self.pay(order)
		self.assertEqual(flt(last.total), 0)
		self.assertEqual(frappe.db.get_value("Resto Order", order, "status"), "Paid")
		# A paid part cancelled: billed again at its price, and the gift is not given twice.
		second.cancel()
		self.assertEqual(flt(floor.get_bill(order)["total"]), 40)

	def test_a_paid_part_keeps_its_offer_when_more_is_ordered(self):
		self.buy_get(["DISH-FRIES"])
		order = self.order(("DISH-FRIES", 3))
		line = self.row(order, "DISH-FRIES").name
		self.pay(order, {line: 2})
		floor.add_items(order, json.dumps([{"item_code": "DRK-COLA", "qty": 1}]))
		self.assertEqual(flt(floor.get_bill(order)["total"]), 25, "the gift and the cola")

	def test_any_three_for_a_price_come_to_it_exactly(self):
		self.offer("Any 3 for 100", ["DISH-FRIES"], offer_type="Any Quantity for a Price", buy_qty=3, set_price=100)
		order = self.order(("DISH-FRIES", 4))
		self.assertEqual(self.total(order), 140)
		si = self.pay(order)
		self.assertEqual(flt(si.total), 140)

	def test_from_three_up_a_percent_off(self):
		self.offer("10 from 3", ["DISH-FRIES"], offer_type="Discount on a Quantity", buy_qty=3, discount_percentage=10)
		order = self.order(("DISH-FRIES", 2))
		self.assertEqual(self.total(order), 80)
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": 2}]))
		self.assertEqual(self.total(order), 144)

	def test_options_are_paid_on_top_of_a_gift(self):
		self.buy_get(["DISH-BURGER"], buy=1)
		order = self.order()
		options = [{"group": "Doneness", "option": "Medium"}, {"group": "Extras", "option": "Extra Cheese"}]
		floor.add_items(order, json.dumps([{"item_code": "DISH-BURGER", "qty": 2, "modifiers": options}]))
		self.assertEqual(self.total(order), 180)  # 150 + 2 × 15
		self.assertEqual(flt(self.pay(order).total), 180)

	def test_a_discount_by_hand_takes_the_dish_out_of_the_offer(self):
		self.buy_get(["DISH-FRIES"])
		order = self.order(("DISH-FRIES", 3))
		floor.set_line_discount(order, self.row(order, "DISH-FRIES").name, 10)
		row = self.row(order, "DISH-FRIES")
		self.assertEqual((flt(row.amount), row.set_offer), (108, None))

	def test_two_orders_merged_complete_an_offer(self):
		self.buy_get(["DISH-FRIES"])
		first, second = self.order(("DISH-FRIES", 2)), self.order(("DISH-FRIES", 1))
		floor.merge_orders(first, second)
		self.assertEqual(self.total(first), 80)

	def test_the_setting_the_order_type_and_the_time_it_ran(self):
		name = self.buy_get(["DISH-FRIES"], takeaway=0)
		self.assertEqual(self.total(self.order(("DISH-FRIES", 3))), 120, "a takeaway order")
		frappe.get_doc("Resto Offer", name).update({"takeaway": 1}).save()
		order = self.order(("DISH-FRIES", 3))
		self.assertEqual(self.total(order), 80)
		# It ended before the next dish: those ordered in time keep it.
		frappe.db.set_value("Resto Order Item", self.row(order, "DISH-FRIES").name, "ordered_at", add_to_date(now_datetime(), days=-1))
		frappe.get_doc("Resto Offer", name).update({"valid_upto": add_to_date(now_datetime(), days=-1).date()}).save()
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": 1}]))
		self.assertEqual(self.total(order), 120)
		frappe.db.set_single_value("Resto Settings", "quantity_offers", 0)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")
		frappe.get_doc("Resto Offer", name).update({"valid_upto": None}).save()
		self.assertEqual(self.total(self.order(("DISH-FRIES", 3))), 120, "quantity offers off")

	def test_a_wrong_offer_is_refused(self):
		for kw in (
			{"offer_type": "Buy and Get", "buy_qty": 0, "get_qty": 1},
			{"offer_type": "Buy and Get", "buy_qty": 2, "get_qty": 0},
			{"offer_type": "Any Quantity for a Price", "buy_qty": 3, "set_price": 0},
			{"offer_type": "Any Quantity for a Price", "buy_qty": 1, "set_price": 10},
			{"offer_type": "Discount on a Quantity", "buy_qty": 3, "discount_percentage": 0},
		):
			with self.subTest(kw), self.assertRaises(frappe.ValidationError):
				self.offer("Bad", ["DISH-FRIES"], **kw)
