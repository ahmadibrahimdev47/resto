"""Where each user lands after signing in (D-304).

Restaurant staff go straight to their own screen: the manager to «لوحة اليوم», cashiers, waiters and
hosts to the floor, the kitchen to its screen (the same choice as the app icon's /restaurant, D-240).
Anyone who also holds a full ERPNext role (an accountant, an administrator) keeps the standard desk.

Frappe asks the `get_website_user_home_page` hook for the home page of any signed-in user who has no
home page set on a role, no portal default and no default app (frappe.website.utils.get_home_page);
it is cached per user under "home_page".
"""

import frappe

from resto.resto.utils import ALL_ROLES

# These users keep ERPNext's own desk, whatever restaurant role they also hold.
FULL_ERP_ROLES = ("System Manager", "Accounts Manager", "Accounts User")


def keeps_full_desk(roles=None):
	roles = set(roles if roles is not None else frappe.get_roles())
	return bool(roles & set(FULL_ERP_ROLES)) or not (roles & set(ALL_ROLES))


def home_page(user=None):
	user = user or frappe.session.user
	if user == "Guest" or keeps_full_desk(frappe.get_roles(user)):
		return None
	from resto.www.restaurant import landing_route

	return landing_route().lstrip("/")


def clear_home_pages():
	"""Frappe keeps each user's home page; after a change to where users land, it is worked out anew."""
	frappe.cache.delete_key("home_page")
