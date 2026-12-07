import frappe
from frappe import _
from frappe.model.document import Document


class RestoDepreciationEntry(Document):
	"""Depreciation booked as an amount, with no Asset document (D-319): written by the server only,
	next to the Journal Entry it posted; cancelling that entry is how one is undone."""

	def validate(self):
		if not self.is_new():
			frappe.throw(_("A depreciation entry cannot be changed: cancel its Journal Entry instead"))
