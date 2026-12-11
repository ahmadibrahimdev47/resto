import frappe
from frappe import _
from frappe.model.document import Document


class RestoOfflineLog(Document):
	"""What a device saved after it lost the connection to the server (D-360). Written by the server
	only (resto.resto.offline); marked fixed there, never deleted."""

	def validate(self):
		if not self.is_new() and not self.flags.ignore_permissions:
			frappe.throw(_("An offline log is changed only from «مراجعة ما بعد الانقطاع»"))

	def on_trash(self):
		frappe.throw(_("An offline log cannot be deleted"))
