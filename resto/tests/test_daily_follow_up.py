"""The daily follow-up (D-326): «محتاج انتباهك» and the waste card on «لوحة اليوم», «قبل إغلاق
الوردية», «نفد اليوم», and the change from the previous month in Sales Analysis.

bench --site test.resto run-tests --module resto.tests.test_daily_follow_up
"""

import json
from unittest.mock import patch

import frappe
from frappe import _
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_months, add_to_date, flt, get_first_day, get_last_day, getdate, now_datetime, nowdate

from resto.resto import floor, kitchen, shift, sold_out, today
from resto.tests import fixtures as fx

FRIES = "DISH-FRIES"
DEFAULTS = {
	"require_pos_shift": 0,
	"attention_box": 1,
	"long_table_minutes": 90,
	"kitchen_late_minutes": 20,
	"attention_reorder": 1,
	"waste_approval_card": 1,
	"sales_month_change": 1,
	"shift_checklist": 1,
	"block_close_with_open_orders": 0,
	"sold_out_enabled": 1,
	"sold_out_cashier": 1,
	"sold_out_kitchen": 1,
	"sold_out_waiter": 0,
	"sold_out_suggest": 1,
}


def setting(**values):
	for field, value in values.items():
		frappe.db.set_single_value("Resto Settings", field, value)
	frappe.clear_document_cache("Resto Settings", "Resto Settings")


def dish(code=FRIES, qty=1):
	return json.dumps([{"item_code": code, "qty": qty}])


