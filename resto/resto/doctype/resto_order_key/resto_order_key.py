from frappe.model.document import Document


class RestoOrderKey(Document):
	"""The device's id of a new order while full offline mode is on (D-370), so an order asked for twice
	(the answer was too slow, and the device went on with no connection) is made once. Written by
	resto.resto.offline and cleared there after a month."""
