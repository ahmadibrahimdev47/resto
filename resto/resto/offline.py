"""Full offline mode (D-360): the floor screen keeps taking orders while the server cannot be reached.

A new order made with no connection lives on the device under a temporary number (per device, so
two devices never clash). Its first change in the device's outbox (D-213) is sync_offline_order,
sent once the server answers: it makes the real order, once (the device's id is the key of its
Resto Offline Log row, so a retry or two requests at once make one order), and answers with the
real name; the device then sends the order's other changes (dishes, kitchen tickets printed on
the device, D-219) to it. What was saved with something to look at, and what the server refused,
is listed in «مراجعة ما بعد الانقطاع».
"""

import json

import frappe
from frappe import _
from frappe.utils import add_days, cint, get_datetime, now_datetime

from resto.resto.utils import CASHIER, HOST, WAITER, get_settings, has_role, require_role

ACTIVE = ("Open", "Bill Requested")
# In a log's details: dishes on a device's paper that are not on the order.
PRINTED_LEFT = "printed_left"
ORDER_TYPES = ("Dine In", "Takeaway", "Delivery")
# A device's clock is trusted for when it opened the order, within these bounds.
MAX_AGE_DAYS = 3


def full_offline_on():
	return bool(cint(get_settings().get("full_offline")))


def _ref(value, label):
	value = (value or "").strip()
	if not value or len(value) > 80 or not all(c.isalnum() or c in "-_:" for c in value):
		frappe.throw(_("Invalid {0}").format(label))
	return value


def _made_at(value):
	"""When the device made it, within reason (a wrong device clock is not trusted)."""
	now = now_datetime()
	try:
		at = get_datetime(value) if value else None
	except Exception:
		at = None
	if not at or at > now or at < add_days(now, -MAX_AGE_DAYS):
		return now
	return at


def _existing(offline_id, lock=False):
	# lock: a locking read, which sees what another request committed after this one began.
	log = frappe.db.get_value("Resto Offline Log", offline_id, ["resto_order", "kind"], as_dict=True, for_update=lock)
	return log.resto_order if log and log.kind == "Order" else None


KEY = "Resto Order Key"
KEY_DAYS = 30


def claim(offline_id):
	"""The order already made for this id of a device, or None: the caller makes it, then claimed().

	A server too slow to answer may still be making the order when the device, taking it for away, asks
	again as a temporary one (D-370). The row's name is the id, so the second request waits here for
	the first one to end. Called before anything is written."""
	made = frappe.db.get_value(KEY, offline_id, "resto_order")
	if made:
		return made
	told = len(frappe.message_log)
	key = frappe.get_doc({"doctype": KEY, "offline_ref": offline_id})
	key.flags.ignore_permissions = True
	try:
		key.insert()
	except frappe.DuplicateEntryError:
		frappe.local.message_log = frappe.message_log[:told]
		# The other request ended after this one began: its order is seen only from a new start.
		frappe.db.rollback()
		made = frappe.db.get_value(KEY, offline_id, "resto_order")
		if not made:
			raise
		return made
	return None


def claimed(offline_id, order):
	frappe.db.set_value(KEY, offline_id, "resto_order", order, update_modified=False)


def clear_old_keys():
	"""Each day: a device sends its orders long before a month has passed."""
	frappe.db.delete(KEY, {"creation": ("<", add_days(now_datetime(), -KEY_DAYS))})


def _answer(name, view):
	from resto.resto.floor import _order_view

	doc = frappe.get_doc("Resto Order", name)
	review = frappe.db.get_value("Resto Offline Log", {"resto_order": name, "kind": "Order"}, "status") == "Needs Review"
	return {
		"synced": name,
		"order_no": doc.order_no,
		"review": int(review),
		"view": _order_view(doc) if cint(view) else None,
	}


