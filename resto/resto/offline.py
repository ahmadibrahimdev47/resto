"""Full offline mode (D-360): the floor screen keeps taking orders while the server cannot be reached.

A new order made with no connection lives on the device under a temporary number (per device, so
two devices never clash). Its first change in the device's outbox (D-213) is sync_offline_order,
sent once the server answers: it makes the real order, once (the device's id is the key of its
Resto Offline Log row, so a retry or two requests at once make one order), and answers with the
real name; the device then sends the order's other changes (dishes, kitchen tickets printed on
the device, D-219) to it. A bill paid on the device (D-377) follows them: settle_offline bills it
once, as it was paid, or keeps the money taken on record for review. What was saved with something to look at, and what the server refused,
is listed in «مراجعة ما بعد الانقطاع».
"""

import json

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, get_datetime, now_datetime

from resto.resto.utils import CASHIER, HOST, WAITER, get_settings, has_role, require_role

ACTIVE = ("Open", "Bill Requested")
# In a log's details: dishes on a device's paper that are not on the order.
PRINTED_LEFT = "printed_left"
# In a log's details: a bill paid on a device.
PAYMENT = "settle_offline"
# In a log's details: an order made on a device that the server would not save.
ORDER = "sync_offline_order"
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
	if not full_offline_on() and not frappe.flags.resto_offline_again:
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
			# Nothing but the shift to look at: done once the order is billed (payment_billed).
			"details": json.dumps({"shift_only": 1}) if not allowed and len(notes) == 1 else None,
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


KEPT_ORDERS = 40


@frappe.whitelist()
def open_orders(names):
	"""The open orders of these names as the floor screen shows them: the cashier's device keeps them,
	so a table seated before the connection was lost is opened and paid on it (D-378). It asks only for
	those changed since it read them."""
	require_role(WAITER, CASHIER)
	from resto.resto.floor import _order_view

	names = json.loads(names) if isinstance(names, str) else names
	names = [n for n in names or [] if isinstance(n, str)][:KEPT_ORDERS]
	found = frappe.get_all("Resto Order", filters={"name": ("in", names), "status": ("in", ACTIVE)}, pluck="name") if names else []
	return [_order_view(frappe.get_doc("Resto Order", name)) for name in found]


# --------------------------------------------------------------------------- payment (D-377)


def payment_modes(settings=None):
	"""The payment methods of a bill, as billing.bill_preview gives them, for a bill paid on a device
	while the server is away."""
	from resto.resto import sources

	profile = (settings or get_settings()).pos_profile
	if not profile:
		return []
	rows = frappe.get_all(
		"POS Payment Method",
		filters={"parent": profile, "parenttype": "POS Profile"},
		fields=["mode_of_payment", "default"],
		order_by="idx asc",
	)
	allowed = sources.bill_modes([r.mode_of_payment for r in rows])
	out = []
	for r in rows:
		mode = frappe.get_cached_value("Mode of Payment", r.mode_of_payment, ["type", "enabled"], as_dict=True)
		if mode and mode.enabled and r.mode_of_payment in allowed:
			out.append({"mode_of_payment": r.mode_of_payment, "type": mode.type, "default": cint(r.default)})
	return out


def _real_order(order):
	"""The order of a name or of a device's temporary number, or None."""
	if order and frappe.db.exists("Resto Order", order):
		return order
	return frappe.db.get_value("Resto Order", {"offline_no": order.removeprefix("OFF-")}, "name") if order else None


def _money(value):
	return frappe.format(flt(value), "Currency")


def _paid_text(payments, amount):
	"""«Paid on the device: 250 (Cash 300, change 50)»."""
	taken = [p for p in payments if flt(p.get("amount"))]
	parts = [f"{_(p.get('mode_of_payment') or '')} {_money(p.get('amount'))}" for p in taken]
	change = sum(flt(p.get("amount")) for p in taken) - flt(amount)
	if change > 0.005:
		parts.append(_("change {0}", context="Resto Offline").format(_money(change)))
	return _("Paid on the device with no connection: {0} ({1})").format(_money(amount), "، ".join(parts))