class TestDailyFollowUp(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		fx.ensure_setup()

	def setUp(self):
		frappe.set_user("Administrator")
		setting(**DEFAULTS)
		frappe.db.delete("Resto Sold Out")
		# Free all tables between tests.
		for name in frappe.get_all("Resto Order", filters={"status": ("in", ("Open", "Bill Requested"))}, pluck="name"):
			frappe.db.set_value("Resto Order", name, "status", "Cancelled")
		# Tickets earlier runs left open: «محتاج انتباهك» lists the 20 longest only.
		frappe.db.sql("update `tabResto Kitchen Ticket` set status = 'Served' where status in ('New', 'In Progress')")

	def tearDown(self):
		frappe.set_user("Administrator")
		setting(**DEFAULTS)

	def takeaway(self, qty=1):
		order = floor.create_order(order_type="Takeaway")
		floor.add_items(order, dish(qty=qty))
		return order

	def dine_in(self, table):
		order = floor.create_order(order_type="Dine In", table=table, guests=2)
		floor.add_items(order, dish())
		return order

	# ------------------------------------------------------------------ «نفد اليوم»

	def test_a_dish_sold_out_today_is_refused_until_it_is_put_back(self):
		state = sold_out.set_sold_out(FRIES, 1)
		self.assertEqual([i["item_code"] for i in state["items"]], [FRIES])
		self.assertEqual([i["item_code"] for i in floor.get_floor()["sold_out"]["items"]], [FRIES])
		order = floor.create_order(order_type="Takeaway")
		self.assertRaises(frappe.ValidationError, floor.add_items, order, dish())
		# The rest of the menu is still taken.
		floor.add_items(order, dish("DRK-COLA"))
		# Marked twice: one mark.
		sold_out.set_sold_out(FRIES, 1)
		self.assertEqual(frappe.db.count("Resto Sold Out", {"item_code": FRIES, "active": 1}), 1)
		# A dish on a kitchen paper printed without a connection was cooked: it is recorded (D-219).
		floor.add_items(order, dish(), kitchen_printed=1)

		state = sold_out.set_sold_out(FRIES, 0)
		self.assertFalse(state["items"])
		floor.add_items(order, dish())
		# Who marked it and who put it back, and when.
		row = frappe.get_all("Resto Sold Out", filters={"item_code": FRIES}, fields=["marked_by", "marked_at", "cleared_by", "cleared_at", "active"])[0]
		self.assertEqual((row.marked_by, row.cleared_by, row.active), ("Administrator", "Administrator", 0))
		self.assertTrue(row.marked_at and row.cleared_at)

	def test_no_more_of_a_sold_out_dish_on_a_line_not_sent(self):
		order = self.takeaway(qty=2)
		line = frappe.get_doc("Resto Order", order).items[0].name
		sold_out.set_sold_out(FRIES, 1)
		self.assertRaises(frappe.ValidationError, floor.update_line, order, line, step=1)
		self.assertRaises(frappe.ValidationError, floor.update_line, order, line, 3)
		# Fewer is fine.
		floor.update_line(order, line, step=-1)
		self.assertEqual(flt(frappe.get_doc("Resto Order", order).items[0].qty), 1)

	def test_a_mark_holds_for_its_business_day_only(self):
		sold_out.set_sold_out(FRIES, 1)
		name = frappe.get_all("Resto Sold Out", filters={"item_code": FRIES}, pluck="name")[0]
		frappe.db.set_value("Resto Sold Out", name, "business_date", add_days(sold_out.business_date(), -1))
		self.assertFalse(sold_out.out_codes())
		self.takeaway()

	def test_who_may_mark_follows_resto_settings(self):
		frappe.set_user("waiter@resto.test")
		self.assertFalse(sold_out.can_mark())
		self.assertRaises(frappe.PermissionError, sold_out.set_sold_out, FRIES, 1)
		self.assertFalse(floor.get_floor()["sold_out"]["can_mark"])

		frappe.set_user("kitchen@resto.test")
		self.assertTrue(sold_out.can_mark())
		state = sold_out.get_state()
		self.assertIn(FRIES, [i["item_code"] for i in state["menu"]])
		sold_out.set_sold_out(FRIES, 1)
		data = kitchen.kds_data()
		self.assertEqual([i["item_code"] for i in data["sold_out"]["items"]], [FRIES])

		frappe.set_user("Administrator")
		setting(sold_out_kitchen=0, sold_out_waiter=1)
		frappe.set_user("kitchen@resto.test")
		self.assertRaises(frappe.PermissionError, sold_out.set_sold_out, FRIES, 0)
		frappe.set_user("waiter@resto.test")
		sold_out.set_sold_out(FRIES, 0)
		self.assertFalse(sold_out.out_codes())

		# Turned off: nothing is sold out and nobody marks.
		frappe.set_user("Administrator")
		sold_out.set_sold_out(FRIES, 1)
		setting(sold_out_enabled=0)
		self.assertFalse(sold_out.out_codes())
		self.takeaway()
		self.assertRaises(frappe.ValidationError, sold_out.set_sold_out, FRIES, 1)

	def test_the_kitchen_picks_from_the_dishes_its_station_makes(self):
		frappe.set_user("kitchen@resto.test")
		grill = [i["item_code"] for i in sold_out.get_state("Grill")["menu"]]
		bar = [i["item_code"] for i in sold_out.get_state("Bar")["menu"]]
		self.assertIn(FRIES, grill)
		self.assertNotIn(FRIES, bar)
		self.assertIn("DRK-COLA", bar)
		self.assertNotIn("DRK-COLA", grill)
		everything = [i["item_code"] for i in sold_out.get_state()["menu"]]
		self.assertTrue({FRIES, "DRK-COLA"} <= set(everything))

	def test_a_prepared_ingredient_that_ran_out_suggests_its_dishes(self):
		prep, dish_code = "PREP-PATTY", "DISH-BURGER"
		fx.receive(fx.KITCHEN, [(prep, 1, 10)])
		key = f"resto_prep_out_dismissed:{prep}"
		frappe.defaults.clear_default(key)
		bin_name = frappe.db.get_value("Bin", {"item_code": prep, "warehouse": fx.KITCHEN})
		# Whatever other tests left it at (it may be below zero): set here, put back at the end.
		held = flt(frappe.db.get_value("Bin", bin_name, "actual_qty"))
		suggested = lambda station=None: [x for x in sold_out.prep_suggestions(station) if x["prep_item"] == prep]  # noqa: E731
		try:
			frappe.db.set_value("Bin", bin_name, "actual_qty", 5)
			self.assertFalse(suggested())  # in stock
			frappe.db.set_value("Bin", bin_name, "actual_qty", 0)
			s = suggested()[0]
			self.assertIn(dish_code, [d["item_code"] for d in s["dishes"]])
			self.assertTrue([x for x in kitchen.kds_data("Grill")["prep_out"] if x["prep_item"] == prep])
			self.assertFalse(suggested("Bar"))
			# The same question on the floor and in «محتاج انتباهك» (D-328).
			self.assertTrue([x for x in floor.get_floor()["prep_out"] if x["prep_item"] == prep])
			row = next(r for r in today.get_attention(fx.COMPANY)["rows"] if r["kind"] == "prep" and r["prep"]["prep_item"] == prep)
			self.assertIn(dish_code, [d["item_code"] for d in row["prep"]["dishes"]])
			# A suggestion only: nothing is marked by itself.
			self.assertNotIn(dish_code, sold_out.out_codes())

			frappe.set_user("kitchen@resto.test")
			others = [d["item_code"] for d in suggested("Grill")[0]["dishes"] if d["item_code"] != dish_code]
			# Only the dishes ticked (D-331): the others stay on the menu.
			sold_out.suggestion_mark(prep, "Grill", json.dumps([dish_code]))
			self.assertIn(dish_code, sold_out.out_codes())
			self.assertFalse(set(others) & sold_out.out_codes())
			self.assertEqual(frappe.db.get_value("Resto Sold Out", {"item_code": dish_code, "active": 1}, "marked_by"), "kitchen@resto.test")
			# Answered on one screen: gone from all of them, even with the dish put back.
			frappe.set_user("Administrator")
			sold_out.set_sold_out(dish_code, 0)
			self.assertFalse(suggested())
			self.assertFalse([x for x in floor.get_floor()["prep_out"] if x["prep_item"] == prep])
			self.assertFalse([r for r in today.get_attention(fx.COMPANY)["rows"] if r["kind"] == "prep" and r["prep"]["prep_item"] == prep])
			frappe.defaults.clear_default(key)
			self.assertTrue(suggested())

			# «ليس الآن»: hidden until it is stocked again and runs out again.
			sold_out.suggestion_dismiss(prep)
			self.assertFalse(suggested())
			frappe.db.set_default(key, "2000-01-01 00:00:00")  # stocked since
			self.assertTrue(suggested())

			# «ليس الآن» on the one line a screen shows: all it listed; one not out any more is passed.
			frappe.defaults.clear_default(key)
			sold_out.suggestion_dismiss_all(json.dumps([prep, "RAW-POTATO"]))
			self.assertFalse(suggested())
			# Today lists five dishes and how many more.
			five = today.dish_names([{"item_code": f"D{i}", "item_name": f"D{i}"} for i in range(8)])
			self.assertTrue(five.startswith("D0، D1، D2، D3، D4") and "D5" not in five and "3" in five)

			setting(sold_out_suggest=0)
			self.assertFalse(sold_out.prep_suggestions())
		finally:
			frappe.db.set_value("Bin", bin_name, "actual_qty", held)
			frappe.defaults.clear_default(key)

	def test_many_run_outs_do_not_slow_the_floor(self):
		row = frappe._dict(item_code="PREP-PATTY", item_name="Patty", actual_qty=0, stocked_at=now_datetime())
		database = frappe.db.__class__
		run = database.sql

		def queries(count):
			with (
				patch.object(sold_out, "_ran_out", return_value=[row] * count),
				patch.object(database, "sql", autospec=True, side_effect=run) as sql,
			):
				self.assertEqual(len(sold_out.prep_suggestions()), count)
				return sql.call_count

		queries(1)  # what is cached is cached
		# Every screen asks for this again and again: the recipes are read once, not per dish and ingredient.
		self.assertLessEqual(queries(6) - queries(1), 10)

	def test_the_menu_is_read_without_opening_each_dish(self):
		read = frappe.get_cached_value
		opened = []

		def cached(doctype, *args, **kw):
			opened.append(doctype)
			return read(doctype, *args, **kw)

		row = frappe._dict(item_code="PREP-PATTY", item_name="Patty", stock_uom="Nos", actual_qty=0, stocked_at=now_datetime())
		with patch.object(frappe, "get_cached_value", side_effect=cached), patch.object(sold_out, "_ran_out", return_value=[row]):
			self.assertTrue(floor.menu_data()["items"])
			self.assertEqual(len(sold_out.prep_suggestions("Grill")), 1)
		# The first reading after an update: a whole Item document for every dish took half a minute.
		self.assertNotIn("Item", opened)

	def test_marking_only_ticked_dishes_and_prepping_from_the_run_out(self):
		prep = "PREP-PATTY"
		key = f"resto_prep_out_dismissed:{prep}"
		fx.receive(fx.KITCHEN, [(prep, 1, 10), ("RAW-BEEF", 50, 300)])
		bin_name = frappe.db.get_value("Bin", {"item_code": prep, "warehouse": fx.KITCHEN})
		held = flt(frappe.db.get_value("Bin", bin_name, "actual_qty"))
		suggested = lambda: [x for x in sold_out.prep_suggestions() if x["prep_item"] == prep]  # noqa: E731
		frappe.defaults.clear_default(key)
		try:
			frappe.db.set_value("Bin", bin_name, "actual_qty", 0)
			s = suggested()[0]
			self.assertEqual((s["can_prep"], s["uom"]), (1, frappe.db.get_value("Item", prep, "stock_uom")))

			# Nothing listed ticked: nothing marked, and the run-out is answered all the same.
			sold_out.suggestion_mark(prep, None, json.dumps(["RAW-POTATO"]))
			self.assertFalse({d["item_code"] for d in s["dishes"]} & sold_out.out_codes())
			self.assertFalse(suggested())
			frappe.defaults.clear_default(key)

			# «تحضير» by a user who records the prep but does not submit it: a draft, the run-out stays.
			frappe.set_user("kitchen@resto.test")
			self.assertTrue(suggested()[0]["can_prep"])
			draft = sold_out.quick_prep(prep, 1)
			self.assertEqual((draft["submitted"], frappe.db.get_value("Resto Prep", draft["name"], "docstatus")), (0, 0))
			self.assertTrue(suggested())
			frappe.set_user("Administrator")
			frappe.delete_doc("Resto Prep", draft["name"], force=True)

			# By one who submits it: the Manufacture entry of the daily prep, in stock, the run-out gone.
			made = max(-held, 0) + 2  # above zero whatever the real stock was
			frappe.db.set_value("Bin", bin_name, "actual_qty", held)  # the real stock again
			frappe.local.message_log = []
			done = sold_out.quick_prep(prep, made)
			# Below zero before it: our short note, not the stock ledger's popup (D-332).
			warned = [m for m in frappe.local.message_log if (frappe.parse_json(m) if isinstance(m, str) else m).get("title") == _("Warning on Negative Stock")]
			self.assertEqual((bool(done["note"]), warned), (held < 0, []))
			doc = frappe.get_doc("Resto Prep", done["name"])
			self.assertEqual((done["submitted"], doc.docstatus, doc.warehouse, flt(doc.items[0].qty)), (1, 1, fx.KITCHEN, made))
			self.assertEqual(frappe.db.get_value("Stock Entry", doc.items[0].stock_entry, ["purpose", "docstatus"]), ("Manufacture", 1))
			self.assertGreater(fx.bin_qty(prep), 0)
			self.assertFalse(suggested())
			self.assertRaises(frappe.ValidationError, sold_out.quick_prep, prep, 0)
		finally:
			frappe.set_user("Administrator")
			frappe.defaults.clear_default(key)

	# ------------------------------------------------------------------ «محتاج انتباهك»

	def test_needs_your_attention_lists_what_waits(self):
		setting(long_table_minutes=30, kitchen_late_minutes=10)
		self.assertEqual(kitchen.kds_data()["late_minutes"], 10)
		now = now_datetime()
		long = self.dine_in("T1")
		floor.send_to_kitchen(long)
		frappe.db.set_value("Resto Order", long, "opened_at", add_to_date(now, minutes=-45))
		for ticket in frappe.get_all("Resto Kitchen Ticket", filters={"resto_order": long}, pluck="name"):
			frappe.db.set_value("Resto Kitchen Ticket", ticket, "sent_at", add_to_date(now, minutes=-15))
		asked = self.dine_in("T2")
		floor.send_to_kitchen(asked)  # a bill is asked for once the dishes went to the kitchen
		floor.request_bill(asked)
		frappe.db.set_value("Resto Order", asked, "bill_requested_at", add_to_date(now, minutes=-20))

		rows = today.get_attention(fx.COMPANY)["rows"]
		by_kind = {}
		for r in rows:
			by_kind.setdefault(r["kind"], []).append(r)
		table = next(r for r in by_kind["table"] if r["link"]["order"] == long)
		self.assertGreaterEqual(table["minutes"], 45)
		self.assertEqual(table["link"]["page"], "resto-floor")
		self.assertNotIn(asked, [r["link"].get("order") for r in by_kind["table"]])  # opened just now
		late = [r for r in by_kind["ticket"] if r["order"] == long]
		# One row for the order, whatever tickets other tests left open.
		self.assertEqual(len(late), 1)
		self.assertTrue(late[0]["minutes"] >= 15 and late[0]["link"]["page"] == "resto-kitchen")
		bill = next(r for r in by_kind["bill"] if r["link"]["order"] == asked)
		self.assertGreaterEqual(bill["minutes"], 20)

		# A ticket left open from an earlier business day is not late: it is counted in one row.
		for ticket in frappe.get_all("Resto Kitchen Ticket", filters={"resto_order": asked}, pluck="name"):
			frappe.db.set_value("Resto Kitchen Ticket", ticket, "sent_at", add_to_date(now, days=-3))
		tickets = [r for r in today.get_attention(fx.COMPANY)["rows"] if r["kind"] == "ticket"]
		self.assertNotIn(asked, [r["order"] for r in tickets])
		old = [r for r in tickets if not r["order"]]
		self.assertTrue(len(old) == 1 and old[0]["minutes"] is None and old[0]["link"]["page"] == "resto-kitchen")

		# A ticket under the threshold is not late.
		setting(kitchen_late_minutes=60)
		self.assertFalse([r for r in today.get_attention(fx.COMPANY)["rows"] if r["kind"] == "ticket" and r["order"] == long])

		# A table left open from an earlier business day: one row of how many, not days of minutes.
		frappe.db.set_value("Resto Order", long, "opened_at", add_to_date(now, days=-3))
		tables = [r for r in today.get_attention(fx.COMPANY)["rows"] if r["kind"] == "table"]
		self.assertNotIn(long, [r["link"].get("order") for r in tables])
		old = [r for r in tables if not r["link"].get("order")]
		self.assertTrue(len(old) == 1 and old[0]["minutes"] is None and old[0]["link"]["page"] == "resto-floor")

		setting(attention_box=0)
		self.assertIsNone(today.get_attention(fx.COMPANY))

	def test_items_to_reorder_and_their_purchase_invoice(self):
		item = fx.item("RESTO-REORDER-ATT", "Nos")
		item.set("reorder_levels", [])
		item.append("reorder_levels", {"warehouse": fx.KITCHEN, "warehouse_reorder_level": 4, "warehouse_reorder_qty": 10, "material_request_type": "Purchase"})
		item.save(ignore_permissions=True)
		held = fx.bin_qty(item.name)
		self.assertLess(held, 4)

		reorder = today.get_attention(fx.COMPANY)["reorder"]
		row = next(r for r in reorder["rows"] if r["item_code"] == item.name)
		self.assertEqual((flt(row["qty"]), flt(row["level"]), flt(row["to_order"]), row["warehouse"]), (held, 4, 10, fx.KITCHEN))
		self.assertEqual(reorder["link"]["filters"]["short_only"], 1)
		# Listed in the box: no card of its own; the card is back when the box does not list them.
		self.assertIsNone(today.get_overview("today", fx.COMPANY)["short_items"])
		setting(attention_reorder=0)
		self.assertIsNone(today.get_attention(fx.COMPANY)["reorder"])
		self.assertIsNotNone(today.get_overview("today", fx.COMPANY)["short_items"])
		setting(attention_reorder=1)

		pi = today.reorder_purchase(fx.COMPANY)
		self.assertEqual((pi["doctype"], pi["company"], pi["update_stock"], pi["docstatus"]), ("Purchase Invoice", fx.COMPANY, 1, 0))
		line = next(r for r in pi["items"] if r["item_code"] == item.name)
		self.assertEqual((flt(line["qty"]), line["warehouse"]), (10, fx.KITCHEN))
		self.assertFalse(frappe.db.exists("Purchase Invoice", {"name": pi.get("name") or ""}))

		# Priced at the last purchase rate when no buying price list gives one (D-330).
		if not flt(line["rate"]):
			frappe.db.set_value("Item", item.name, "last_purchase_rate", 7.5)
			line = next(r for r in today.reorder_purchase(fx.COMPANY)["items"] if r["item_code"] == item.name)
			self.assertEqual(flt(line["rate"]), 7.5)
		# The supplier only when every item has that same default supplier.
		defaults = {
			frappe.db.get_value("Item Default", {"parent": r["item_code"], "company": fx.COMPANY}, "default_supplier")
			for r in pi["items"]
		}
		self.assertEqual(pi.get("supplier") or None, next(iter(defaults)) if len(defaults) == 1 else None)

	def test_waste_awaiting_approval(self):
		before = today.waste_drafts(fx.COMPANY)
		waste = frappe.get_doc(
			{"doctype": "Resto Waste", "items": [{"item_code": "RAW-POTATO", "qty": 0.5, "reason": "Spoiled"}]}
		).insert(ignore_permissions=True)
		card = today.waste_drafts(fx.COMPANY)
		self.assertEqual(card["value"], before["value"] + 1)
		self.assertAlmostEqual(card["amount"], before["amount"] + flt(waste.total_amount), 2)
		self.assertEqual(card["link"], {"list": "Resto Waste", "filters": {"docstatus": 0, "company": fx.COMPANY}})
		self.assertEqual(today.get_overview("today", fx.COMPANY)["waste_drafts"]["value"], card["value"])
		setting(waste_approval_card=0)
		self.assertIsNone(today.get_overview("today", fx.COMPANY)["waste_drafts"])
		waste.delete()

	# ------------------------------------------------------------------ «قبل إغلاق الوردية»

	def test_before_closing_the_shift(self):
		# This user's shift left open by another test is closed out of the way.
		for name in frappe.get_all("Resto Shift", filters={"status": "Open", "user": "Administrator"}, pluck="name"):
			frappe.db.set_value("Resto Shift", name, "status", "Closed")
		shift.open_shift(json.dumps({"Cash": 0}))
		order = self.takeaway()
		floor.send_to_kitchen(order)

		lines = {line["key"]: line for line in shift.close_checklist()["lines"]}
		self.assertEqual(list(lines), ["orders", "tickets", "waste", "prep", "below_zero", "shifts"])
		self.assertFalse(lines["orders"]["ok"])
		self.assertEqual([i["order"] for i in lines["orders"]["items"]], [order])
		self.assertFalse(lines["tickets"]["ok"])
		self.assertEqual(lines["tickets"]["link"], {"page": "resto-kitchen"})

		data = shift.closing_data()
		self.assertEqual(data["checklist"]["lines"][0]["key"], "orders")
		amounts = lambda d: json.dumps({x["mode_of_payment"]: x["expected_amount"] for x in d["rows"]})  # noqa: E731
		# Resto Settings may keep the shift open while an order is.
		setting(block_close_with_open_orders=1)
		self.assertEqual(shift.closing_data()["block_open_orders"], 1)
		self.assertRaises(frappe.ValidationError, shift.close_shift, amounts(data))

		bill = floor.get_bill(order)
		floor.settle(order, json.dumps([{"mode_of_payment": "Cash", "amount": bill["payable"]}]), None, bill["payable"])
		lines = {line["key"]: line for line in shift.close_checklist()["lines"]}
		self.assertTrue(lines["orders"]["ok"])
		self.assertIsNone(lines["orders"]["link"])

		setting(shift_checklist=0)
		self.assertIsNone(shift.close_checklist())
		data = shift.closing_data()
		self.assertIsNone(data["checklist"])
		shift.close_shift(amounts(data))

	# ------------------------------------------------------------------ Sales Analysis

	def test_sales_analysis_sets_each_month_against_the_one_before(self):
		from resto.resto.report.resto_sales_analysis import resto_sales_analysis as report

		order = self.takeaway()
		bill = floor.get_bill(order)
		floor.settle(order, json.dumps([{"mode_of_payment": "Cash", "amount": bill["payable"]}]))
		first = get_first_day(nowdate())
		filters = {"company": fx.COMPANY, "from_date": add_months(first, -1), "to_date": nowdate(), "group_by": "Month"}
		columns, data = report.execute(dict(filters))[:2]
		self.assertIn("change", [c["fieldname"] for c in columns])
		row = next(r for r in data if r["group"] == str(first)[:7])
		# This month so far against the same days of the month before, not all of it.
		end = getdate(nowdate())
		prev_end = get_last_day(add_months(first, -1)) if end == get_last_day(first) else min(add_months(end, -1), get_last_day(add_months(first, -1)))
		before = flt(
			frappe.db.sql(
				"""select sum(base_net_total) from `tabSales Invoice`
				where docstatus = 1 and company = %s and posting_date between %s and %s""",
				(fx.COMPANY, add_months(first, -1), prev_end),
			)[0][0]
		)
		if before:
			self.assertAlmostEqual(flt(row["change"]), (flt(row["net_sales"]) - before) / before * 100, 2)
		else:
			self.assertIsNone(row["change"])

		setting(sales_month_change=0)
		columns = report.execute(dict(filters))[0]
		self.assertNotIn("change", [c["fieldname"] for c in columns])
		# Other groupings never have it.
		setting(sales_month_change=1)
		columns = report.execute({**filters, "group_by": "Day"})[0]
		self.assertNotIn("change", [c["fieldname"] for c in columns])
