"""/restaurant: where the app icon of the apps screen lands (D-240).

Each user goes to the first restaurant page they may open: «لوحة اليوم» for managers (D-304), the
floor for waiters, cashiers and hosts, the kitchen screen for the kitchen, otherwise the recipes or
the desk. A fixed route sent the kitchen to the floor, which it is not allowed to open. The same
route is where restaurant staff land after signing in (resto.resto.landing).
"""

from urllib.parse import quote

import frappe

no_cache = 1

# In order: the first one the user may open.
PAGES = ("resto-today", "resto-floor", "resto-kitchen", "resto-analytics")


def landing_route():
	for page in PAGES:
		if frappe.db.exists("Page", page) and frappe.get_doc("Page", page).is_permitted():
			return f"/desk/{page}"
	if frappe.has_permission("Resto Recipe", "read"):
		return "/desk/resto-recipe"
	return "/desk"


def get_context(context):
	if frappe.session.user == "Guest":
		location = "/login?redirect-to=" + quote("/restaurant")
	else:
		location = landing_route()
	frappe.local.flags.redirect_location = location
	# 302, not the default 301: a browser keeps a 301, and the next user of a shared screen
	# would land where the last one did.
	raise frappe.Redirect(302)