def _payment_answer(name, lock=False):
	row = frappe.db.get_value(
		"Resto Offline Log", name, ["kind", "status", "resto_order", "sales_invoice", "message"], as_dict=True, for_update=lock
	)
	if not row or row.kind != "Payment":
		return None
	return {
		"order": row.resto_order,
		"sales_invoice": row.sales_invoice,
		"review": int(row.status in ("Needs Review", "Failed")),
		"message": row.message,
	}


def _bill(order, payments, expected, request_id, free_table=0):
	"""Bill an order for the money a device took: that amount exactly, on the same methods."""
	from resto.resto import billing, floor

	doc = frappe.get_doc("Resto Order", order)
	# A takeaway paid first is sent to the kitchen by the payment: here the device printed the
	# ticket, so a dish still unsent is one whose ticket was refused, not one to cook again.
	unsent = [d.item_name for d in doc.active_lines() if d.kitchen_status == "Not Sent"] if doc.status in ACTIVE else []
	if unsent:
		frappe.throw(_("Send these items to the kitchen or remove them first: {0}").format(", ".join(unsent)))
	kept = frappe.flags.resto_paid_offline
	frappe.flags.resto_paid_offline = 1
	try:
		return floor.settle(
			order, json.dumps(payments), expected=flt(expected), request_id=request_id, free_table=free_table
		)["sales_invoice"]
	except billing.BillChanged:
		payable = billing.payable_amount(billing.build_invoice(frappe.get_doc("Resto Order", order)))
		frappe.throw(
			_("The bill on the server is {0}, and {1} was taken for it. Correct the order, or settle the difference with the guest.").format(
				_money(payable), _money(expected)
			)
		)
	finally:
		frappe.flags.resto_paid_offline = kept


def _try_bill(order, args, request_id):
	"""(invoice, None), or (None, why) with nothing of the bill left behind."""
	told = len(frappe.message_log)
	frappe.db.savepoint("resto_offline_payment")
	try:
		return _bill(order, args.get("payments") or [], args.get("expected"), request_id, args.get("free_table")), None
	except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
		raise  # not billed and not logged: the device sends it again
	except Exception as e:
		frappe.db.rollback(save_point="resto_offline_payment")
		# Nothing of the bill that was undone is printed or announced.
		frappe.db.after_commit.reset()
		frappe.local.message_log = frappe.message_log[:told]
		if not isinstance(e, frappe.ValidationError | frappe.PermissionError):
			frappe.log_error(title=_("Offline payment {0} was not billed").format(request_id))
		return None, frappe.utils.strip_html(str(e))[:1000] or type(e).__name__


