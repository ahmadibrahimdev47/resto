"""Delivery areas and fees changed from them (D-365).

bench --site test.resto run-tests --module resto.tests.test_delivery
"""

import json

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt, nowdate

from resto.resto import approval, delivery, floor
from resto.resto.report.resto_delivery_by_area.resto_delivery_by_area import execute as by_area
from resto.resto.report.resto_voids_and_discounts.resto_voids_and_discounts import execute as voids
from resto.tests import fixtures as fx
from resto.tests.test_floor_customers_shift import CASHIER, MANAGER_USER, _manager

PIN = "4321"
FIELDS = ("require_pos_shift", "require_manager_pin", "delivery_fee", "delivery_fee_approval")


class TestDelivery(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		fx.ensure_setup()
		_manager()

	def setUp(self):
		frappe.set_user(MANAGER_USER)
		approval.set_my_pin(PIN)
		frappe.set_user("Administrator")
		self._kept = {f: frappe.db.get_single_value("Resto Settings", f) for f in FIELDS}
		self.settings(
			zones=[("Near", 15), ("Far", 50)], require_pos_shift=0, require_manager_pin=1, delivery_fee=20, delivery_fee_approval=0
		)

	def tearDown(self):
		frappe.set_user("Administrator")
		self.settings(zones=[], **self._kept)

	def settings(self, zones=None, **values):
		doc = frappe.get_doc("Resto Settings")
		doc.update(values)
		if zones is not None:
			doc.set("delivery_zones", [{"zone": z, "fee": fee} for z, fee in zones])
		doc.flags.ignore_mandatory = True
		doc.save()
		frappe.clear_document_cache("Resto Settings", "Resto Settings")

	def order(self, zone=None, dishes=1, **kw):
		name = floor.create_order(order_type="Delivery", customer_name="Area Guest", address="Street 1", delivery_zone=zone, **kw)
		if dishes:
			floor.add_items(name, json.dumps([{"item_code": "DISH-FRIES", "qty": dishes}]))
		return name

	def fee(self, order):
		return frappe.db.get_value("Resto Order", order, ["delivery_fee", "usual_delivery_fee", "delivery_fee_by"])

	def logs(self, order):
		return frappe.get_all("Resto Approval Log", filters={"reference": order}, fields=["action", "amount", "result", "approver", "details"])

	def test_the_area_gives_the_fee_and_no_area_the_default(self):
		self.assertEqual(self.fee(self.order()), (20, 20, None))
		order = self.order("Far")
		self.assertEqual(self.fee(order), (50, 50, None))
		floor.set_delivery(order, delivery_zone="Near")
		self.assertEqual(self.fee(order), (15, 15, None))
		self.assertEqual(self.logs(order), [])
		with self.assertRaises(frappe.ValidationError):
			floor.set_delivery(order, delivery_zone="Nowhere")

	def test_a_changed_fee_is_logged_marked_and_reported(self):
		order = self.order("Far")
		frappe.set_user(CASHIER)
		floor.set_delivery(order, delivery_fee=0)
		self.assertEqual(self.fee(order), (0, 50, CASHIER))
		(log,) = self.logs(order)
		self.assertEqual((flt(log.amount), log.result, log.approver), (50, "Approved", CASHIER))
		self.assertIn("Far", log.details)
		# The same fee saved again with the driver's status is not a change.
		floor.set_delivery(order, delivery_status="Out for Delivery", delivery_fee=0)
		self.assertEqual(len(self.logs(order)), 1)
		frappe.set_user("Administrator")
		today = {"company": fx.COMPANY, "from_date": nowdate(), "to_date": nowdate()}
		row = next(d for d in voids({**today, "type": "Delivery Fees"})[1] if d.resto_order == order)
		self.assertEqual((flt(row.usual), flt(row.fee), flt(row.less_by), row.changed_by), (50, 0, 50, CASHIER))
		# Back to the area's fee: no mark left.
		floor.set_delivery(order, delivery_fee=50)
		self.assertEqual(self.fee(order), (50, 50, None))

	def test_a_fee_typed_with_a_new_area_is_kept(self):
		order = self.order("Near")
		floor.set_delivery(order, delivery_zone="Far", delivery_fee=15)  # the old fee, typed on purpose
		self.assertEqual(self.fee(order), (15, 50, "Administrator"))

	def test_with_the_setting_on_it_needs_a_manager(self):
		self.settings(delivery_fee_approval=1)
		order = self.order("Far")
		frappe.set_user(CASHIER)
		self.assertTrue(floor.get_floor()["delivery_fee_approval"])
		with self.assertRaises(approval.ApprovalRequired):
			floor.set_delivery(order, delivery_fee=10)
		floor.set_delivery(order, delivery_fee=10, approver=MANAGER_USER, pin=PIN)
		self.assertEqual(self.fee(order), (10, 50, CASHIER))
		floor.set_delivery(order, delivery_zone="Near")  # an area's own fee needs nobody
		self.assertEqual(self.fee(order), (15, 15, None))

	def test_the_customers_area_is_remembered(self):
		phone = "0101" + frappe.generate_hash(length=12).translate(str.maketrans("abcdef", "123456"))[:7]
		first = self.order("Far", phone=phone, new_customer=1)
		customer = frappe.db.get_value("Resto Order", first, "customer")
		self.assertEqual(delivery.customer_zone(customer), "Far")
		again = floor.create_order(order_type="Delivery", customer=customer, address="Street 1")
		self.assertEqual(self.fee(again)[0], 50)

	def test_billed_once_with_its_area_and_counted_by_area(self):
		today = {"company": fx.COMPANY, "from_date": nowdate(), "to_date": nowdate()}
		before = next((d for d in by_area(dict(today))[1] if d.zone == "Far"), None)
		order = self.order("Far", dishes=2)
		bill = floor.get_bill(order)
		res = floor.settle(order, json.dumps([{"mode_of_payment": "Cash", "amount": bill["payable"]}]))
		si = frappe.get_doc("Sales Invoice", res["sales_invoice"])
		row = next(d for d in si.items if d.item_code == "DELIVERY-FEE")
		self.assertEqual(flt(row.rate), 50)
		self.assertIn("Far", row.description)
		floor.set_delivery(order, delivery_status="Delivered", delivery_fee=50)  # paid: the status still moves
		with self.assertRaises(frappe.ValidationError):
			floor.set_delivery(order, delivery_fee=10)
		after = next(d for d in by_area(dict(today))[1] if d.zone == "Far")
		self.assertEqual(after.orders - (before.orders if before else 0), 1)
		self.assertEqual(flt(after.fees) - (flt(before.fees) if before else 0), 50)

	def test_a_waiter_picks_the_area_but_types_no_fee(self):
		order = self.order("Far")
		doc = frappe.get_doc("Resto Order", order)
		doc.before_doc = frappe.get_doc("Resto Order", order)
		doc.delivery_fee = 5
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			delivery.check(doc)

	def test_the_list_of_areas_is_checked(self):
		for zones in ([("A", 10), ("A", 20)], [("A", -5)]):
			with self.subTest(zones), self.assertRaises(frappe.ValidationError):
				self.settings(zones=zones)
