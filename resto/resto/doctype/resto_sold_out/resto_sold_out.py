from frappe.model.document import Document


class RestoSoldOut(Document):
	"""A dish marked «Sold Out Today» (D-326), and who put it back on the menu. Written by the
	server only: the list is the log of who marked what, and when."""