@frappe.whitelist(methods=["POST"])
def settle_offline(
	order, payments, expected, request_id, free_table=0, paid_at=None, device=None, temp_no=None, view=0, op=None
):
	"""Bill, once, an order paid on a device while the server was away.

	The money is in the drawer already, so it is never refused: billed as it was paid, or, when the
	bill is another one now, the shift is closed or stock is short, the order stays as it is and the
	payment is listed for review with what was taken and why it was not billed. request_id: the
	payment's id on the device, also the key of its log row and of the invoice."""
	require_role(CASHIER)
	request_id = _ref(request_id, _("payment id"))
	done = _payment_answer(request_id)
	if done:
		return done
	payments = [
		{"mode_of_payment": p.get("mode_of_payment"), "amount": flt(p.get("amount"))}
		for p in (json.loads(payments) if isinstance(payments, str) else payments or [])
	]
	real = _real_order(order)
	paid_text = _paid_text(payments, expected)
	# The log row first (as for an order): a second request for the same payment waits here.
	log = frappe.get_doc(
		{
			"doctype": "Resto Offline Log",
			"offline_ref": request_id,
			"kind": "Payment",
			"status": "Synced",
			"resto_order": real,
			"temp_no": (frappe.db.get_value("Resto Order", real, "offline_no") if real else None)
			or (temp_no or "").removeprefix("OFF-")[:40],
			"user": frappe.session.user,
			"device": (device or "")[:40],
			"made_at": _made_at(paid_at),
			"synced_at": now_datetime(),
			"paid_amount": flt(expected),
			"message": paid_text,
			"details": json.dumps(
				{
					"method": PAYMENT,
					"args": {"payments": payments, "expected": flt(expected), "free_table": cint(free_table)},
				}
			),
		}
	)
	log.flags.ignore_permissions = True
	try:
		log.insert()
	except frappe.DuplicateEntryError:
		done = _payment_answer(request_id, lock=True)
		if done:
			return done
		raise
	if real:
		args = {"payments": payments, "expected": expected, "free_table": free_table}
		invoice, why = _try_bill(real, args, request_id)
	else:
		invoice, why = None, _("The order {0} is not on the server").format(order)
	if invoice:
		log.db_set("sales_invoice", invoice, update_modified=False)
	else:
		log.db_set({"status": "Failed", "message": f"{paid_text}\n{why}"}, update_modified=False)
	return _payment_answer(request_id)


def _waiting_payments(order):
	return frappe.get_all(
		"Resto Offline Log",
		filters={"resto_order": order, "kind": "Payment", "status": ("in", ("Needs Review", "Failed"))},
		fields=["name", "paid_amount", "made_at", "user", "details"],
		order_by="made_at asc",
	)


def paid_waiting(order):
	"""What devices took for this order with no connection and is not billed yet: the payment card
	says so and starts with those amounts, so the guest's money is not asked for twice."""
	rows = _waiting_payments(order)
	if not rows:
		return None
	payments = []
	for r in rows:
		payments += (json.loads(r.details or "{}").get("args") or {}).get("payments") or []
	return {
		"amount": sum(flt(r.paid_amount) for r in rows),
		"made_at": rows[0].made_at,
		"user_name": frappe.utils.get_fullname(rows[0].user) if rows[0].user else "",
		"payments": payments,
	}


def unbilled_payments(shift):
	"""The payments its cashier took with no connection since the shift was opened, not billed yet."""
	return frappe.get_all(
		"Resto Offline Log",
		filters={
			"kind": "Payment",
			"status": ("in", ("Needs Review", "Failed")),
			"user": shift.user,
			"made_at": (">=", shift.opening_time),
		},
		fields=["name", "paid_amount"],
	)


@frappe.whitelist(methods=["POST"])
def bill_again():
	"""Bill every payment this cashier took on a device that was not billed, the oldest first (the stock
	was received, the shift is open now), its order saved first when the server had refused it. Only
	their own: the money is in their drawer. One that still cannot be billed stays listed, with its
	reason now."""
	require_role(CASHIER)
	billed, left = 0, 0
	for row in _open_rows():
		if row.kind != "Payment" or row.status != "Failed" or row.user != frappe.session.user:
			continue
		if not row.resto_order:
			refused = _refused_order(row)
			if not refused:
				continue
			told = len(frappe.message_log)
			frappe.db.savepoint("resto_offline_order")
			try:
				_save_refused(refused)
			except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
				raise
			except Exception:
				# Still refused: as it was, with Send Again to see why.
				frappe.db.rollback(save_point="resto_offline_order")
				frappe.local.message_log = frappe.message_log[:told]
				left += 1
				continue
		elif frappe.db.get_value("Resto Order", row.resto_order, "status") in ACTIVE:
			_bill_row(row.name)
		else:
			continue
		if frappe.db.get_value("Resto Offline Log", row.name, "status") == "Fixed":
			billed += 1
		else:
			left += 1
	return {"billed": billed, "left": left}


def _args(row):
	"""(method, args) kept in a log row's details."""
	try:
		d = json.loads(row.details or "{}")
	except ValueError:
		d = {}
	return d.get("method"), d.get("args") or {}


