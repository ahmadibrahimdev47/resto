"""Coupons: a code that gives the order its discount (D-367).

bench --site test.resto run-tests --module resto.tests.test_coupons
"""

import json

import frappe
from frappe.utils import add_days, flt, nowdate

from resto.resto import approval, coupons, floor, offers
from resto.tests.test_floor_customers_shift import CASHIER
from resto.tests.test_offers import OfferCase


class TestCoupons(OfferCase):
	SETTINGS = {**OfferCase.SETTINGS, "coupons": 1, "item_offers": 1}

	def coupon(self, code, **kw):
		doc = frappe.get_doc(
			{"doctype": "Resto Offer", "offer_name": f"Coupon {code} {frappe.generate_hash(length=6)}", "offer_type": "Coupon",
			 "coupon_code": code, "discount_percentage": 20, "dine_in": 1, "takeaway": 1, "delivery": 1, **kw}
		).insert()
		self.made.append(doc.name)
		return doc.name

	def code(self):
		return "T" + frappe.generate_hash(length=8).upper()

	def order(self, qty=2, **kw):
		name = floor.create_order(order_type=kw.pop("order_type", "Takeaway"), **kw)
		floor.add_items(name, json.dumps([{"item_code": "DISH-FRIES", "qty": qty}]))
		return name

	def got(self, order):
		d = frappe.get_doc("Resto Order", order)
		return flt(d.discount_amount), flt(d.net_total), d.coupon

	def refused(self, order, code):
		with self.assertRaises(frappe.ValidationError):
			floor.set_coupon(order, code)

	def test_the_code_gives_its_percent_beyond_the_cashiers_limit(self):
		code = self.code()
		name = self.coupon(code)  # 20%, the cashier's own limit is 10%
		order = self.order()
		frappe.set_user(CASHIER)
		floor.set_coupon(order, f" {code.lower()} ")
		off, total, has = self.got(order)
		self.assertEqual((off, has), (flt(total * 0.2, 2), name))
		# More dishes: worked out again.
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": 3}]))
		off, more, _has = self.got(order)
		self.assertGreater(more, total)
		self.assertEqual(off, flt(more * 0.2, 2))
		log = frappe.get_all("Resto Approval Log", filters={"reference": order}, fields=["amount", "details"])
		self.assertEqual(len(log), 1)
		self.assertIn(name, log[0].details)
		floor.set_coupon(order, "")
		self.assertEqual(self.got(order)[0::2], (0, None))

	def test_an_amount_a_most_and_a_least(self):
		order = self.order(1)
		total = self.got(order)[1]
		amount, most, least = self.code(), self.code(), self.code()
		self.coupon(amount, coupon_discount="Amount", coupon_amount=total * 10)
		self.coupon(most, discount_percentage=50, max_discount=1)
		self.coupon(least, min_total=total * 2)
		floor.set_coupon(order, amount)
		self.assertEqual(self.got(order)[0], total)  # never more than the dishes
		floor.set_coupon(order, most)
		self.assertEqual(self.got(order)[0], 1)
		self.refused(order, least)
		# Put on a large enough order, then a dish goes: it gives nothing until the order is large again.
		big = self.order(2)
		floor.set_coupon(big, least)
		self.assertGreater(self.got(big)[0], 0)
		line = frappe.get_doc("Resto Order", big).items[0].name
		view = floor.update_line(big, line, step=-1, view=1)
		self.assertEqual(self.got(big)[0], 0)
		self.assertTrue(view["coupon_info"]["short"])

	def test_its_uses(self):
		code = self.code()
		self.coupon(code, max_uses=1)
		first, second = self.order(), self.order()
		floor.set_coupon(first, code)
		self.refused(second, code)
		floor.cancel_order(first, reason="test")
		floor.set_coupon(second, code)
		self.assertGreater(self.got(second)[0], 0)

	def test_once_for_each_customer(self):
		code = self.code()
		self.coupon(code, max_uses_per_customer=1)
		phones = ["0109" + frappe.generate_hash(length=12).translate(str.maketrans("abcdef", "123456"))[:7] for _i in range(2)]
		self.refused(self.order(), code)  # nobody to count it for
		floor.set_coupon(self.order(customer_name="A", phone=phones[0]), code)
		self.refused(self.order(customer_name="A", phone=phones[0]), code)
		floor.set_coupon(self.order(customer_name="B", phone=phones[1]), code)

	def test_when_it_is_not_on(self):
		late, off, dine = self.code(), self.code(), self.code()
		self.coupon(late, valid_upto=add_days(nowdate(), -1))
		self.coupon(off, enabled=0)
		self.coupon(dine, takeaway=0, delivery=0)
		order = self.order()
		for code in (late, off, dine, "NO-SUCH-CODE"):
			with self.subTest(code):
				self.refused(order, code)

	def test_not_with_another_discount(self):
		code = self.code()
		self.coupon(code)
		order = self.order()
		floor.apply_discount(order, 5)
		self.refused(order, code)
		floor.apply_discount(order, 0)
		floor.set_coupon(order, code)
		with self.assertRaises(frappe.ValidationError):
			floor.apply_discount(order, 5)

	def test_dishes_on_offer_are_left_out_unless_it_says_so(self):
		order = self.order(2)
		line = frappe.get_doc("Resto Order", order).items[0].name
		floor.set_line_discount(order, line, 5)
		alone, both = self.code(), self.code()
		self.coupon(alone)
		self.coupon(both, coupon_on_discounted=1)
		floor.set_coupon(order, alone)
		self.assertEqual(self.got(order)[0], 0)
		floor.set_coupon(order, both)
		off, total, _has = self.got(order)
		self.assertEqual(off, flt(total * 0.2, 2))

	def test_on_the_invoice_and_kept_once_a_part_is_paid(self):
		code = self.code()
		name = self.coupon(code)
		order = self.order(1)
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": 1, "notes": "second"}]))
		floor.set_coupon(order, code)
		off = self.got(order)[0]
		rows = frappe.get_doc("Resto Order", order).items
		total = 0
		for lines in ({rows[0].name: 1}, None):
			lines = json.dumps(lines) if lines else None
			bill = floor.get_bill(order, lines)
			res = floor.settle(order, json.dumps([{"mode_of_payment": "Cash", "amount": bill["payable"]}]), lines=lines)
			si = frappe.get_doc("Sales Invoice", res["sales_invoice"])
			self.assertEqual(si.resto_coupon, name)
			total += flt(si.discount_amount)
			if lines:
				self.refused(order, "")
		self.assertEqual(flt(total, 2), off)

	def test_the_code_stays_with_the_managers(self):
		code = self.code()
		self.coupon(code)
		self.assertNotIn(code, json.dumps(offers.all_offers(), default=str))
		self.assertNotIn(code, json.dumps(floor.get_menu(), default=str))
		self.assertEqual(frappe.get_meta("Resto Offer").get_field("coupon_code").permlevel, 1)

	def test_the_codes_form(self):
		self.assertEqual(coupons.code_of(" eid ٢٠٢٧ "), "EID2027")
		code = self.code()
		self.coupon(code)
		for kw in ({"coupon_code": code.lower()}, {"coupon_code": "A"}, {"discount_percentage": 0}, {"discount_percentage": 120}):
			with self.subTest(kw), self.assertRaises(frappe.ValidationError):
				self.coupon(**{"code": self.code(), **kw})
		self.assertIn("coupon", approval.ACTIONS)
