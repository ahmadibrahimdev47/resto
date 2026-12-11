"""Combos (D-364): some dishes for one price, each a real line of the order at its share of it.

bench --site test.resto run-tests --module resto.tests.test_combos
"""

import json
import re

import frappe
from frappe import _
from frappe.utils import add_to_date, flt, now_datetime

from resto.resto import approval, floor
from resto.tests import test_offers

MEDIUM = [{"group": "Doneness", "option": "Medium"}]


class TestCombos(test_offers.OfferCase):
	SETTINGS = {
		"require_pos_shift": 0,
		"cashier_discount_limit": 10,
		"require_manager_pin": 1,
		"item_offers": 1,
		"time_offers": 1,
		"quantity_offers": 1,
		"combos": 1,
	}

	def combo(self, price=172, choices=None, **kw):
		"""Burger 150, fries 40 and a drink (cola 25): 215 on the menu, 172 together (80%)."""
		choices = choices or [
			{"slot": "Sandwich", "item_code": "DISH-BURGER"},
			{"slot": "Side", "item_code": "DISH-FRIES"},
			{"slot": "Drink", "item_group": "Resto Drinks"},
		]
		return self.offer("Burger Meal", [], offer_type="Combo", combo_price=price, choices=choices, **kw)

	def parts(self, name, count=1, key=None, burger=None):
		key = key or frappe.generate_hash(length=16)
		same = {"combo": name, "combo_id": key, "combo_qty": count, "qty": count}
		return [
			{"item_code": "DISH-BURGER", "slot": "Sandwich", "modifiers": burger or MEDIUM, **same},
			{"item_code": "DISH-FRIES", "slot": "Side", **same},
			{"item_code": "DRK-COLA", "slot": "Drink", **same},
		]

	def add(self, order, items, **kw):
		floor.add_items(order, json.dumps(items), **kw)
		return frappe.get_doc("Resto Order", order)

	def settle(self, order, lines=None):
		lines = json.dumps(lines) if lines else None
		bill = floor.get_bill(order, lines=lines)
		res = floor.settle(order, json.dumps([{"mode_of_payment": "Cash", "amount": bill["payable"]}]), lines=lines)
		return frappe.get_doc("Sales Invoice", res["sales_invoice"])

	def test_each_dish_is_a_line_at_its_share_and_so_on_the_invoice(self):
		name = self.combo()
		doc = self.add(self.order(), self.parts(name))
		self.assertEqual([(d.item_code, flt(d.rate), flt(d.amount), d.set_offer) for d in doc.items], [
			("DISH-BURGER", 150, 120, name), ("DISH-FRIES", 40, 32, name), ("DRK-COLA", 25, 20, name),
		])
		self.assertEqual(len({d.combo for d in doc.items}), 1)
		self.assertEqual(flt(doc.net_total), 172)
		si = self.settle(doc.name)
		rows = {d.item_code: (flt(d.price_list_rate), flt(d.rate), d.resto_offer) for d in si.items if flt(d.price_list_rate)}
		self.assertEqual(rows, {"DISH-BURGER": (150, 120, name), "DISH-FRIES": (40, 32, name), "DRK-COLA": (25, 20, name)})
		self.assertEqual(flt(si.total), 172)
		self.assertTrue(any(p.item_code == "RAW-POTATO" for p in si.packed_items))

	def test_two_of_it_with_a_priced_option_and_a_dearer_choice(self):
		name = self.combo(
			choices=[
				{"slot": "Sandwich", "item_code": "DISH-BURGER"},
				{"slot": "Side", "item_code": "DISH-FRIES"},
				{"slot": "Drink", "item_code": "DRK-COLA", "extra_price": 10},
			]
		)
		cheese = [*MEDIUM, {"group": "Extras", "option": "Extra Cheese"}]
		doc = self.add(self.order(), self.parts(name, count=2, burger=cheese))
		self.assertEqual([flt(d.qty) for d in doc.items], [2, 2, 2])
		self.assertEqual(flt(doc.net_total), 2 * (172 + 10 + 15))
		self.assertEqual(flt(self.settle(doc.name).total), 394)

	def test_rounding_never_loses_a_piaster(self):
		name = self.combo(price=99.99)
		doc = self.add(self.order(), self.parts(name))
		self.assertEqual(flt(doc.net_total, 2), 99.99)

	def test_never_above_the_menu(self):
		doc = self.add(self.order(), self.parts(self.combo(price=500)))
		self.assertEqual(flt(doc.net_total), 215)

	def test_what_is_not_a_whole_combo_is_refused(self):
		name = self.combo()
		order = self.order()
		whole = self.parts(name)
		wrong_slot = self.parts(name)
		wrong_slot[1]["slot"] = "Drink"
		twice = self.parts(name)
		twice[2]["qty"] = 2
		for items in (whole[:2], wrong_slot, twice):
			with self.assertRaises(frappe.ValidationError):
				self.add(order, items)
		# And when it is not on: for the order's type, on its dates, or with combos off.
		frappe.get_doc("Resto Offer", name).update({"takeaway": 0}).save()
		with self.assertRaises(frappe.ValidationError):
			self.add(order, self.parts(name))
		frappe.get_doc("Resto Offer", name).update({"takeaway": 1, "valid_upto": add_to_date(now_datetime(), days=-1).date()}).save()
		with self.assertRaises(frappe.ValidationError):
			self.add(order, self.parts(name))
		# Cooked from a paper printed with no connection: recorded all the same, at the menu's prices.
		doc = self.add(order, self.parts(name), kitchen_printed=1)
		self.assertEqual((flt(doc.net_total), doc.items[0].combo), (215, None))

	def test_a_dish_by_itself_does_not_join_it_and_other_offers_leave_it(self):
		name = self.combo()
		self.offer("Fries half", ["DISH-FRIES"], discount_percentage=50)
		self.offer("Fries 1+1", ["DISH-FRIES"], offer_type="Buy and Get", buy_qty=1, get_qty=1, on_discounted=1)
		doc = self.add(self.order(), self.parts(name))
		doc = self.add(doc.name, [{"item_code": "DISH-FRIES", "qty": 1}])
		self.assertEqual(sorted(flt(d.amount) for d in doc.items if d.item_code == "DISH-FRIES"), [20, 32])

	def test_taken_off_as_a_whole_until_the_kitchen_has_it(self):
		name = self.combo()
		doc = self.add(self.order(("DISH-FRIES", 1)), self.parts(name))
		part = next(d for d in doc.items if d.combo)
		with self.assertRaises(frappe.ValidationError):
			floor.update_line(doc.name, part.name, step=1)
		floor.remove_line(doc.name, part.name)
		doc.reload()
		self.assertEqual([(d.item_code, d.combo) for d in doc.items], [("DISH-FRIES", None)])
		# Sent: one dish is voided with a manager's approval, and the others keep their share.
		doc = self.add(doc.name, self.parts(name))
		floor.send_to_kitchen(doc.name)
		doc.reload()
		cola = next(d for d in doc.items if d.item_code == "DRK-COLA")
		with self.assertRaises(frappe.ValidationError):
			floor.remove_line(doc.name, cola.name)
		floor.void_line(doc.name, cola.name, "Guest changed their mind")
		doc.reload()
		self.assertEqual(flt(doc.net_total), 40 + 120 + 32)

	def test_a_part_held_back_needs_an_approval_to_take_off(self):
		name = self.combo()
		doc = self.add(self.order(), self.parts(name))
		fries = next(d for d in doc.items if d.item_code == "DISH-FRIES")
		floor.update_line(doc.name, fries.name, hold=1)
		floor.send_to_kitchen(doc.name)
		frappe.set_user(test_offers.CASHIER)
		with self.assertRaises(frappe.ValidationError):
			floor.remove_line(doc.name, fries.name)
		with self.assertRaises(approval.ApprovalRequired):
			floor.void_line(doc.name, fries.name, "Not wanted")

	def test_a_discount_is_given_on_the_order(self):
		doc = self.add(self.order(), self.parts(self.combo()))
		with self.assertRaises(frappe.ValidationError):
			floor.set_line_discount(doc.name, doc.items[0].name, 10)

	def test_a_new_order_type_keeps_the_price_only_where_the_combo_is(self):
		for delivery, total in ((1, 172), (0, 215)):
			with self.subTest(delivery=delivery):
				doc = self.add(self.order(), self.parts(self.combo(delivery=delivery)))
				doc = frappe.get_doc("Resto Order", doc.name)
				doc.order_type = "Delivery"
				doc.address = "Street 1"
				floor._save(doc)
				self.assertEqual(flt(doc.net_total), total)

	def test_a_bill_split_by_dish_takes_each_at_its_share(self):
		doc = self.add(self.order(), self.parts(self.combo()))
		burger = doc.items[0].name
		self.assertEqual(flt(self.settle(doc.name, {burger: 1}).total), 120)
		self.assertEqual(flt(self.settle(doc.name).total), 52)

	def test_the_menu_carries_its_choices(self):
		name = self.combo()
		combo = next(o for o in floor.get_menu()["offers"] if o["name"] == name)
		self.assertEqual([(s["slot"], s["qty"]) for s in combo["slots"]], [("Sandwich", 1), ("Side", 1), ("Drink", 1)])
		self.assertIn("Resto Drinks", combo["slots"][2]["choices"][0]["groups"])

	def test_a_wrong_combo_is_refused(self):
		for kw in (
			{"price": 0},
			{"choices": [{"slot": "Sandwich", "item_code": "DISH-BURGER"}]},
			{"choices": [{"slot": "Sandwich"}, {"slot": "Side", "item_code": "DISH-FRIES"}]},
			{"choices": [{"slot": "A", "item_code": "DISH-BURGER", "extra_price": -1}, {"slot": "B", "item_code": "DISH-FRIES"}]},
		):
			with self.subTest(kw), self.assertRaises(frappe.ValidationError):
				self.combo(**kw)

	def receipt(self, si):
		return frappe.get_print("Sales Invoice", si.name, "Resto Receipt", doc=si, no_letterhead=1)

	def test_the_papers_print_it_as_one_line_by_its_name(self):
		name = self.combo()
		order = self.order(("DISH-FRIES", 1))
		self.add(order, self.parts(name))
		self.add(order, self.parts(name))  # a second one of it: a line of its own
		# As «Print Bill» keeps it on the order.
		frappe.db.set_value("Resto Order", order, "bill_details", json.dumps(floor.get_bill(order), default=str))
		bill = frappe.get_print("Resto Order", order, "Resto Pre-Bill", no_letterhead=1)
		si = self.settle(order)
		self.assertEqual(len({d.resto_combo for d in si.items if d.resto_combo}), 2)
		for paper in (bill, self.receipt(si)):
			self.assertEqual(paper.count(name), 2)
			self.assertEqual(len(re.findall(r"172[.,]0", paper)), 2)
			self.assertNotIn(_("Discount"), paper)  # no share of each dish as an odd percent

	def test_an_offers_name_and_one_minus_on_the_receipt(self):
		offer = self.offer("Fries 20", ["DISH-FRIES"], discount_percentage=20)
		order = self.order(("DISH-FRIES", 2))
		floor.apply_discount(order, percentage=10)
		si = self.settle(order)

		def discount(doc):
			html = self.receipt(doc)
			self.assertIn(offer, html)
			return re.search(rf'<td>{re.escape(_("Discount"))}</td><td class="r">(.*?)</td>', html, re.S).group(1)

		self.assertEqual(discount(frappe.get_doc("Sales Invoice", si.name)).count("-"), 1)
		# With no tax rows ERPNext turns the amount negative to print it.
		bare = frappe.get_doc("Sales Invoice", si.name)
		bare.taxes = []
		self.assertEqual(discount(bare).count("-"), 1)
		# A return gives the discount back: added to what is taken off.
		back = frappe.get_doc("Sales Invoice", si.name)
		back.is_return, back.discount_amount = 1, -flt(si.discount_amount)
		self.assertEqual(discount(back).count("-"), 0)