def _bill_row(name):
	"""Bill a payment's row: billed, the row is fixed with it (payment_billed); else it has the reason now."""
	row = frappe.get_doc("Resto Offline Log", name)
	_method, args = _args(row)
	invoice, why = _try_bill(row.resto_order, args, row.name)
	if not invoice:
		row.db_set("message", f"{_paid_text(args.get('payments') or [], args.get('expected'))}\n{why}", update_modified=False)
	return invoice


def _is_refused_order(row):
	return row.kind == "Change" and row.status == "Failed" and _args(row)[0] == ORDER


def _refused_order(payment):
	"""The row of the order a payment was taken for, when the server had refused that order too."""
	temp = _args(payment)[1].get("order")
	if not temp:
		return None
	for row in frappe.get_all(
		"Resto Offline Log",
		filters={
			"kind": "Change",
			"status": "Failed",
			"user": payment.user,
			"device": payment.device or ("is", "not set"),
			"temp_no": temp.removeprefix("OFF-"),
			"resto_order": ("is", "not set"),
		},
		fields=["name", "kind", "status", "details"],
		order_by="creation desc",
	):
		if _is_refused_order(row):
			return row.name
	return None


def _jobs(log, args):
	"""The changes of a refused order, as its device had them waiting. A row with only its dishes (an
	older screen): those printed for the kitchen, then the others."""
	if args.get("jobs"):
		return [j for j in args["jobs"] if isinstance(j, dict) and j.get("method") in ("add_items", "send_to_kitchen")]
	items = [d for d in args.get("items") or [] if d.get("item_code") and flt(d.get("qty")) > 0]
	cooked = [d for d in items if d.get("kitchen_status") != "Not Sent"]
	jobs = []
	for part, rows in (("cooked", cooked), ("unsent", [d for d in items if d not in cooked])):
		if rows:
			jobs.append(
				{
					"method": "add_items",
					"op": f"{log.name}-{part}"[:40],
					"args": {
						"items": [{"item_code": d["item_code"], "qty": flt(d["qty"])} for d in rows],
						"kitchen_printed": int(part == "cooked"),
					},
					"at_dt": args.get("made_at"),
				}
			)
	if cooked:
		printed = {}
		for d in cooked:
			printed[d["item_code"]] = printed.get(d["item_code"], 0) + flt(d["qty"])
		jobs.append({"method": "send_to_kitchen", "op": f"{log.name}-sent"[:40], "args": {"printed": printed}})
	return jobs


