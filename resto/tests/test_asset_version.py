"""The desk links resto's and erp_enhancements' CSS with a hash of their content (D-349).

nginx tells browsers to keep /assets for a year: with a plain path a browser that opened the site
before an update keeps the old file. A new content must give a new URL.

bench --site test.resto run-tests --module resto.tests.test_asset_version
"""

import hashlib
import os

import frappe
from frappe.tests import IntegrationTestCase


class TestAssetVersion(IntegrationTestCase):
	def test_each_css_link_carries_the_hash_of_its_file(self):
		links = frappe.get_hooks("app_include_css")
		for app, name in (("resto", "resto.css"), ("erp_enhancements", "erp_enhancements.css")):
			path = f"/assets/{app}/css/{name}"
			with open(os.path.join(frappe.get_app_path(app), "public", "css", name), "rb") as f:
				digest = hashlib.md5(f.read(), usedforsecurity=False).hexdigest()[:10]
			self.assertIn(f"{path}?v={digest}", links)
			self.assertNotIn(path, links)

	def test_the_helper_is_not_read_as_a_hook(self):
		self.assertFalse(frappe.get_hooks("_versioned"))
