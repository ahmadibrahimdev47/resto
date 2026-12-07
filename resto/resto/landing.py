"""Where each user lands after signing in (D-304).

Restaurant staff go straight to their own screen: the manager to «لوحة اليوم», cashiers, waiters and
hosts to the floor, the kitchen to its screen (the same choice as the app icon's /restaurant, D-240).
An administrator keeps the standard desk, and so does an accountant who is not the restaurant's manager:
a restaurant manager needs Accounts User for the reports, so that role does not decide (D-315).

Frappe sends a desk user who signs in to their default app's route (frappe.www.login and
frappe.apps.get_default_path), and to the apps screen when none is set. So restaurant staff get
`User.default_app = "resto"`, whose route /restaurant opens their own screen; it is set and cleared
as their roles change, and on every migrate.

Frappe asks the `get_website_user_home_page` hook for the home page of any signed-in user who has no
home page set on a role, no portal default and no default app (frappe.website.utils.get_home_page);
it is cached per user under "home_page".
"""

import frappe

from resto.resto.utils import ALL_ROLES, MANAGER

APP = "resto"
# An administrator always keeps ERPNext's own desk.
ADMIN_ROLES = ("System Manager",)
# An accountant keeps it too, unless they are the restaurant's manager.
FULL_ERP_ROLES = ("Accounts Manager", "Accounts User")


def keeps_full_desk(roles=None):
	roles = set(roles if roles is not None else frappe.get_roles())
	if roles & set(ADMIN_ROLES):
		return True
	if MANAGER in roles:
		return False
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


def sync_default_app(user, roles=None):
	"""Restaurant staff open the restaurant app after signing in; others are left as they are. Only
	a default app this sets is cleared, never one a user or an administrator chose."""
	if not user or user in ("Guest", "Administrator"):
		return
	if not frappe.db.has_column("User", "default_app"):
		return
	current = frappe.db.get_value("User", user, "default_app")
	roles = roles if roles is not None else frappe.get_roles(user)
	wanted = APP if not keeps_full_desk(roles) else None
	if wanted and not current:
		frappe.db.set_value("User", user, "default_app", APP, update_modified=False)
	elif not wanted and current == APP:
		frappe.db.set_value("User", user, "default_app", None, update_modified=False)
	else:
		return
	frappe.cache.hdel("home_page", user)


def on_user_update(doc, method=None):
	if doc.user_type == "System User":
		# The roles as saved: the role cache may still hold the old ones.
		sync_default_app(doc.name, [r.role for r in doc.get("roles") or []] + ["All"])


def sync_all_default_apps():
	for user in frappe.get_all("User", filters={"enabled": 1, "user_type": "System User"}, pluck="name"):
		sync_default_app(user)