@frappe.whitelist(methods=["POST"])
def sync_offline_order(
	order,
	offline_id,
	order_type="Dine In",
	table=None,
	guests=1,
	customer_name=None,
	phone=None,
	address=None,
	delivery_zone=None,
	new_customer=0,
	made_at=None,
	device=None,
	view=0,
	op=None,
):
	"""Make the real order of one made on a device with no connection, once.

	order: its temporary number on the device. The order is made even when the shift was closed
	meanwhile or its table was taken by another order (its dishes may be cooked already): the log
	says so, and the floor lists a taken table's order apart until it is merged or moved."""
	require_role(WAITER, CASHIER)
	offline_id = _ref(offline_id, _("offline id"))
	# The number its papers carried (the device names it OFF-<number>).
	temp_no = (order or "").removeprefix("OFF-")[:40]
	if order_type not in ORDER_TYPES:
		frappe.throw(_("Invalid order type"))
	done = _existing(offline_id)
	if done:
		return _answer(done, view)
	if not full_offline_on():
		frappe.throw(_("Full Offline Mode is off in Resto Settings: this order was not saved"))
	from resto.resto import delivery, shift
	from resto.resto.floor import _customer_details, _free_paid_tables

	opened = _made_at(made_at)
	notes = []
	made = claim(offline_id)
	if made:
		done = _existing(offline_id)
		if done:
			return _answer(done, view)
		# Made by the request the device gave up on (floor.create_order): it is this order, unless
		# somebody cancelled it meanwhile, empty as it was.
		if frappe.db.get_value("Resto Order", made, "status") not in ACTIVE:
			made = None
	# The log row first: its name is the device's id, so a second request for the same order waits
	# here for the first one and then finds its order.
	log = frappe.get_doc(
		{
			"doctype": "Resto Offline Log",
			"offline_ref": offline_id,
			"kind": "Order",
			"status": "Synced",
			"temp_no": temp_no,
			"user": frappe.session.user,
			"device": (device or "")[:40],
			"made_at": opened,
			"synced_at": now_datetime(),
			"resto_order": made,
		}
	)
	log.flags.ignore_permissions = True
	try:
		log.insert()
	except frappe.DuplicateEntryError:
		done = _existing(offline_id, lock=True)
		if done:
			return _answer(done, view)
		raise
	if made:
		frappe.db.set_value("Resto Order", made, {"offline_no": temp_no, "resto_offline_id": offline_id}, update_modified=False)
		return _answer(made, view)

	allowed, reason = shift.ordering_allowed()
	if not allowed:
		notes.append(_("Made while no shift was open on the server: {0}").format(reason))
	try:
		customer, customer_name, phone, address = _customer_details(
			None, customer_name, phone, address, new_customer, order_type
		)
	except frappe.ValidationError as e:
		# The phone was another customer's meanwhile: the order keeps the name and phone typed.
		notes.append(_("Customer not linked: {0}").format(frappe.utils.strip_html(str(e))))
		customer = None
		customer_name = (customer_name or "").strip() or None
	table = table if order_type == "Dine In" else None
	conflict = None
	if table:
		if not frappe.db.exists("Resto Table", {"name": table, "is_active": 1}):
			notes.append(_("Table {0} is not active any more: the order was saved without a table").format(table))
			table = None
		else:
			frappe.db.sql("select name from `tabResto Table` where name = %s for update", table)
			conflict = frappe.db.get_value(
				"Resto Order",
				{"resto_table": table, "status": ("in", ACTIVE), "rebill": 0, "resto_offline_conflict": 0},
				"name",
			)
			if conflict:
				notes.append(
					_("Table {0} had the order {1} meanwhile: merge the two orders, or move this one to another table").format(
						table, conflict
					)
				)
	if order_type == "Dine In" and not table:
		order_type = "Takeaway"
		notes.append(_("Saved as a takeaway order, with no table"))

	if delivery_zone and not any(z["zone"] == delivery_zone for z in delivery.zones()):
		notes.append(_("The delivery area {0} is not on the list any more: the order has the default fee").format(delivery_zone))
		delivery_zone = None

	doc = frappe.new_doc("Resto Order")
	doc.update(
		{
			"order_type": order_type,
			"resto_table": table,
			"guests": cint(guests) or 1,
			"customer": customer,
			"customer_name": customer_name,
			"phone": phone,
			"address": address,
			"delivery_zone": delivery_zone or None,
			"delivery_status": "Pending" if order_type == "Delivery" else None,
		}
	)
	doc.flags.ignore_permissions = True
	doc.flags.resto_offline_opened_at = opened
	doc.flags.resto_offline_conflict = bool(conflict)
	doc.insert()
	doc.db_set(
		{"offline_no": temp_no, "resto_offline_id": offline_id, "resto_offline_conflict": int(bool(conflict))},
		update_modified=False,
	)
	claimed(offline_id, doc.name)
	if table and not conflict:
		_free_paid_tables(table, _("Table freed: new guests seated"))
	log.db_set(
		{
			"resto_order": doc.name,
			"status": "Needs Review" if notes else "Synced",
			"message": "\n".join(notes) or None,
		},
		update_modified=False,
	)
	from resto.resto.utils import publish

	publish("order", order=doc.name)
	return _answer(doc.name, view)