def _save_refused(name):
	"""Save an order the server had refused (D-381), as if the device sent it now: the order, its dishes
	and kitchen papers, then the payments taken for it. A dish refused now is listed on its own row, as
	at any sync; so is a payment not billed. Returns the order's name."""
	from resto.resto import floor

	# Locked: pressed twice, the second finds it done.
	log = frappe.get_doc("Resto Offline Log", name, for_update=True)
	if not _is_refused_order(log):
		frappe.throw(_("This row cannot be sent again"))
	_method, args = _args(log)
	fields = (
		"order", "offline_id", "order_type", "table", "guests", "customer_name", "phone", "address", "delivery_zone",
		"new_customer", "made_at", "device",
	)
	kept = frappe.flags.resto_offline_again
	frappe.flags.resto_offline_again = 1  # full offline mode may be off by now
	try:
		order = sync_offline_order(**{f: args.get(f) for f in fields if args.get(f) is not None})["synced"]
	finally:
		frappe.flags.resto_offline_again = kept
	for job in _jobs(log, args):
		a = job.get("args") or {}
		op = job.get("op")
		told = len(frappe.message_log)
		frappe.db.savepoint("resto_offline_change")
		try:
			if job["method"] == "add_items":
				floor.add_items(
					order, json.dumps(a.get("items") or []), op=op, kitchen_printed=cint(a.get("kitchen_printed")), made_at=job.get("at_dt")
				)
			else:
				floor.send_to_kitchen(
					order, printed=json.dumps(a.get("printed") or {}), op=op, printed_at=a.get("printed_at"),
					lines=json.dumps(a.get("lines") or []),
				)
		except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
			raise
		except Exception as e:
			frappe.db.rollback(save_point="resto_offline_change")
			frappe.local.message_log = frappe.message_log[:told]
			log_refused(
				op or frappe.generate_hash(length=20), order, job["method"], job.get("label"), str(e), job.get("at_dt"),
				log.device, json.dumps({**a, "order": order}),
			)
	log.db_set(
		{
			"status": "Fixed",
			"resto_order": order,
			"fixed_by": frappe.session.user,
			"fixed_at": now_datetime(),
			"fix_note": _("Sent again"),
		}
	)
	for row in frappe.get_all(
		"Resto Offline Log",
		filters={
			"kind": "Payment",
			"status": "Failed",
			"user": log.user,
			"device": log.device or ("is", "not set"),
			"temp_no": log.temp_no,
			"resto_order": ("is", "not set"),
		},
		pluck="name",
	):
		frappe.db.set_value("Resto Offline Log", row, "resto_order", order, update_modified=False)
		# Billed at once by the cashier who has the money; else it waits with its order, to be billed.
		if has_role(CASHIER) and log.user == frappe.session.user:
			_bill_row(row)
	return order


def payment_billed(order, invoice):
	"""The order is billed, on the payment card or by sending its offline payment again: the payment's row
	is fixed, and the order's own when all it had to look at was the closed shift (D-382)."""
	rows = [r.name for r in _waiting_payments(order)]
	for r in frappe.get_all(
		"Resto Offline Log", filters={"resto_order": order, "kind": "Order", "status": "Needs Review"}, fields=["name", "details"]
	):
		if json.loads(r.details or "{}").get("shift_only"):
			rows.append(r.name)
	for name in rows:
		frappe.db.set_value(
			"Resto Offline Log",
			name,
			{
				"status": "Fixed",
				"sales_invoice": invoice,
				"fixed_by": frappe.session.user,
				"fixed_at": now_datetime(),
				"fix_note": _("Billed as {0}").format(invoice),
			},
			update_modified=False,
		)


def _kept_details(method, payload):
	"""Whole or not at all: cut, it could not be read again."""
	text = json.dumps({"method": method, "args": payload}, default=str) if payload else None
	return text if text and len(text) <= 200000 else None


@frappe.whitelist(methods=["POST"])
def log_refused(op, order=None, method=None, label=None, message=None, made_at=None, device=None, details=None):
	"""A change made with no connection that the server refused once it answered (an item taken off
	the menu, an order closed meanwhile): listed for review, once."""
	require_role(WAITER, CASHIER, HOST)
	op = _ref(op, _("change id"))
	if frappe.db.exists("Resto Offline Log", op):
		return op
	real = _real_order(order)
	try:
		payload = json.loads(details) if isinstance(details, str) else details
	except ValueError:
		payload = None
	# Money taken for an order the server would not save (D-377).
	paid = payload if isinstance(payload, dict) and (method or "").endswith(PAYMENT) else None
	if paid:
		method = PAYMENT
		try:
			paid["payments"] = json.loads(paid.get("payments") or "[]") if isinstance(paid.get("payments"), str) else paid.get("payments") or []
		except ValueError:
			paid["payments"] = []
		label = _paid_text(paid["payments"], paid.get("expected"))
	elif (method or "").endswith(ORDER):
		method = ORDER
	log = frappe.get_doc(
		{
			"doctype": "Resto Offline Log",
			"offline_ref": op,
			"kind": "Payment" if paid else "Change",
			"status": "Failed",
			"paid_amount": flt(paid.get("expected")) if paid else 0,
			"resto_order": real,
			"temp_no": (order or "").removeprefix("OFF-")[:40] if not real else frappe.db.get_value("Resto Order", real, "offline_no"),
			"user": frappe.session.user,
			"device": (device or "")[:40],
			"made_at": _made_at(made_at),
			"synced_at": now_datetime(),
			"message": "\n".join(
				x for x in ((label or "")[:500], frappe.utils.strip_html(message or "")[:1000]) if x
			),
			"details": _kept_details(method, payload),
		}
	)
	log.flags.ignore_permissions = True
	log.insert()
	return log.name


