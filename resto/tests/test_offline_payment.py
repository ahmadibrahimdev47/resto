"""A bill paid on a device while the server was away (D-377): billed once, as it was paid; not billed,
the money taken is listed with the reason, and the payment card starts with it.

bench --site test.resto run-tests --module resto.tests.test_offline_payment
"""

import json

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, flt, get_datetime, now_datetime, nowdate

from resto.resto import floor, offline, shift
from resto.tests import fixtures as fx

CASHIER = "cashier@resto.test"


class TestOfflinePayment(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		fx.ensure_setup()

	def setUp(self):
		frappe.set_user("Administrator")
		self._kept = {f: frappe.db.get_single_value("Resto Settings", f) for f in ("require_pos_shift", "full_offline")}
		self.settings(require_pos_shift=0, full_offline=1)

	def tearDown(self):
		frappe.set_user("Administrator")
		self.settings(**self._kept)

	def settings(self, **values):
		for f, v in values.items():
			frappe.db.set_single_value("Resto Settings", f, v)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")

	def made(self, qty=2, send=True, **kw):
		"""An order made on a device with no connection, its dishes printed there."""
		ref = frappe.generate_hash(length=10)
		order = offline.sync_offline_order(
			**{"order": f"OFF-T8-{ref}", "offline_id": ref, "order_type": "Takeaway", "customer_name": "Offline Guest", "device": "T8", **kw}
		)["synced"]
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": qty}]), kitchen_printed=1)
		if send:
			floor.send_to_kitchen(order, printed=json.dumps({"DISH-FRIES": qty}), op=f"send{ref}")
		return order

	def pay(self, order, expected, ref=None, payments=None, **kw):
		ref = ref or frappe.generate_hash(length=20)
		payments = payments or [{"mode_of_payment": "Cash", "amount": expected}, {"mode_of_payment": "Card", "amount": 0}]
		return ref, offline.settle_offline(order, json.dumps(payments), expected, ref, op=ref, view=1, **kw)

	def payable(self, order):
		return floor.get_bill(order)["payable"]

	def log(self, ref):
		return frappe.get_doc("Resto Offline Log", ref)

	def invoices(self, order):
		return frappe.get_all("Sales Invoice", filters={"resto_order": order, "docstatus": 1}, pluck="name")

	def test_billed_once_as_it_was_paid(self):
		order = self.made()
		due = self.payable(order)
		paid_at = add_to_date(now_datetime(), minutes=-20)
		cash = [{"mode_of_payment": "Cash", "amount": due + 20}]
		ref, r = self.pay(order, due, payments=cash, paid_at=str(paid_at), device="T8")
		again = self.pay(order, due, ref=ref, payments=cash)[1]
		self.assertEqual(r, again)
		self.assertEqual(r["review"], 0)
		self.assertEqual(self.invoices(order), [r["sales_invoice"]])
		si = frappe.get_doc("Sales Invoice", r["sales_invoice"])
		self.assertEqual((flt(si.change_amount), flt(si.outstanding_amount)), (20, 0))
		self.assertEqual(frappe.db.get_value("Resto Order", order, "status"), "Paid")
		log = self.log(ref)
		self.assertEqual((log.kind, log.status, log.resto_order, log.sales_invoice), ("Payment", "Synced", order, si.name))
		self.assertEqual((flt(log.paid_amount), log.device), (flt(due), "T8"))
		self.assertLess(abs((get_datetime(log.made_at) - get_datetime(paid_at)).total_seconds()), 2)
		self.assertNotIn(ref, [x.name for x in offline.review()["open"]])

	def test_an_order_by_its_temporary_number(self):
		order = self.made()
		temp = frappe.db.get_value("Resto Order", order, "offline_no")
		_ref, r = self.pay(f"OFF-{temp}", self.payable(order))
		self.assertEqual((r["order"], r["review"]), (order, 0))

	def test_a_payment_billed_whose_answer_was_lost_is_not_billed_again(self):
		# Paid through the server, the answer lost, then completed on the device with the same id.
		order = self.made()
		due = self.payable(order)
		ref = frappe.generate_hash(length=20)
		si = floor.settle(order, json.dumps([{"mode_of_payment": "Cash", "amount": due}]), expected=due, request_id=ref)["sales_invoice"]
		_ref, r = self.pay(order, due, ref=ref)
		self.assertEqual((r["sales_invoice"], r["review"]), (si, 0))
		self.assertEqual(self.invoices(order), [si])

	def test_another_bill_on_the_server_keeps_the_money_on_record(self):
		order = self.made(qty=1)
		due = self.payable(order)
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": 1}]), kitchen_printed=1)
		floor.send_to_kitchen(order, printed=json.dumps({"DISH-FRIES": 1}), op=frappe.generate_hash(length=20))
		told = len(frappe.message_log)
		ref, r = self.pay(order, due, payments=[{"mode_of_payment": "Cash", "amount": due + 10}])
		self.assertEqual((r["review"], r["sales_invoice"]), (1, None))
		self.assertEqual(len(frappe.message_log), told, "the screen is answered, not refused")
		self.assertEqual(self.invoices(order), [])
		self.assertEqual(frappe.db.get_value("Resto Order", order, "status"), "Open")
		log = self.log(ref)
		self.assertEqual((log.status, flt(log.paid_amount)), ("Failed", flt(due)))
		row = next(x for x in offline.review()["open"] if x.name == ref)
		self.assertEqual((row.kind, row.retry), ("Payment", 1))
		# Asked again by the device: still the one row.
		self.assertEqual(self.pay(order, due, ref=ref)[1]["review"], 1)
		self.assertEqual(self.invoices(order), [])

		# The payment card starts with it; completed there, the row is fixed.
		bill = floor.get_bill(order)
		self.assertEqual(flt(bill["offline_paid"]["amount"]), flt(due))
		self.assertEqual([p["amount"] for p in bill["offline_paid"]["payments"]], [due + 10])
		si = floor.settle(order, json.dumps([{"mode_of_payment": "Cash", "amount": bill["payable"]}]), expected=bill["payable"])["sales_invoice"]
		log.reload()
		self.assertEqual((log.status, log.sales_invoice), ("Fixed", si))

	def test_a_closed_shift_lists_it_and_it_is_billed_once_open(self):
		order = self.made()
		due = self.payable(order)
		frappe.db.sql("update `tabResto Shift` set status = 'Closed' where status = 'Open'")
		self.settings(require_pos_shift=1)
		frappe.set_user(CASHIER)
		ref, r = self.pay(order, due)
		self.assertEqual(r["review"], 1)
		self.assertRaises(frappe.ValidationError, offline.retry, ref)
		self.assertEqual(self.log(ref).status, "Failed")
		name = shift.open_shift(json.dumps({"Cash": 100}))
		self.assertEqual(offline.retry(ref), "Fixed")
		log = self.log(ref)
		self.assertEqual(self.invoices(order), [log.sales_invoice])
		self.assertEqual(frappe.db.get_value("Sales Invoice", log.sales_invoice, "resto_shift"), name)
		cash = next(x for x in shift.compute(frappe.get_doc("Resto Shift", name))["rows"] if x["mode_of_payment"] == "Cash")
		self.assertEqual(flt(cash["expected_amount"]), flt(100 + due, 2))

	def test_all_of_a_cashiers_payments_are_billed_again(self):
		mine, other = [self.made(), self.made()], self.made()
		frappe.db.sql("update `tabResto Shift` set status = 'Closed' where status = 'Open'")
		self.settings(require_pos_shift=1)
		_ref, r = self.pay(other, self.payable(other))
		self.assertEqual(r["review"], 1)
		frappe.set_user(CASHIER)
		refs = [self.pay(o, self.payable(o))[0] for o in mine]
		self.assertEqual(offline.bill_again(), {"billed": 0, "left": 2})
		# Older than the days the review goes back to, money is still listed.
		frappe.db.set_value("Resto Offline Log", refs[0], "creation", add_to_date(now_datetime(), days=-9), update_modified=False)
		self.assertIn(refs[0], [x.name for x in offline.review()["open"]])
		shift.open_shift(json.dumps({"Cash": 0}))
		self.assertEqual(offline.bill_again(), {"billed": 2, "left": 0})
		self.assertEqual([self.log(x).status for x in refs], ["Fixed", "Fixed"])
		self.assertEqual(self.invoices(other), [], "another's drawer")

	def refused(self, due, qty=2, jobs=True):
		"""An order the server would not save, its dishes printed and paid on the device: the two rows the
		device reports. jobs: its changes with it, or only its dishes (an older screen)."""
		no = f"T8-{frappe.generate_hash(length=8)}"
		temp, ref, pay = f"OFF-{no}", frappe.generate_hash(length=20), frappe.generate_hash(length=20)
		args = {
			"order": temp, "offline_id": frappe.generate_hash(length=24), "order_type": "Takeaway", "customer_name": "Offline Guest",
			"guests": 1, "table": None, "new_customer": 0, "made_at": str(add_to_date(now_datetime(), minutes=-30)), "device": "T8",
			"items": [{"item_code": "DISH-FRIES", "item_name": "Fries", "qty": qty, "kitchen_status": "Sent"}],
		}
		if jobs:
			args["jobs"] = [
				{"method": "add_items", "op": frappe.generate_hash(length=20), "args": {"order": temp, "items": [{"item_code": "DISH-FRIES", "qty": qty}], "kitchen_printed": 1}},
				{"method": "send_to_kitchen", "op": frappe.generate_hash(length=20), "args": {"order": temp, "printed": {"DISH-FRIES": qty}, "lines": []}},
			]
		offline.log_refused(ref, order=temp, method="sync_offline_order", label="New order", message="Refused", device="T8", details=json.dumps(args))
		offline.log_refused(
			pay, order=temp, method="resto.resto.offline.settle_offline", message="Refused", device="T8",
			details=json.dumps({"order": temp, "payments": json.dumps([{"mode_of_payment": "Cash", "amount": due}]), "expected": due, "request_id": pay}),
		)
		return ref, pay

	def test_a_refused_order_is_sent_again_with_its_payment(self):
		due = self.payable(self.made())
		frappe.set_user(CASHIER)
		for jobs in (True, False):
			ref, pay = self.refused(due, jobs=jobs)
			rows = {x.name: x for x in offline.review()["open"]}
			self.assertEqual((rows[ref].retry, rows[ref].dishes, rows[pay].retry), (1, "2 × Fries", 1))
			# From the order's row, then from the payment's; the mode itself may be off by now.
			self.settings(full_offline=0)
			self.assertEqual(offline.retry(ref if jobs else pay), "Fixed")
			self.settings(full_offline=1)
			order = self.log(ref).resto_order
			self.assertEqual((self.log(ref).status, self.log(pay).status), ("Fixed", "Fixed"))
			self.assertEqual(self.log(pay).resto_order, order)
			self.assertEqual(self.invoices(order), [self.log(pay).sales_invoice])
			self.assertEqual(flt(self.log(pay).paid_amount), flt(due))
			self.assertRaises(frappe.ValidationError, offline.retry, ref)

	def test_refused_orders_wait_for_the_shift_and_are_billed_together(self):
		due = self.payable(self.made())
		frappe.db.sql("update `tabResto Shift` set status = 'Closed' where status = 'Open'")
		self.settings(require_pos_shift=1)
		frappe.set_user(CASHIER)
		first, second = self.refused(due), self.refused(due)
		# The order is saved, its payment still needs the shift.
		self.assertEqual(offline.retry(first[1]), "Failed")
		self.assertEqual(self.log(first[0]).status, "Fixed")
		self.assertEqual(self.log(first[1]).resto_order, self.log(first[0]).resto_order)
		shift.open_shift(json.dumps({"Cash": 0}))
		self.assertEqual(offline.bill_again(), {"billed": 2, "left": 0})
		for ref, pay in (first, second):
			self.assertEqual(len(self.invoices(self.log(ref).resto_order)), 1)
			self.assertEqual(self.log(pay).status, "Fixed")

	def test_an_order_made_with_no_shift_is_done_once_billed(self):
		frappe.db.sql("update `tabResto Shift` set status = 'Closed' where status = 'Open'")
		self.settings(require_pos_shift=1)
		frappe.set_user(CASHIER)
		plain, noted = self.made(), self.made(order_type="Dine In")  # the second lost its table too
		rows = {o: frappe.db.get_value("Resto Offline Log", {"resto_order": o, "kind": "Order"}, "name") for o in (plain, noted)}
		shift.open_shift(json.dumps({"Cash": 0}))
		for order in rows:
			self.assertEqual(self.log(rows[order]).status, "Needs Review")
			due = self.payable(order)
			floor.settle(order, json.dumps([{"mode_of_payment": "Cash", "amount": due}]), expected=due)
		self.assertEqual(self.log(rows[plain]).status, "Fixed")
		self.assertTrue(self.log(rows[plain]).sales_invoice)
		self.assertEqual(self.log(rows[noted]).status, "Needs Review", "its other note is still to look at")

	def test_a_refused_orders_dish_refused_again_is_listed(self):
		due = self.payable(self.made())
		ref, pay = self.refused(due)
		details = json.loads(self.log(ref).details)
		details["args"]["jobs"].append({"method": "add_items", "op": frappe.generate_hash(length=20), "label": "1 × Gone", "args": {"items": [{"item_code": "NO-SUCH-DISH", "qty": 1}]}})
		frappe.db.set_value("Resto Offline Log", ref, "details", json.dumps(details))
		self.assertEqual(offline.retry(ref), "Fixed")
		self.assertEqual(self.log(pay).status, "Fixed", "what was on the order is billed")
		row = frappe.get_all("Resto Offline Log", filters={"resto_order": self.log(ref).resto_order, "kind": "Change", "status": "Failed"}, fields=["message"])
		self.assertEqual(len(row), 1)
		self.assertIn("Gone", row[0].message)

	def test_the_shift_checklist_names_the_money_not_billed(self):
		kept = frappe.db.get_single_value("Resto Settings", "shift_checklist")
		self.addCleanup(lambda: self.settings(shift_checklist=kept))
		self.settings(shift_checklist=1)
		frappe.db.sql("update `tabResto Shift` set status = 'Closed' where status = 'Open'")
		order = self.made(qty=1)
		due = self.payable(order)
		frappe.set_user(CASHIER)
		shift.open_shift(json.dumps({"Cash": 0}))
		line = lambda: next(x for x in shift.close_checklist()["lines"] if x["key"] == "offline_payments")  # noqa: E731
		self.assertEqual((line()["ok"], line()["link"]), (1, None))
		ref, r = self.pay(order, due + 5)
		self.assertEqual(r["review"], 1)
		self.assertEqual((line()["ok"], line()["count"], line()["link"]), (0, 1, {"review": 1}))
		offline.mark_fixed(ref)
		self.assertEqual(line()["ok"], 1)

	def test_a_dish_whose_ticket_was_refused_is_not_cooked_again(self):
		order = self.made(send=False)
		ref, r = self.pay(order, self.payable(order))
		self.assertEqual(r["review"], 1)
		self.assertFalse(frappe.db.exists("Resto Kitchen Ticket", {"resto_order": order}))
		self.assertEqual(self.log(ref).status, "Failed")

	def test_paid_meanwhile_on_another_device(self):
		order = self.made()
		due = self.payable(order)
		floor.settle(order, json.dumps([{"mode_of_payment": "Card", "amount": due}]), expected=due)
		ref, r = self.pay(order, due)
		self.assertEqual(r["review"], 1)
		self.assertEqual(len(self.invoices(order)), 1)
		self.assertEqual(next(x for x in offline.review()["open"] if x.name == ref).retry, 0)

	def test_the_money_of_an_order_never_saved(self):
		args = {"payments": json.dumps([{"mode_of_payment": "Cash", "amount": 90}]), "expected": 80}
		ref = frappe.generate_hash(length=20)
		offline.log_refused(
			ref, order="OFF-T8-none", method="resto.resto.offline.settle_offline", message="Not saved", details=json.dumps(args)
		)
		log = self.log(ref)
		self.assertEqual((log.kind, log.status, flt(log.paid_amount)), ("Payment", "Failed", 80))
		self.assertIn("Not saved", log.message)
		_ref, r = self.pay("OFF-T8-none2", 50)
		self.assertEqual((r["review"], r["order"]), (1, None))
		self.assertEqual(next(x for x in offline.review()["open"] if x.name == ref).retry, 0)

	def test_the_receipt_is_not_printed_again(self):
		from unittest.mock import patch

		order = self.made()
		with patch("resto.resto.printing.queue_receipt") as queued:
			self.pay(order, self.payable(order))
			self.assertFalse(queued.called)
			other = self.made()
			due = self.payable(other)
			floor.settle(other, json.dumps([{"mode_of_payment": "Cash", "amount": due}]), expected=due)
			self.assertTrue(queued.called)

	def test_the_report_shows_its_invoice(self):
		from resto.resto.report.resto_offline_orders import resto_offline_orders as report

		order = self.made()
		no = frappe.db.get_value("Resto Order", order, "offline_no")
		_ref, r = self.pay(order, self.payable(order))
		data = report.execute({"company": fx.COMPANY, "from_date": nowdate(), "to_date": nowdate(), "temp_no": no})[1]
		parents = [d for d in data if not d.indent]
		self.assertEqual([p.sales_invoice for p in parents], [r["sales_invoice"]])

	def test_the_floor_gives_the_payment_methods(self):
		frappe.set_user(CASHIER)
		modes = floor.get_floor()["payment_modes"]
		bill = floor.get_bill(self.made())
		self.assertEqual(modes, bill["payment_modes"])
		self.settings(full_offline=0)
		self.assertEqual(floor.get_floor()["payment_modes"], [])

	def test_the_open_orders_for_the_device(self):
		order, paid = self.made(), self.made()
		due = self.payable(paid)
		floor.settle(paid, json.dumps([{"mode_of_payment": "Cash", "amount": due}]), expected=due)
		views = offline.open_orders(json.dumps([order, paid, "none"]))
		self.assertEqual([v["name"] for v in views], [order])
		self.assertEqual(json.dumps(views[0], default=str), json.dumps(floor.get_order(order), default=str))
		# The floor carries when each was last changed.
		row = next(o for o in floor.get_floor()["orders"] if o.name == order)
		self.assertEqual(str(row.modified), str(views[0]["modified"]))
		self.assertEqual(offline.open_orders("[]"), [])
		frappe.set_user("kitchen@resto.test")
		self.assertRaises(frappe.PermissionError, offline.open_orders, json.dumps([order]))

	def test_only_a_cashier(self):
		order = self.made()
		due = self.payable(order)
		frappe.set_user("waiter@resto.test")
		self.assertRaises(frappe.PermissionError, self.pay, order, due)