def numbers_of(order):
	"""The temporary numbers on an order's papers (D-362): its own, and those of the orders merged
	into it (their kitchen tickets keep them). On each of its invoices, to match paper with bill."""
	numbers = [order.get("offline_no")]
	if order.name:
		numbers += frappe.get_all(
			"Resto Kitchen Ticket",
			filters={"resto_order": order.name, "offline_no": ("is", "set")},
			pluck="offline_no",
			order_by="sent_at asc",
		)
	return ", ".join(dict.fromkeys(n for n in numbers if n))[:140] or None


def log_printed_left(order, left, printed_at=None):
	"""Dishes a device printed for the kitchen with no connection that are not on the order (taken off
	or sent meanwhile on another screen): the kitchen may have made what nobody pays for, so they are
	listed for review and in the report of the interruption (D-362)."""
	log = frappe.get_doc(
		{
			"doctype": "Resto Offline Log",
			# A send is recorded once (its op), so this is too.
			"offline_ref": f"left-{frappe.generate_hash(length=20)}",
			"kind": "Change",
			"status": "Needs Review",
			"resto_order": order.name,
			"temp_no": order.get("offline_no"),
			"user": frappe.session.user,
			"made_at": printed_at or now_datetime(),
			"synced_at": now_datetime(),
			"message": _("Printed for the kitchen but not on the order: {0}").format(
				", ".join(f"{qty:g} × {frappe.get_cached_value('Item', item, 'item_name') or item}" for item, qty in left.items())
			),
			"details": json.dumps(
				{"method": PRINTED_LEFT, "args": {"items": [{"item_code": item, "qty": qty} for item, qty in left.items()]}}
			),
		}
	)
	log.flags.ignore_permissions = True
	log.insert()


@frappe.whitelist(methods=["POST"])
def log_refused(op, order=None, method=None, label=None, message=None, made_at=None, device=None, details=None):
	"""A change made with no connection that the server refused once it answered (an item taken off
	the menu, an order closed meanwhile): listed for review, once."""
	require_role(WAITER, CASHIER, HOST)
	op = _ref(op, _("change id"))
	if frappe.db.exists("Resto Offline Log", op):
		return op
	real = order if order and frappe.db.exists("Resto Order", order) else None
	if not real and order:
		real = frappe.db.get_value("Resto Order", {"offline_no": order.removeprefix("OFF-")}, "name")
	try:
		payload = json.loads(details) if isinstance(details, str) else details
	except ValueError:
		payload = None
	log = frappe.get_doc(
		{
			"doctype": "Resto Offline Log",
			"offline_ref": op,
			"kind": "Change",
			"status": "Failed",
			"resto_order": real,
			"temp_no": (order or "").removeprefix("OFF-")[:40] if not real else frappe.db.get_value("Resto Order", real, "offline_no"),
			"user": frappe.session.user,
			"device": (device or "")[:40],
			"made_at": _made_at(made_at),
			"synced_at": now_datetime(),
			"message": "\n".join(
				x for x in ((label or "")[:500], frappe.utils.strip_html(message or "")[:1000]) if x
			),
			"details": json.dumps({"method": method, "args": payload}, default=str)[:20000] if payload else None,
		}
	)
	log.flags.ignore_permissions = True
	log.insert()
	return log.name


