"""The operation edition (D-314): «مبسطة» shows restaurant staff the restaurant app alone.

bench --site test.resto run-tests --module resto.tests.test_edition
"""

import frappe
from frappe.tests import IntegrationTestCase

from resto.resto import edition
from resto.tests import fixtures as fx

CASHIER = "cashier@resto.test"


def link(link_type, link_to, label=None):
	return {"type": "Link", "link_type": link_type, "link_to": link_to, "label": label or link_to, "child": 1, "indent": 0}


def fake_boot():
	"""The keys of Frappe's boot the edition reads, in the shape v16 sends them."""
	return frappe._dict(
		module_sidebars={
			"Resto": {
				"name": "Resto",
				"app": "resto",
				"items": [
					link("Page", "resto-floor"),
					{"type": "Section Break", "label": "Operations", "link_type": "DocType"},
					link("DocType", "Resto Order"),
					link("DocType", "Journal Entry"),
					link("Report", "Resto Daily Sales"),
				],
			},
			"Build": {"name": "Build", "app": "frappe", "items": [link("DocType", "DocType")]},
			"Accounts": {"name": "Accounts", "app": "erpnext", "items": [link("DocType", "Sales Invoice")]},
		},
		canonical_shell={"DocType": {"Resto Order": "Resto", "Sales Invoice": "Accounts", "DocType": "Build"}},
		entity_module={"Employee": "HR Setup", "Resto Order": "Resto"},
		home_shell="Accounts",
		dock={"erpnext": [{"link_type": "Sidebar", "link_to": "Accounts"}], "resto": []},
		app_data=[
			{"app_name": "frappe", "on_apps_screen": False, "dock": [{"link_to": "Build"}]},
			{"app_name": "erpnext", "on_apps_screen": True, "dock": [{"link_to": "Accounts"}]},
			{"app_name": "resto", "on_apps_screen": True, "dock": []},
		],
		apps_data={"apps": [{"name": "erpnext"}, {"name": "hrms"}, {"name": "resto"}], "is_desk_apps": False},
	)


class TestEdition(IntegrationTestCase):
	def setUp(self):
		self.before = frappe.db.get_single_value("Resto Settings", "operation_edition")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Resto Settings", "operation_edition", self.before or edition.FULL)

	def set_edition(self, value):
		frappe.db.set_single_value("Resto Settings", "operation_edition", value)

	def test_full_edition_leaves_the_boot(self):
		self.set_edition(edition.FULL)
		boot = fake_boot()
		edition.apply(boot, roles=["Resto Cashier"])
		self.assertEqual(boot, fake_boot())

	def test_simplified_narrows_restaurant_staff(self):
		self.set_edition(edition.SIMPLIFIED)
		boot = fake_boot()
		edition.apply(boot, roles=["Resto Cashier", "Employee", "Desk User"])

		self.assertEqual(list(boot.module_sidebars), ["Resto"])
		self.assertEqual(boot.home_shell, "Resto")
		self.assertEqual(boot.canonical_shell, {"DocType": {"Resto Order": "Resto"}})
		self.assertEqual(boot.entity_module, {"Resto Order": "Resto"})
		self.assertEqual(list(boot.dock), ["resto"])
		self.assertEqual([a["name"] for a in boot.apps_data["apps"]], ["resto"])
		on_screen = [a["app_name"] for a in boot.app_data if a["on_apps_screen"]]
		self.assertEqual(on_screen, ["resto"])
		self.assertFalse(any(a["dock"] for a in boot.app_data if a["app_name"] != "resto"))

		# The restaurant rows the user has, regrouped; the journal entry page is not one of them.
		items = boot.module_sidebars["Resto"]["items"]
		links = [(i["link_type"], i["link_to"]) for i in items if i["type"] == "Link"]
		self.assertEqual(links, [("Page", "resto-floor"), ("DocType", "Resto Order"), ("Report", "Resto Daily Sales")])
		sections = [i["key"] for i in items if i["type"] == "Section Break"]
		self.assertEqual(sections, ["resto-simple-sales", "resto-simple-reports"])
		self.assertEqual(items[0]["child"], 0)
		self.assertEqual(items[2]["child"], 1)

	def test_full_roles_keep_everything(self):
		self.set_edition(edition.SIMPLIFIED)
		for roles in (["Resto Cashier", "Accounts User"], ["Resto Manager", "System Manager"], ["Stock User"]):
			boot = fake_boot()
			edition.apply(boot, roles=roles)
			self.assertEqual(boot, fake_boot(), roles)

	def test_layout_rows_are_restaurant_sidebar_rows(self):
		"""Every row of the short list is a row of the restaurant sidebar, so a renamed row fails here."""
		sidebar = frappe.get_doc("Sidebar", edition.SHELL)
		have = {(i.link_type, i.link_to) for i in sidebar.items if i.type == "Link"}
		for _section, _icon, rows in edition.LAYOUT:
			for row in rows:
				self.assertIn(row, have)
		count = sum(len(rows) for _s, _i, rows in edition.LAYOUT)
		self.assertLessEqual(count, 25)

	def test_real_boot_for_a_cashier(self):
		fx.make_users()
		self.set_edition(edition.SIMPLIFIED)
		from frappe.boot import get_bootinfo

		frappe.set_user(CASHIER)
		frappe.local.session.data = frappe.session.get("data") or frappe._dict()
		boot = get_bootinfo()
		frappe.set_user("Administrator")

		self.assertEqual(list(boot.module_sidebars), ["Resto"])
		layout = {row for _s, _i, rows in edition.LAYOUT for row in rows}
		for item in boot.module_sidebars["Resto"]["items"]:
			if item["type"] == "Link":
				self.assertIn((item["link_type"], item["link_to"]), layout)
		self.assertEqual([a["app_name"] for a in boot.app_data if a.get("on_apps_screen")], ["resto"])

	def test_changing_the_edition_clears_cached_boots(self):
		frappe.cache.hset("bootinfo", CASHIER, {"stale": 1})
		settings = frappe.get_single("Resto Settings")
		settings.operation_edition = (
			edition.SIMPLIFIED if settings.operation_edition != edition.SIMPLIFIED else edition.FULL
		)
		settings.flags.ignore_mandatory = True
		settings.save(ignore_permissions=True)
		self.assertFalse(frappe.cache.hget("bootinfo", CASHIER))
