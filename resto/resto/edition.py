"""The operation edition (D-314): «كاملة» or «مبسطة», a setting in Resto Settings.

In «مبسطة» a restaurant user (landing.keeps_full_desk: a restaurant role, not System Manager, and
either the restaurant's manager or no accounting role) is shown one app, «المطعم»: the other apps leave
the apps screen and the rail, every other sidebar is left out, and the restaurant sidebar is regrouped
into a short list by task. Administrators and accountants keep the whole system, and «كاملة» shows
everything as before.

It changes only what the desk is sent at sign-in (the boot), after Frappe has built it for the user:
nothing is disabled, every permission stays as it is, and the rows kept are the restaurant sidebar's
own, so a user sees only what Frappe already lets them open.
"""

import frappe
from frappe import _

from resto.resto.landing import keeps_full_desk

APP = "resto"
SHELL = "Resto"  # the restaurant sidebar's name in the boot (module_sidebars)
FULL, SIMPLIFIED = "Full Edition", "Simplified Edition"

# The simplified sidebar: (section, icon, rows); None heads the sidebar. Each row is a
# (link_type, link_to) of the restaurant sidebar, which a test holds it to.
LAYOUT = (
	(None, None, (("Page", "resto-today"), ("Page", "resto-floor"), ("Page", "resto-kitchen"))),
	(
		"Sales",
		"receipt-text",
		(("DocType", "Resto Order"), ("DocType", "Resto Shift"), ("Page", "resto-customers"), ("Page", "resto-prices")),
	),
	(
		"Purchases",
		"shopping-cart",
		(
			("DocType", "Purchase Invoice"),
			("Page", "resto-suppliers"),
			("Report", "Resto Daily Purchases"),
			("Report", "Accounts Payable Summary"),
		),
	),
	(
		"Store",
		"package",
		(
			("Page", "resto-items"),
			("DocType", "Resto Recipe"),
			("DocType", "Resto Prep"),
			("DocType", "Resto Waste"),
			("Report", "Resto Current Stock"),
		),
	),
	(
		"Cash and Expenses",
		"landmark",
		(
			("Report", "Resto Main Accounts"),
			("Report", "Resto Shifts Register"),
			("Report", "Resto Open Staff Advances"),
			("DocType", "Resto Salary Entry"),
		),
	),
	(
		"Reports",
		"file-chart-column",
		(
			("Page", "resto-reports"),
			("Report", "Resto Daily Sales"),
			("Report", "Resto Daily Profit and Loss"),
		),
	),
	(
		"Settings",
		"settings",
		(("DocType", "Resto Settings"), ("DocType", "Resto Hall"), ("DocType", "Resto Table")),
	),
)


def edition():
	return frappe.db.get_single_value("Resto Settings", "operation_edition") or FULL


def applies(roles=None):
	"""Whether this user is shown the simplified desk."""
	return edition() == SIMPLIFIED and not keeps_full_desk(roles)


def apply(bootinfo, roles=None):
	"""Narrow the boot Frappe built for this user to the restaurant app (boot_session hook)."""
	if not applies(roles):
		return
	sidebars = bootinfo.get("module_sidebars") or {}
	own = sidebars.get(SHELL)
	if not own:
		return  # no restaurant sidebar for this user: leave the desk as Frappe built it

	bootinfo.module_sidebars = {SHELL: dict(own, items=simple_items(own.get("items") or []))}
	bootinfo.home_shell = SHELL
	# Where an entity opens: one of the shells left out falls back to the sidebar on screen.
	if isinstance(bootinfo.get("canonical_shell"), dict):
		bootinfo.canonical_shell = {
			kind: {name: shell for name, shell in (names or {}).items() if shell == SHELL}
			for kind, names in bootinfo.canonical_shell.items()
		}
	if isinstance(bootinfo.get("entity_module"), dict):
		bootinfo.entity_module = _only_shell(bootinfo.entity_module)
	if isinstance(bootinfo.get("dock"), dict):
		bootinfo.dock = {app: rows for app, rows in bootinfo.dock.items() if app == APP}
	# The other apps stay named (the desk labels things with them) but leave the apps screen and
	# the rail, as Frappe does for an app the user may not open.
	for app in bootinfo.get("app_data") or []:
		if app.get("app_name") != APP:
			app["on_apps_screen"] = False
			app["dock"] = []
	apps_data = bootinfo.get("apps_data")
	if isinstance(apps_data, dict) and isinstance(apps_data.get("apps"), list):
		apps_data["apps"] = [a for a in apps_data["apps"] if a.get("name") == APP]


def simple_items(items):
	"""The restaurant sidebar's rows, regrouped by task. Its rows come already narrowed to what the
	user may open; a row it lacks is skipped, and a section left empty is not shown."""
	have = {(i.get("link_type"), i.get("link_to")): i for i in items if i.get("type") == "Link"}
	out = []
	for label, icon, links in LAYOUT:
		rows = [dict(have[link], child=1 if label else 0, indent=0) for link in links if link in have]
		if not rows:
			continue
		if label:
			out.append(_section(label, icon))
		out.extend(rows)
	return out


def _section(label, icon):
	return {
		"key": "resto-simple-" + frappe.scrub(label),
		"label": _(label, context="Resto Simplified Sidebar"),
		"link_to": None,
		"link_type": "DocType",
		"type": "Section Break",
		"icon": icon,
		"child": 0,
		"collapsible": 1,
		"indent": 1,
		"keep_closed": 0,
		"url": None,
		"show_arrow": 0,
		"filters": None,
		"route": None,
		"route_options": None,
		"tab": None,
		"open_in_new_tab": 0,
		"is_default_module": 0,
	}


def _only_shell(mapping):
	out = {}
	for key, value in mapping.items():
		if isinstance(value, dict):
			out[key] = _only_shell(value)
		elif value == SHELL:
			out[key] = value
	return out


def clear_boot():
	"""Each user's boot is cached; after the edition changes it is built anew at the next load."""
	frappe.cache.delete_key("bootinfo")
