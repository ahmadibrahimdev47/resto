"""Full offline mode (D-360): an order made on a device with no connection is saved once, as it was
made, with what needs a look listed in «مراجعة ما بعد الانقطاع».

bench --site test.resto run-tests --module resto.tests.test_offline_orders
"""

import json

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, get_datetime, now_datetime

from resto.resto import floor, offline, today
from resto.tests import fixtures as fx

TABLE = "T6"
MOVE_TO = "T4"
# Ids of this run: the log is never deleted, so a second run on the same site makes its own.
RUN = frappe.generate_hash(length=6)


def R(ref):
	return f"{ref}{RUN}"


class TestOfflineOrders(IntegrationTestCase):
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
		for name in frappe.get_all("Resto Order", filters={"resto_table": TABLE, "status": ("in", ("Open", "Bill Requested"))}, pluck="name"):
			frappe.db.set_value("Resto Order", name, "status", "Cancelled")

	def tearDown(self):
		frappe.set_user("Administrator")
		for f, v in self._kept.items():
			frappe.db.set_single_value("Resto Settings", f, v)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")

	def sync(self, offline_id, **kw):
		args = {"order": f"OFF-T1-{offline_id[4:7]}", "offline_id": offline_id, "order_type": "Takeaway", "customer_name": "Offline Guest", "device": "T1"}
		args.update(kw)
		return offline.sync_offline_order(**args)

	def log(self, name):
		return frappe.get_doc("Resto Offline Log", name)

	def test_an_order_is_made_once_as_the_device_made_it(self):
		made = add_to_date(now_datetime(), minutes=-12)
		r = self.sync(R("offA001"), made_at=str(made))
		again = self.sync(R("offA001"), made_at=str(made))
		self.assertEqual(r["synced"], again["synced"])
		self.assertEqual(frappe.db.count("Resto Order", {"resto_offline_id": R("offA001")}), 1)
		doc = frappe.get_doc("Resto Order", r["synced"])
		self.assertEqual(doc.offline_no, "T1-001")
		self.assertEqual(doc.order_type, "Takeaway")
		self.assertLess(abs((get_datetime(doc.opened_at) - get_datetime(made)).total_seconds()), 2)
		self.assertEqual(doc.order_no, r["order_no"])
		self.assertEqual(self.log(R("offA001")).status, "Synced")
		self.assertEqual(r["review"], 0)

	def test_an_order_is_made_though_the_shift_was_closed_meanwhile(self):
		frappe.db.sql("update `tabResto Shift` set status = 'Closed' where status = 'Open'")
		frappe.db.set_single_value("Resto Settings", "require_pos_shift", 1)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")
		self.assertRaises(frappe.ValidationError, floor.create_order, order_type="Takeaway")
		r = self.sync(R("offA030"))
		self.assertEqual(r["review"], 1)
		real = r["synced"]
		floor.add_items(real, json.dumps([{"item_code": "DISH-FRIES", "qty": 2}]), op=R("offA030add"), kitchen_printed=1)
		floor.send_to_kitchen(real, printed=json.dumps({"DISH-FRIES": 2}), op=R("offA030send"), printed_at=str(now_datetime()))
		doc = frappe.get_doc("Resto Order", real)
		self.assertEqual([(d.item_code, d.qty, d.kitchen_status != "Not Sent") for d in doc.items], [("DISH-FRIES", 2, True)])
		# One started or added to from the form still needs a shift.
		doc.append("items", {"item_code": "DISH-FRIES", "qty": 1})
		self.assertRaises(frappe.ValidationError, doc.save)

	def test_an_order_the_server_was_slow_to_answer_is_made_once(self):
		# The device asked for it, gave up waiting, and went on with a temporary one of the same id.
		online = floor.create_order(order_type="Dine In", table=TABLE, guests=3, offline_id=R("offA020"))
		r = self.sync(R("offA020"), order_type="Dine In", table=TABLE, guests=3)
		self.assertEqual((r["synced"], r["review"]), (online, 0))
		doc = frappe.get_doc("Resto Order", online)
		self.assertEqual((doc.offline_no, doc.resto_offline_id, doc.resto_offline_conflict), ("T1-020", R("offA020"), 0))
		log = self.log(R("offA020"))
		self.assertEqual((log.status, log.resto_order), ("Synced", online))
		self.assertEqual(self.sync(R("offA020"), order_type="Dine In", table=TABLE)["synced"], online)
		# The first request reaching the server last finds the order made meanwhile.
		synced = self.sync(R("offA021"))["synced"]
		self.assertEqual(floor.create_order(order_type="Takeaway", offline_id=R("offA021")), synced)

	def test_an_empty_order_cancelled_meanwhile_is_made_again(self):
		online = floor.create_order(order_type="Takeaway", offline_id=R("offA022"))
		frappe.db.set_value("Resto Order", online, "status", "Cancelled")
		self.assertNotEqual(self.sync(R("offA022"))["synced"], online)

	def test_old_keys_go(self):
		floor.create_order(order_type="Takeaway", offline_id=R("offA023"))
		frappe.db.set_value(offline.KEY, R("offA023"), "creation", add_to_date(now_datetime(), days=-31), update_modified=False)
		offline.clear_old_keys()
		self.assertFalse(frappe.db.exists(offline.KEY, R("offA023")))

	def test_a_clock_in_the_future_is_not_trusted(self):
		r = self.sync(R("offA002"), made_at=str(add_to_date(now_datetime(), hours=3)))
		opened = get_datetime(frappe.db.get_value("Resto Order", r["synced"], "opened_at"))
		self.assertLessEqual(opened, now_datetime())

	def test_turned_off_it_is_refused(self):
		frappe.db.set_single_value("Resto Settings", "full_offline", 0)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")
		with self.assertRaises(frappe.ValidationError):
			self.sync(R("offA003"))
		self.assertFalse(frappe.db.exists("Resto Offline Log", R("offA003")))

	def test_its_dishes_and_kitchen_paper_follow_once(self):
		real = self.sync(R("offA004"))["synced"]
		floor.add_items(real, json.dumps([{"item_code": "DISH-FRIES", "qty": 2}]), op=R("offA004add"), kitchen_printed=1)
		floor.add_items(real, json.dumps([{"item_code": "DISH-FRIES", "qty": 2}]), op=R("offA004add"), kitchen_printed=1)
		floor.send_to_kitchen(real, printed=json.dumps({"DISH-FRIES": 2}), op=R("offA004send"), printed_at=str(now_datetime()))
		lines = frappe.get_doc("Resto Order", real).items
		self.assertEqual([(d.qty, d.kitchen_status) for d in lines], [(2, "Sent")])
		self.assertEqual(frappe.db.get_value("Resto Kitchen Ticket", lines[0].ticket, "printed"), 1)

	def test_a_table_taken_meanwhile_is_saved_apart_and_listed(self):
		first = floor.create_order(order_type="Dine In", table=TABLE, guests=2)
		r = self.sync(R("offA005"), order_type="Dine In", table=TABLE, guests=3)
		doc = frappe.get_doc("Resto Order", r["synced"])
		self.assertEqual((doc.resto_table, doc.resto_offline_conflict), (TABLE, 1))
		self.assertEqual(r["review"], 1)
		log = self.log(R("offA005"))
		self.assertEqual(log.status, "Needs Review")
		self.assertIn(first, log.message)
		f = floor.get_floor()
		table = next(t for h in f["halls"] for t in h["tables"] if t.name == TABLE)
		self.assertEqual(table.order.name, first)
		self.assertIn(doc.name, [o.name for o in f["orders"]])
		# A dish added to it later is not refused for the table.
		floor.add_items(doc.name, json.dumps([{"item_code": "DISH-FRIES", "qty": 1}]))
		self.assertIn("offline", [row["kind"] for row in today.offline_rows()])
		# Moved to a free table: on it like any order.
		for name in frappe.get_all("Resto Order", filters={"resto_table": MOVE_TO, "status": ("in", ("Open", "Bill Requested"))}, pluck="name"):
			frappe.db.set_value("Resto Order", name, "status", "Cancelled")
		floor.move_table(doc.name, MOVE_TO)
		self.assertEqual(frappe.db.get_value("Resto Order", doc.name, "resto_offline_conflict"), 0)
		table = next(t for h in floor.get_floor()["halls"] for t in h["tables"] if t.name == MOVE_TO)
		self.assertEqual(table.order.name, doc.name)

	def test_a_refused_change_is_listed_once_and_sent_again(self):
		real = self.sync(R("offA006"))["synced"]
		args = {"order": real, "items": [{"item_code": "DISH-FRIES", "qty": 1}]}
		for _ in range(2):
			offline.log_refused(R("offA006chg"), order=real, method="add_items", label="1 × Fries", message="Item disabled", details=json.dumps(args))
		self.assertEqual(frappe.db.count("Resto Offline Log", {"offline_ref": R("offA006chg")}), 1)
		row = next(r for r in offline.review()["open"] if r.name == R("offA006chg"))
		self.assertEqual((row.status, row.retry), ("Failed", 1))
		offline.retry(R("offA006chg"))
		self.assertEqual(self.log(R("offA006chg")).status, "Fixed")
		self.assertEqual(sum(d.qty for d in frappe.get_doc("Resto Order", real).items), 1)

	def test_a_row_is_marked_fixed(self):
		offline.log_refused(R("offA007chg"), order="OFF-T1-007", method="update_line", message="Order closed")
		self.assertEqual(self.log(R("offA007chg")).temp_no, "T1-007")
		offline.mark_fixed(R("offA007chg"), note="checked")
		log = self.log(R("offA007chg"))
		self.assertEqual((log.status, log.fixed_by, log.fix_note), ("Fixed", "Administrator", "checked"))
		self.assertNotIn(R("offA007chg"), [r.name for r in offline.review()["open"]])

	def test_the_service_worker_may_cover_the_desk(self):
		res = offline.service_worker()
		self.assertEqual(res.headers.get("Service-Worker-Allowed"), "/")
		self.assertIn("javascript", res.headers.get("Content-Type"))
		self.assertIn(b"resto-offline-", res.get_data())
