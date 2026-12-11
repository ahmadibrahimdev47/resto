"""Report "Resto Offers and Discounts" (D-372): what each offer and coupon gave away and left.

bench --site test.resto run-tests --module resto.tests.test_offers_report
"""

import json

import frappe
from frappe.utils import flt, nowdate

from resto.resto import floor
from resto.resto.report.resto_daily_sales import resto_daily_sales as daily
from resto.resto.report.resto_offers_and_discounts import resto_offers_and_discounts as report
from resto.tests import fixtures as fx
from resto.tests.test_offers import OfferCase

FILTERS = {"company": fx.COMPANY, "from_date": nowdate(), "to_date": nowdate()}


class TestOffersReport(OfferCase):
	SETTINGS = {**OfferCase.SETTINGS, "coupons": 1}

	def run_report(self, **kw):
		_columns, rows, _m, _chart, summary = report.execute({**FILTERS, **kw})
		return rows, {s["label"]: flt(s["value"]) for s in summary}

	def given(self):
		rows, summary = self.run_report()
		return {r["label"]: r for r in rows if not r.get("is_total")}, summary

	def pay(self, order):
		bill = floor.get_bill(order)
		r = floor.settle(order, json.dumps([{"mode_of_payment": "Cash", "amount": bill["payable"]}]))
		return frappe.get_doc("Sales Invoice", r["sales_invoice"])

	def test_an_offer_a_coupon_and_hand_discounts_each_on_their_own(self):
		before, figures = self.given()
		offer = self.offer("Fries 25", ["DISH-FRIES"], discount_percentage=25)
		fries = self.pay(self.order(("DISH-FRIES", 4)))  # 160 less 40
		code = "R" + frappe.generate_hash(length=8).upper()
		coupon = self.offer("Report Coupon", [], offer_type="Coupon", coupon_code=code, discount_percentage=10)
		order = self.order(("DRK-COLA", 4))  # 100
		floor.set_coupon(order, code)
		cola = self.pay(order)
		order = self.order(("DRK-COLA", 2))  # 50
		floor.apply_discount(order, percentage=20, reason="Guest waited")
		self.pay(order)

		rows, summary = self.given()
		row = rows[offer]
		self.assertEqual((row["orders"], flt(row["qty"]), flt(row["discount"]), round(row["discount_share"])), (1, 4, 40, 25))
		self.assertEqual(flt(row["net_sales"], 2), flt(fries.base_net_total, 2))
		self.assertGreater(row["cost"], 0)
		self.assertEqual(flt(row["left"], 2), flt(row["net_sales"] - row["cost"], 2))
		self.assertEqual((rows[coupon]["orders"], flt(rows[coupon]["discount"], 2)), (1, flt(cola.base_discount_amount, 2)))
		self.assertGreater(flt(cola.base_discount_amount), 0)
		hand = frappe._(report.HAND_ORDER)
		self.assertGreater(flt(rows[hand]["discount"]), flt((before.get(hand) or {}).get("discount")))
		self.assertGreater(summary[frappe._("By Coupons")], figures[frappe._("By Coupons")])

		# One bill each, under its offer; and the same total as the daily sales.
		bills, only = self.run_report(view="Bills", offer=offer)
		self.assertEqual([b["sales_invoice"] for b in bills], [fries.name])
		self.assertEqual(only[frappe._("Discount Given")], 40)
		day = next(r for r in daily.execute(dict(FILTERS))[1] if not r.get("is_total"))
		self.assertAlmostEqual(summary[frappe._("Discount Given")], flt(day["discount"]), 2)

	def test_a_return_is_taken_off_the_offer(self):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		offer = self.offer("Fries back", ["DISH-FRIES"], discount_percentage=50)
		si = self.pay(self.order(("DISH-FRIES", 2)))
		ret = make_sales_return(si.name)
		ret.insert()
		ret.submit()
		row = self.given()[0][offer]
		self.assertEqual((row["orders"], flt(row["qty"]), flt(row["discount"], 2), flt(row["net_sales"], 2)), (1, 0, 0, 0))