def _open_rows(days=2):
	return frappe.get_all(
		"Resto Offline Log",
		filters={"status": ("in", ("Needs Review", "Failed")), "creation": (">=", add_days(now_datetime(), -days))},
		fields=["name", "status", "kind", "resto_order", "temp_no", "user", "made_at", "synced_at", "message", "details"],
		order_by="creation desc",
		limit=200,
	)


@frappe.whitelist()
def review():
	"""«مراجعة ما بعد الانقطاع»: what needs a look (the last two days), then the last saved."""
	require_role(WAITER, CASHIER, HOST)
	rows = _open_rows()
	done = frappe.get_all(
		"Resto Offline Log",
		filters={"status": ("in", ("Synced", "Fixed")), "creation": (">=", add_days(now_datetime(), -2))},
		fields=["name", "status", "kind", "resto_order", "temp_no", "user", "made_at", "synced_at", "message"],
		order_by="creation desc",
		limit=50,
	)
	for r in rows:
		r.retry = 0
		try:
			d = json.loads(r.details or "{}")
		except ValueError:
			d = {}
		r.retry = int(r.kind == "Change" and d.get("method") == "add_items" and bool(r.resto_order))
		r.pop("details", None)
		r.user_name = frappe.utils.get_fullname(r.user) if r.user else ""
	return {"open": rows, "done": done, "can_fix": int(has_role(CASHIER))}


@frappe.whitelist(methods=["POST"])
def mark_fixed(name, note=None):
	"""A row looked at and dealt with (the orders merged, the dishes added by hand)."""
	require_role(CASHIER)
	log = frappe.get_doc("Resto Offline Log", name)
	if log.status not in ("Needs Review", "Failed"):
		return log.status
	log.db_set(
		{"status": "Fixed", "fixed_by": frappe.session.user, "fixed_at": now_datetime(), "fix_note": (note or "")[:500] or None}
	)
	return "Fixed"


@frappe.whitelist(methods=["POST"])
def retry(name):
	"""Adds again the dishes of a refused add_items change (now that the reason may be gone): the
	server checks them as for any new dish; done, the row is fixed."""
	require_role(WAITER, CASHIER)
	log = frappe.get_doc("Resto Offline Log", name)
	if log.status != "Failed" or log.kind != "Change" or not log.resto_order:
		frappe.throw(_("This row cannot be sent again"))
	try:
		d = json.loads(log.details or "{}")
	except ValueError:
		d = {}
	if d.get("method") != "add_items":
		frappe.throw(_("This row cannot be sent again"))
	from resto.resto.floor import add_items

	items = (d.get("args") or {}).get("items") or []
	add_items(log.resto_order, json.dumps(items), op=f"retry-{log.name}"[:80])
	log.db_set({"status": "Fixed", "fixed_by": frappe.session.user, "fixed_at": now_datetime(), "fix_note": _("Sent again")})
	return "Fixed"


@frappe.whitelist(allow_guest=True, methods=["GET"])
def service_worker():
	"""The floor screen's service worker (resto/public/js/resto_sw.js), served from here so it may
	cover the desk's pages (Service-Worker-Allowed: /); a file under /assets could cover only its
	own folder."""
	from werkzeug.wrappers import Response

	with open(frappe.get_app_path("resto", "public", "js", "resto_sw.js"), encoding="utf-8") as f:
		body = f.read()
	res = Response(body, mimetype="application/javascript")
	res.headers["Service-Worker-Allowed"] = "/"
	res.headers["Cache-Control"] = "no-cache"
	return res


def attention_row():
	"""The «لوحة اليوم» row: what was saved after a lost connection and needs a look."""
	rows = _open_rows()
	if not rows:
		return []
	return [
		{
			"kind": "offline",
			"title": _("After the connection was lost: {0} to look at", context="Resto Today").format(len(rows)),
			"note": "، ".join(sorted({r.temp_no or r.resto_order or "" for r in rows if r.temp_no or r.resto_order})[:5]),
			"minutes": None,
			"link": {"list": "Resto Offline Log", "filters": {"status": ["in", ["Needs Review", "Failed"]]}},
		}
	]