def _open_rows(days=2):
	"""What needs a look: money not billed first, the oldest on top and however old it is; then the
	orders and changes of the last days."""
	fields = ["name", "status", "kind", "resto_order", "temp_no", "user", "device", "made_at", "synced_at", "message", "details"]
	waiting = ("in", ("Needs Review", "Failed"))
	return frappe.get_all(
		"Resto Offline Log", filters={"status": waiting, "kind": "Payment"}, fields=fields, order_by="made_at asc", limit=200
	) + frappe.get_all(
		"Resto Offline Log",
		filters={"status": waiting, "kind": ("!=", "Payment"), "creation": (">=", add_days(now_datetime(), -days))},
		fields=fields,
		order_by="creation desc",
		limit=200,
	)


@frappe.whitelist()
def review():
	"""«مراجعة ما بعد الانقطاع»: what needs a look (_open_rows), then the last saved."""
	require_role(WAITER, CASHIER, HOST)
	rows = _open_rows()
	done = frappe.get_all(
		"Resto Offline Log",
		filters={"status": ("in", ("Synced", "Fixed")), "creation": (">=", add_days(now_datetime(), -2))},
		fields=["name", "status", "kind", "resto_order", "temp_no", "user", "made_at", "synced_at", "message"],
		order_by="creation desc",
		limit=50,
	)
	cashier = has_role(CASHIER)
	for r in rows:
		r.retry = 0
		method, args = _args(r)
		if r.kind == "Payment":
			if r.resto_order:
				r.retry = int(cashier and frappe.db.get_value("Resto Order", r.resto_order, "status") in ACTIVE)
			else:
				r.retry = int(cashier and bool(_refused_order(r)))
		elif _is_refused_order(r):
			r.retry = 1
			# What was on it: the kitchen may have made it.
			r.dishes = "، ".join(
				f"{flt(d.get('qty')):g} × {d.get('item_name') or d.get('item_code')}" for d in args.get("items") or []
			)
		else:
			r.retry = int(r.kind == "Change" and method == "add_items" and bool(r.resto_order))
		r.pop("details", None)
		r.user_name = frappe.utils.get_fullname(r.user) if r.user else ""
	return {"open": rows, "done": done, "can_fix": int(cashier)}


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
	server checks them as for any new dish; done, the row is fixed. Or bills again a payment taken on a
	device that was not billed (the shift is open now, the stock or the order was corrected). Or saves
	an order the server had refused, with its dishes and its payment (D-381)."""
	require_role(WAITER, CASHIER)
	log = frappe.get_doc("Resto Offline Log", name)
	refused = log.name if _is_refused_order(log) else None
	if log.status == "Failed" and log.kind == "Payment" and not log.resto_order:
		require_role(CASHIER)
		refused = _refused_order(log)
	if refused:
		_save_refused(refused)
		return frappe.db.get_value("Resto Offline Log", log.name, "status")
	if log.status != "Failed" or log.kind not in ("Change", "Payment") or not log.resto_order:
		frappe.throw(_("This row cannot be sent again"))
	try:
		d = json.loads(log.details or "{}")
	except ValueError:
		d = {}
	if d.get("method") == PAYMENT:
		require_role(CASHIER)
		args = d.get("args") or {}
		# Billed, the row is fixed with it (payment_billed).
		_bill(log.resto_order, args.get("payments") or [], args.get("expected"), log.name, args.get("free_table"))
		return frappe.db.get_value("Resto Offline Log", log.name, "status")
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
