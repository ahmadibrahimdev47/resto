"""Where each user lands after signing in (D-304) and «لوحة اليوم» (D-305).

bench --site test.resto run-tests --module resto.tests.test_today
"""

import json

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt, getdate, nowdate

from resto.resto import floor, landing, today
from resto.tests import fixtures as fx
from resto.tests.test_role_links import user_with, user_with_email


def _total(data):
	return next(d for d in data if d.get("is_total"))


class TestLanding(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		fx.ensure_setup()

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_each_restaurant_role_lands_on_its_screen(self):
		expected = {
			"Resto Manager": "desk/resto-today",
			"Resto Cashier": "desk/resto-floor",
			"Resto Waiter": "desk/resto-floor",
			"Resto Host": "desk/resto-floor",
			"Resto Kitchen": "desk/resto-kitchen",
		}
		for role, page in expected.items():
			with self.subTest(role=role):
				user = user_with(role)
				frappe.set_user(user)
				self.assertEqual(landing.home_page(user), page)
				self.assertTrue(frappe.get_doc("Page", page.split("/")[1]).is_permitted())
				frappe.set_user("Administrator")

	def test_full_erpnext_users_keep_the_desk(self):
		accountant = user_with_email("cashier-accountant@resto.test", "Resto Cashier")
		frappe.get_doc("User", accountant).add_roles("Accounts Manager")
		admin = user_with_email("manager-admin@resto.test", "Resto Manager")
		frappe.get_doc("User", admin).add_roles("System Manager")
		for user in ("Administrator", accountant, admin, user_with("Accounts User"), "Guest"):
			with self.subTest(user=user):
				self.assertIsNone(landing.home_page(user))

	def test_a_manager_with_accounting_roles_lands_on_the_board(self):
		"""The restaurant manager needs Accounts User for the reports; it does not decide (D-315)."""
		manager = user_with_email("manager-accounts@resto.test", "Resto Manager")
		frappe.get_doc("User", manager).add_roles("Accounts User", "Purchase User", "Stock User", "Resto Cashier")
		frappe.set_user(manager)
		self.assertEqual(landing.home_page(manager), "desk/resto-today")

	def test_restaurant_staff_open_the_restaurant_app_after_signing_in(self):
		"""Frappe sends a signed-in desk user to their default app's route (D-315)."""
		from frappe.apps import get_default_path

		cashier = user_with_email(f"default-app-{frappe.generate_hash(length=6)}@resto.test", "Resto Cashier")
		self.assertEqual(frappe.db.get_value("User", cashier, "default_app"), "resto")
		frappe.set_user(cashier)
		self.assertEqual(get_default_path(), "/restaurant")
		frappe.set_user("Administrator")

		# Made an administrator: the default this set is cleared.
		frappe.get_doc("User", cashier).add_roles("System Manager")
		self.assertFalse(frappe.db.get_value("User", cashier, "default_app"))

		# One a user chose is never touched.
		other = user_with_email(f"default-own-{frappe.generate_hash(length=6)}@resto.test", "Resto Waiter")
		frappe.db.set_value("User", other, "default_app", "erpnext")
		landing.sync_default_app(other)
		self.assertEqual(frappe.db.get_value("User", other, "default_app"), "erpnext")
		frappe.get_doc("User", other).add_roles("System Manager")
		self.assertEqual(frappe.db.get_value("User", other, "default_app"), "erpnext")

	def test_the_hook_is_what_frappe_asks(self):
		from resto import hooks

		self.assertEqual(hooks.get_website_user_home_page, "resto.resto.landing.home_page")
		self.assertEqual(frappe.get_hooks("get_website_user_home_page")[-1], "resto.resto.landing.home_page")


class TestTodayBoard(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		fx.ensure_setup()

	def setUp(self):
		frappe.set_user("Administrator")
		self._shift = frappe.db.get_single_value("Resto Settings", "require_pos_shift")
		frappe.db.set_single_value("Resto Settings", "require_pos_shift", 0)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Resto Settings", "require_pos_shift", self._shift)
		frappe.clear_document_cache("Resto Settings", "Resto Settings")

	def board(self, period="today"):
		return today.get_overview(period, fx.COMPANY)

	def sell(self):
		order = floor.create_order(order_type="Takeaway", customer_name="Today Board")
		floor.add_items(order, json.dumps([{"item_code": "DISH-FRIES", "qty": 2}]))
		bill = floor.get_bill(order)
		paid = [{"mode_of_payment": "Cash", "amount": bill["payable"]}]
		return frappe.get_doc("Sales Invoice", floor.settle(order, json.dumps(paid))["sales_invoice"])

	def test_only_managers_open_the_board(self):
		for role in ("Resto Cashier", "Resto Waiter", "Resto Host", "Resto Kitchen"):
			with self.subTest(role=role):
				frappe.set_user(user_with(role))
				self.assertRaises(frappe.PermissionError, today.get_overview, "today", fx.COMPANY)
				self.assertFalse(frappe.get_doc("Page", "resto-today").is_permitted())
		frappe.set_user(user_with("Resto Manager"))
		self.assertTrue(frappe.get_doc("Page", "resto-today").is_permitted())
		self.assertEqual(today.get_overview("today", fx.COMPANY)["company"], fx.COMPANY)

	def test_the_periods_end_today(self):
		day = getdate("2026-12-09")  # a Wednesday
		self.assertEqual(today.period_dates("today", day), (day, day))
		self.assertEqual(today.period_dates("yesterday", day), (getdate("2026-12-08"),) * 2)
		self.assertEqual(today.period_dates("month", day), (getdate("2026-12-01"), day))
		start, end = today.period_dates("week", day)
		self.assertEqual(end, day)
		self.assertLessEqual((day - start).days, 6)

	def test_a_sale_moves_the_board(self):
		before = self.board()
		si = self.sell()
		after = self.board()
		self.assertAlmostEqual(after["net_sales"]["value"] - before["net_sales"]["value"], flt(si.base_net_total), 2)
		self.assertEqual(after["bills"]["value"] - before["bills"]["value"], 1)
		self.assertEqual(after["orders"]["value"] - before["orders"]["value"], 1)
		cash = lambda b: next((p["value"] for p in b["payments"] if p["mode"] == frappe._("Cash")), 0)  # noqa: E731
		self.assertAlmostEqual(cash(after) - cash(before), flt(si.rounded_total or si.grand_total), 2)

	def test_every_figure_equals_the_report_its_link_opens(self):
		from frappe.desk.query_report import run

		self.sell()
		for period in ("today", "month"):
			board = self.board(period)
			ran = {}

			def report(link):
				key = (link["report"], json.dumps(link["filters"], sort_keys=True))
				if key not in ran:
					ran[key] = run(link["report"], filters=link["filters"], ignore_prepared_report=True)
				return ran[key]

			with self.subTest(period=period):
				sales = _total(report(board["net_sales"]["link"])["result"])
				for key, field in (("net_sales", "net_sales"), ("orders", "orders"), ("bills", "bills"), ("discount", "discount")):
					self.assertAlmostEqual(board[key]["value"], flt(sales[field]), 2, key)
				for p in board["payments"]:
					columns = report(p["link"])["columns"]
					field = next(c["fieldname"] for c in columns if c.get("label") == p["mode"])
					self.assertAlmostEqual(p["value"], flt(_total(report(p["link"])["result"])[field]), 2)
				register = _total(report(board["collected"]["link"])["result"])
				self.assertAlmostEqual(board["collected"]["value"], flt(register["grand_total"]), 2)
				self.assertAlmostEqual(board["collected"]["value"], flt(sales["collected"]), 2)
				bought = _total(report(board["purchases"]["link"])["result"])
				self.assertAlmostEqual(board["purchases"]["value"], flt(bought["amount"]), 2)
				self.assertAlmostEqual(board["drawer_purchases"]["value"], flt(bought["drawer_amount"]), 2)
				shorts = lambda link: sum(1 for r in report(link)["result"] if isinstance(r, dict) and r.get("short"))  # noqa: E731
				if board["short_items"] is None:
					# Listed in «محتاج انتباهك» instead of a card (D-326): as many as the report its link opens.
					reorder = today.get_attention(fx.COMPANY)["reorder"]
					self.assertEqual(len(reorder["rows"]), shorts(reorder["link"]))
				else:
					self.assertEqual(board["short_items"]["value"], shorts(board["short_items"]["link"]))
				food = report(board["food_cost"]["link"])["report_summary"]
				self.assertAlmostEqual(board["food_cost"]["value"], flt(next(s["value"] for s in food if s["label"] == frappe._("Total Food Cost %"))), 2)

	def test_the_now_figures_count_what_their_lists_show(self):
		board = self.board()
		for key in ("open_orders", "bill_requested"):
			with self.subTest(figure=key):
				link = board[key]["link"]
				self.assertEqual(board[key]["value"], frappe.db.count(link["list"], link["filters"]))
		expenses = board["expenses"]
		names = expenses["link"]["filters"]["name"][1]
		total = sum(
			flt(e.amount)
			for e in frappe.get_all("Resto Shift Expense", filters={"journal_entry": ("in", names)}, fields=["amount"])
		) if names != [""] else 0
		self.assertAlmostEqual(expenses["value"], total, 2)
		self.assertEqual(expenses["count"], len([n for n in names if n]))
		self.assertEqual(board["drawer"]["count"], frappe.db.count("Resto Shift", {"status": "Open", "company": fx.COMPANY}))
		self.assertEqual(board["from_date"], nowdate())


class TestReportsHub(IntegrationTestCase):
	"""«التقارير» (D-306): every restaurant report, once, with its question; only what the user may open."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		fx.ensure_setup()

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_every_restaurant_report_is_on_the_hub_once(self):
		from resto.resto import reports_hub

		listed = [name for _group, reports in reports_hub.GROUPS for name, _q in reports]
		self.assertEqual(len(listed), len(set(listed)))
		ours = set(frappe.get_all("Report", filters={"module": "Resto", "disabled": 0}, pluck="name"))
		self.assertEqual(ours - set(listed), set(), "a restaurant report missing from the hub")
		for name in listed:
			self.assertTrue(frappe.db.exists("Report", name), name)

	def test_each_user_sees_only_the_reports_they_may_open(self):
		from resto.resto import reports_hub

		frappe.set_user(user_with("Resto Manager"))
		shown = {r["report"] for g in reports_hub.get_reports() for r in g["reports"]}
		self.assertIn("Resto Daily Sales", shown)
		for name in shown:
			self.assertTrue(frappe.get_doc("Report", name).is_permitted(), name)
		for role in ("Resto Cashier", "Resto Waiter", "Resto Kitchen"):
			with self.subTest(role=role):
				frappe.set_user(user_with(role))
				self.assertFalse(frappe.get_doc("Page", "resto-reports").is_permitted())
				self.assertEqual(reports_hub.get_reports(), [])
		frappe.set_user("Administrator")
		rows = {r["report"]: r for g in reports_hub.get_reports() for r in g["reports"]}
		# ERPNext's reorder level opens with a period (D-346); the cashier's words find the drawer.
		if "Itemwise Recommended Reorder Level" in rows:
			self.assertEqual(set(rows["Itemwise Recommended Reorder Level"]["filters"]), {"item_group", "from_date", "to_date"})
			self.assertTrue(rows["Itemwise Recommended Reorder Level"]["filters"]["item_group"])
		self.assertTrue(rows["Resto Daily Sales"]["keywords"])
		self.assertNotIn("filters", rows["Resto Daily Sales"])
		frappe.set_user(user_with("Accounts User"))
		shown = {r["report"] for g in reports_hub.get_reports() for r in g["reports"]}
		self.assertIn("Resto Daily Profit and Loss", shown)
		self.assertNotIn("Resto Daily Sales", shown)

	def test_the_sidebar_opens_the_hub_and_the_day_board(self):
		from resto.tests.test_role_links import links

		pages = {i["link_to"] for i in links() if i.get("link_type") == "Page"}
		self.assertTrue({"resto-today", "resto-reports"} <= pages)
