"""Report "Resto Offline Orders" (D-362): the papers a device printed with no connection, against
the orders and invoices they became.

bench --site test.resto run-tests --module resto.tests.test_offline_report
"""

import json

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import nowdate

from resto.resto import floor, kitchen, offline
from resto.resto.report.resto_kitchen_vs_invoices import resto_kitchen_vs_invoices as kvi
from resto.resto.report.resto_offline_orders import resto_offline_orders as report
from resto.tests import fixtures as fx


class TestOfflineReport(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		fx.ensure_setup()

	def setUp(self):
		frappe.set_user("Administrator")
		self._kept = {f: frappe.db.get_single_value("Resto Settings", f) for f in ("require_pos_shift", "full_offline")}
		frappe.db.set_single_value("Resto Settings", "require_pos_shift", 0)
		frappe.db.set_single_value("Resto Settings", "full_offline", 1)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")

	def tearDown(self):
		frappe.set_user("Administrator")
		for f, v in self._kept.items():
			frappe.db.set_single_value("Resto Settings", f, v)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")

	def made(self, qty=2, printed=None):
		"""(its order, its temporary number): made on a device with no connection, its dishes printed there."""
		ref = frappe.generate_hash(length=10)
		no = f"T9-{ref}"
		order = offline.sync_offline_order(
			order=f"OFF-{no}", offline_id=ref, order_type="Takeaway", customer_name="Offline Guest", device="T9"
		)["synced"]
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": qty}]), kitchen_printed=1)
		floor.send_to_kitchen(order, printed=json.dumps({"DISH-FRIES": printed or qty}), op=f"send{ref}")
		return order, no

	def pay(self, order, **kw):
		bill = floor.get_bill(order, **kw)
		return floor.settle(order, json.dumps([{"mode_of_payment": "Cash", "amount": bill["payable"]}]), **kw)

	def rows(self, no, **filters):
		"""(the order's row, its dishes) of a temporary number."""
		_c, data, _m, _ch, _s = report.execute(
			{"company": fx.COMPANY, "from_date": nowdate(), "to_date": nowdate(), "temp_no": no, **filters}
		)
		parents = [d for d in data if not d.indent]
		self.assertLessEqual(len(parents), 1)
		return (parents[0] if parents else None), [d for d in data if d.indent]

	def test_the_number_is_kept_from_the_paper_to_the_invoice(self):
		order, no = self.made()
		ticket = frappe.get_all("Resto Kitchen Ticket", filters={"resto_order": order}, fields=["offline_no", "printed_offline", "printed"])
		self.assertEqual([(t.offline_no, t.printed_offline, t.printed) for t in ticket], [(no, 1, 1)])
		self.assertEqual([t["printed_offline"] for t in kitchen.get_tickets() if t["order"] == order], [1], "the kitchen screen says so")
		self.assertEqual(self.rows(no)[0].result, kvi.OPEN)
		self.pay(order)
		invoices = frappe.get_all("Sales Invoice", filters={"resto_order": order}, fields=["name", "resto_offline_no"])
		self.assertEqual([i.resto_offline_no for i in invoices], [no])
		parent, (dish,) = self.rows(no)
		self.assertEqual((parent.result, parent.resto_order, parent.device), (kvi.BILLED, order, "T9"))
		self.assertEqual(parent.sales_invoice, invoices[0].name)
		self.assertEqual((dish.printed_qty, dish.billed_qty, dish.difference), (2, 2, 0))
		self.assertEqual(dish.sales_invoice, invoices[0].name)
		# Nothing to look at.
		self.assertIsNone(self.rows(no, show="Exceptions")[0])

	def test_a_ticket_sent_as_usual_has_no_temporary_number(self):
		order = floor.create_order(order_type="Takeaway", customer_name="Usual Guest")
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": 1}]))
		floor.send_to_kitchen(order)
		ticket = frappe.db.get_value("Resto Kitchen Ticket", {"resto_order": order}, ["offline_no", "printed_offline"], as_dict=True)
		self.assertFalse(ticket.offline_no or ticket.printed_offline)
		self.pay(order)
		self.assertFalse(frappe.db.get_value("Sales Invoice", {"resto_order": order}, "resto_offline_no"))

	def test_printed_and_cancelled_shows_as_never_billed(self):
		order, no = self.made()
		floor.cancel_order(order, "Guest left")
		parent, (dish,) = self.rows(no, show="Exceptions")
		self.assertEqual((parent.result, dish.result), (kvi.CANCELLED, kvi.CANCELLED))
		self.assertEqual((dish.printed_qty, dish.billed_qty), (2, 0))

	def test_printed_and_not_on_the_order_is_listed(self):
		# Two on the paper; one was on the order once the connection was back.
		order, no = self.made(qty=1, printed=2)
		self.pay(order)
		parent, dishes = self.rows(no)
		self.assertEqual(parent.result, report.NOT_ON_ORDER)
		self.assertEqual(sorted((d.result, d.printed_qty) for d in dishes), sorted([(kvi.BILLED, 1), (report.NOT_ON_ORDER, 1)]))
		self.assertGreater(next(d.printed_amount for d in dishes if d.result == report.NOT_ON_ORDER), 0)
		log = next(r for r in offline.review()["open"] if r.resto_order == order)
		self.assertEqual((log.status, log.temp_no, log.retry), ("Needs Review", no, 0))
		# Looked at: no longer an exception, still in the report.
		offline.mark_fixed(log.name, note="Not made")
		parent, _dishes = self.rows(no)
		self.assertEqual(parent.result, report.FIXED)
		self.assertIn("Not made", parent.note)

	def test_an_order_never_saved_is_listed_with_what_was_printed(self):
		ref = frappe.generate_hash(length=10)
		items = [
			{"item_code": "DISH-FRIES", "item_name": "Fries", "qty": 3, "kitchen_status": "Sent"},
			{"item_code": "DISH-FRIES", "item_name": "Fries", "qty": 1, "kitchen_status": "Not Sent"},
		]
		offline.log_refused(
			ref, order=f"OFF-T9-{ref}", method="sync_offline_order", message="Refused", device="T9", details=json.dumps({"items": items})
		)
		parent, (dish,) = self.rows(f"T9-{ref}")
		self.assertEqual((parent.result, parent.resto_order), (report.NOT_SAVED, None))
		self.assertEqual((dish.printed_qty, dish.billed_qty), (3, 0))

	def test_an_order_merged_into_another_keeps_its_papers(self):
		order, no = self.made()
		target = floor.create_order(order_type="Takeaway", customer_name="Other Guest")
		floor.add_items(target, json.dumps([{"item_code": "DISH-FRIES", "qty": 1}]))
		floor.send_to_kitchen(target)
		floor.merge_orders(target, order)
		self.pay(target)
		self.assertEqual(frappe.db.get_value("Sales Invoice", {"resto_order": target}, "resto_offline_no"), no)
		parent, (dish,) = self.rows(no)
		self.assertEqual((parent.result, parent.resto_order), (kvi.BILLED, order))
		self.assertIn(target, parent.note)
		self.assertEqual((dish.printed_qty, dish.billed_qty), (2, 2))

	def test_a_paper_is_found_by_its_number_in_the_kitchen(self):
		order, no = self.made()
		found = kitchen.kds_day_tickets(search=no)["tickets"]
		self.assertEqual([(t.order, t.offline_no) for t in found], [(order, no)])

	def test_the_device_filter(self):
		_order, no = self.made()
		self.assertIsNotNone(self.rows(no, device="t9")[0])
		self.assertIsNone(self.rows(no, device="OTHER")[0])
