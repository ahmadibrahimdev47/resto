"""Server API for the floor screen (waiters, cashiers, hosts). Every call checks roles."""

import json

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, flt, get_datetime, now_datetime, nowdate

from resto.resto import approval, billing, combos, coupons, delivery, kitchen, loyalty, offers, offline, open_price, packaging, pricing, printing, shift, sides, sold_out
from resto.resto.doctype.resto_modifier_group.resto_modifier_group import groups_for_item
from resto.resto.doctype.resto_order.resto_order import ACTIVE, default_service_percent, discount_limit
from resto.resto.utils import (
	CASHIER,
	HOST,
	KITCHEN,
	MANAGER,
	WAITER,
	get_settings,
	has_role,
	publish,
	require_role,
)

STAFF = (WAITER, CASHIER, HOST)


def _loads(value, default=None):
	if isinstance(value, str):
		return json.loads(value) if value else default
	return value if value is not None else default


def _get_order(name, statuses=ACTIVE):
	"""Load and lock an order for change."""
	order = frappe.get_doc("Resto Order", name, for_update=True)
	if statuses and order.status not in statuses:
		frappe.throw(_("Order {0} is {1}").format(order.name, _(order.status, context="Resto")))
	return order


OPS_KEPT = 50


def _op_id(op):
	"""A change's id from the floor screen (D-213): letters, digits, - and _ only."""
	op = (op or "").strip()
	if not op:
		return None
	if len(op) > 40 or not all(ch.isalnum() or ch in "-_" for ch in op):
		frappe.throw(_("Invalid change id"))
	return op


def _get_order_once(name, op):
	"""(order, done): the order locked for change, and whether this change was already applied. A
	change the floor sends again after its connection dropped (the first one may have reached the
	server) is found here and not applied twice: its id was saved with it, in the same transaction."""
	op = _op_id(op)
	doc = frappe.get_doc("Resto Order", name, for_update=True)
	if op and op in (doc.client_ops or "").split():
		return doc, True
	if doc.status not in ACTIVE:
		frappe.throw(_("Order {0} is {1}").format(doc.name, _(doc.status, context="Resto")))
	if op:
		doc.client_ops = " ".join([*(doc.client_ops or "").split()[-(OPS_KEPT - 1) :], op])
	return doc, False


def _save(order):
	order.flags.ignore_permissions = True
	order.flags.resto_api = True
	order.save()
	return order


def _line(order, line_name):
	row = next((d for d in order.items if d.name == line_name), None)
	if not row:
		frappe.throw(_("Line not found on order {0}").format(order.name))
	return row


def _reopen_if_billed(order):
	"""Changing a bill-requested order sends it back to Open; the printed bill is no longer valid."""
	if order.status == "Bill Requested":
		order.status = "Open"
		order.bill_requested_at = None
		order.bill_details = None
		order.bill_service_amount = order.bill_tax_amount = order.bill_grand_total = 0


# --------------------------------------------------------------------------- reading


@frappe.whitelist()
def get_floor():
	require_role(*STAFF)
	settings = get_settings()
	now = now_datetime()
	hold = cint(settings.reservation_hold_minutes) or 30

	orders = frappe.get_all(
		"Resto Order",
		filters={"status": ("in", ACTIVE)},
		fields=[
			"name",
			"order_type",
			"resto_table",
			"status",
			"guests",
			"opened_at",
			"net_total",
			"modified",  # the orders a device keeps for a lost connection are read again when changed (D-378)
			"waiter",
			"customer_name",
			"phone",
			"delivery_status",
			"bill_grand_total",
			"rebill",
			"order_no",
			"offline_no",
			"resto_offline_conflict",
			"staff_meal",
			"staff_for",
			"served_marked_at",
		],
		order_by="opened_at asc",
	)
	# Per order: dishes ready, dishes on it (voided ones left out), lines not sent to the kitchen yet,
	# and the dishes at the kitchen, being made and ready (D-267), for the table cards and the lists.
	counts = (
		{
			r[0]: r[1:]
			for r in frappe.db.sql(
				"""select parent, sum(kitchen_status = 'Ready'), sum(case when kitchen_status != 'Void' then qty else 0 end),
					sum(kitchen_status = 'Not Sent'),
					sum(case when kitchen_status = 'Sent' then qty else 0 end),
					sum(case when kitchen_status = 'In Progress' then qty else 0 end),
					sum(case when kitchen_status = 'Ready' then qty else 0 end),
					sum(kitchen_status != 'Void'), sum(kitchen_status = 'Served')
				from `tabResto Order Item` where parenttype = 'Resto Order' and parent in %s group by parent""",
				[[o.name for o in orders]],
			)
		}
		if orders
		else {}
	)
	last_served = _last_served([o.name for o in orders if o.order_type == "Dine In"])
	billed = (
		set(
			frappe.get_all(
				"Resto Order Invoice",
				filters={"parenttype": "Resto Order", "parent": ("in", [o.name for o in orders]), "cancelled": 0},
				pluck="parent",
			)
		)
		if orders
		else set()
	)
	for o in orders:
		ready, dishes, unsent, sent_qty, progress_qty, ready_qty, lines, served = counts.get(o.name) or (0,) * 8
		o.ready_count = cint(ready)
		o.sent_qty, o.progress_qty, o.ready_qty = flt(sent_qty), flt(progress_qty), flt(ready_qty)
		o.dishes = flt(dishes)
		o.unsent_count = cint(unsent)
		# Lines served, for the card's kitchen state (D-353).
		o.served_lines = cint(served)
		# What the card's menu may cancel without opening the order (D-320).
		o.quick = _quick_state(cint(lines), cint(unsent), o.name in billed)
		o.waiter_name = frappe.utils.get_fullname(o.waiter) if o.waiter else ""
		o.minutes = int((now - get_datetime(o.opened_at)).total_seconds() // 60) if o.opened_at else 0
		_set_served_state(o, cint(lines), cint(served), last_served.get(o.name), now)

	# An order whose invoice was cancelled after the guests left is listed apart, not on the table.
	# So is one saved from a device with no connection after another order took its table (D-360).
	by_table = {o.resto_table: o for o in orders if o.resto_table and not o.rebill and not o.resto_offline_conflict}
	paid_waiting = _paid_waiting(now)

	reservations = frappe.get_all(
		"Resto Reservation",
		filters={"reservation_date": nowdate(), "status": "Booked", "resto_table": ("is", "set")},
		fields=["name", "resto_table", "customer_name", "reservation_time", "guests"],
	)
	reserved = {}
	for r in reservations:
		at = get_datetime(f"{r.reservation_date if r.get('reservation_date') else nowdate()} {r.reservation_time}")
		if add_to_date(at, minutes=-hold) <= now <= add_to_date(at, minutes=hold):
			reserved.setdefault(r.resto_table, r)

	halls = []
	for hall in frappe.get_all(
		"Resto Hall", filters={"is_active": 1}, fields=["name", "grid_columns"], order_by="sequence asc, name asc"
	):
		tables = frappe.get_all(
			"Resto Table",
			filters={"hall": hall.name, "is_active": 1},
			fields=["name", "seats", "shape", "grid_row", "grid_col"],
			order_by="grid_row asc, grid_col asc, name asc",
		)
		for t in tables:
			order = by_table.get(t.name)
			t.order = order
			t.reservation = reserved.get(t.name)
			t.paid = None if order else paid_waiting.get(t.name)
			if order:
				# A bill asked for comes first; then a table served and waiting to pay (D-291).
				t.status = "bill" if order.status == "Bill Requested" else "served" if order.waiting_payment else "occupied"
			elif t.paid:
				t.status = "paid"
			elif t.reservation:
				t.status = "reserved"
			else:
				t.status = "free"
		halls.append({"name": hall.name, "grid_columns": cint(hall.grid_columns) or 6, "tables": tables})

	alerts = kitchen.print_alerts()
	return {
		"halls": halls,
		"orders": [o for o in orders if o.order_type != "Dine In" or o.rebill or o.resto_offline_conflict],
		# Kitchen printing that stopped, shown on the floor too (the kitchen may not look at a screen).
		"kitchen_print": {"unprinted": len(alerts["unprinted"]), "no_screen": alerts["no_screen"]},
		"receipt_mode": printing.receipt_mode(),
		"refresh_seconds": cint(settings.screen_refresh_seconds) or 15,
		# Full offline mode (D-360): new orders and kitchen tickets on the device while the server is away.
		"full_offline": cint(settings.get("full_offline")),
		# The payment methods, for a bill paid on the device meanwhile (D-377).
		"payment_modes": offline.payment_modes(settings) if cint(settings.get("full_offline")) and has_role(CASHIER) else [],
		"server_time": str(now),
		# No kitchen screen moves the dishes: the order screen shows the kitchen state buttons (D-293).
		"kitchen_printers_only": cint(settings.get("kitchen_printers_only")),
		# Paid dine-in tables free themselves when every dish was served (the rule before D-294).
		"auto_free_table": cint(settings.get("auto_free_table_after_payment")),
		# What the floor asks for (D-312): the manager's PIN, and a reason for a void or a cancel.
		"pin_required": int(approval.pin_required()),
		"reasons_required": int(reasons_required()),
		# The shift menu offers «شراء أصل أو معدات» (D-311).
		"asset_purchase": cint(settings.get("asset_purchase")),
		"roles": {
			"manager": has_role(),
			"waiter": has_role(WAITER),
			"cashier": has_role(CASHIER),
			"host": has_role(HOST),
		},
		"service_percent": {
			t: default_service_percent(settings, t) for t in ("Dine In", "Takeaway", "Delivery")
		},
		"delivery_fee": flt(settings.delivery_fee),
		"coupons": coupons.on_floor(settings),  # D-367
		# The areas with their fees (D-365), and whether another fee needs a manager's PIN.
		"delivery_zones": delivery.zones(settings),
		"delivery_fee_approval": int(bool(cint(settings.get("delivery_fee_approval")) and approval.pin_needed())),
		# Consumables the cashier may add to an order of the types ticked on them (D-217, D-224).
		"packaging_addable": packaging.addable(),
		"shift": shift.status() if has_role(CASHIER) else None,
		# Orders wait for an open shift when Resto Settings says so (D-211).
		**dict(zip(("can_order", "no_order_reason"), shift.ordering_allowed())),
		# Above this discount a waiter or cashier needs a manager's PIN (D-204).
		"discount_limit": discount_limit(),
		# The dishes sold out today (D-326), shown faded on the menu, and whether this user marks them.
		"sold_out": sold_out.state(),
		# A prepared ingredient that ran out, for kitchens that work with printers only (D-328).
		"prep_out": sold_out.prep_suggestions(),
		# The screen's header and the order's total (D-214).
		"brand": (frappe.get_cached_value("Company", settings.company, "company_name") if settings.company else "") or "",
		"user_name": frappe.utils.get_fullname(),
		"reservations_today": frappe.db.count("Resto Reservation", {"reservation_date": nowdate(), "status": "Booked"}),
		"tax_added": _tax_added(settings.pos_profile),
		# How the bill adds service and tax, so a bill printed without a connection (D-219) adds them
		# as the server does.
		"bill_rules": _bill_rules(settings),
		# The lock screen (D-216), when Resto Settings turns it on: whether the user has a PIN to open
		# it, and the idle minutes before it locks by itself.
		"screen_lock": cint(settings.get("enable_screen_lock")),
		"has_pin": approval.has_pin(),
		"lock_after_minutes": max(cint(settings.get("lock_after_minutes")), 0) if cint(settings.get("enable_screen_lock")) else 0,
	}


PAID_WAIT_HOURS = 12


def _last_served(order_names):
	"""{order: when its last dish was served}: from its kitchen tickets."""
	if not order_names:
		return {}
	return dict(
		frappe.db.sql(
			"""select resto_order, max(served_at) from `tabResto Kitchen Ticket`
			where resto_order in %s and ticket_type = 'Order' and status = 'Served' group by resto_order""",
			[order_names],
		)
	)


def _set_served_state(o, lines, served, last_served, now):
	"""Served, waiting for payment (D-291): a dine-in order whose every dish (voids left out) was
	served, or one the floor marked so by hand. served_minutes: since then, so the cashier sees
	who has been waiting to pay longest. Worked out on each read, so a dish recalled to the kitchen
	or added takes the table back to occupied by itself."""
	since = None
	if o.order_type == "Dine In":
		if o.served_marked_at:
			since = get_datetime(o.served_marked_at)
		elif lines and served == lines:
			since = get_datetime(last_served) if last_served else now
	o.waiting_payment = int(since is not None)
	o.served_minutes = max(int((now - since).total_seconds() // 60), 0) if since else 0


def _paid_waiting(now):
	"""{table: order} of paid dine-in orders whose table is not freed yet (D-220, D-276, D-294): the
	guests waiting for their food (a dish not served yet; a ready dish is still at the pass) or eating
	it, until the cashier, the host or the waiter frees it, or free_forgotten_tables does after
	PAID_WAIT_HOURS. A table freed at payment never shows here."""
	rows = frappe.db.sql(
		"""select o.name, o.resto_table, o.guests, o.closed_at,
			sum(case when i.kitchen_status in ('Served', 'Void') then 0 else 1 end) as waiting,
			sum(case when i.kitchen_status = 'Ready' then 1 else 0 end) as ready
		from `tabResto Order` o join `tabResto Order Item` i on i.parent = o.name and i.parenttype = 'Resto Order'
		where o.status = 'Paid' and o.order_type = 'Dine In' and ifnull(o.resto_table, '') != ''
			and ifnull(o.table_freed, 0) = 0 and ifnull(o.closed_at, o.opened_at) >= %s
		group by o.name
		order by o.opened_at asc""",
		add_to_date(now, hours=-PAID_WAIT_HOURS),
		as_dict=True,
	)
	return {
		r.resto_table: frappe._dict(
			name=r.name, guests=r.guests, waiting=cint(r.waiting), ready=cint(r.ready), eating=int(not cint(r.waiting))
		)
		for r in rows
	}


@frappe.whitelist(methods=["POST"])
def free_table(order):
	"""The cashier, the host or the waiter frees the table of a paid dine-in order: the guests left
	(D-220, D-276)."""
	require_role(WAITER, CASHIER, HOST)
	status, order_type = frappe.db.get_value("Resto Order", order, ["status", "order_type"]) or (None, None)
	if status != "Paid" or order_type != "Dine In":
		frappe.throw(_("Only the table of a paid dine-in order can be freed here"))
	frappe.db.set_value("Resto Order", order, "table_freed", 1)
	frappe.get_doc("Resto Order", order).add_comment("Info", _("Table freed"))
	publish("order", order=order)


def _free_paid_tables(table, note):
	"""Free the table of the paid dine-in orders still holding it: new guests are seated there."""
	for name in frappe.get_all(
		"Resto Order",
		filters={"resto_table": table, "status": "Paid", "order_type": "Dine In", "table_freed": 0},
		pluck="name",
	):
		frappe.db.set_value("Resto Order", name, "table_freed", 1)
		frappe.get_doc("Resto Order", name).add_comment("Info", note)


def _paid_holding(table):
	"""The paid order still holding the table (not freed, within PAID_WAIT_HOURS), if any."""
	return frappe.db.get_value(
		"Resto Order",
		{
			"resto_table": table,
			"status": "Paid",
			"order_type": "Dine In",
			"table_freed": 0,
			"closed_at": (">=", add_to_date(now_datetime(), hours=-PAID_WAIT_HOURS)),
		},
		"name",
	)


def free_forgotten_tables():
	"""Hourly (D-294): a paid table nobody freed is freed PAID_WAIT_HOURS after its payment, so a
	forgotten one never blocks the floor; the order says it was freed by itself."""
	since = add_to_date(now_datetime(), hours=-PAID_WAIT_HOURS)
	for name in frappe.get_all(
		"Resto Order",
		filters={"status": "Paid", "order_type": "Dine In", "table_freed": 0, "closed_at": ("<", since)},
		pluck="name",
	):
		frappe.db.set_value("Resto Order", name, "table_freed", 1)
		frappe.get_doc("Resto Order", name).add_comment(
			"Info", _("Table freed automatically {0} hours after payment").format(PAID_WAIT_HOURS)
		)


def _bill_rules(settings):
	"""The POS Profile's tax rows and rounding, as billing.build_invoice applies them."""
	profile = frappe.get_cached_doc("POS Profile", settings.pos_profile) if settings.pos_profile else None
	if not profile:
		return None
	template = profile.taxes_and_charges
	taxes = (
		frappe.get_all(
			"Sales Taxes and Charges",
			filters={"parent": template, "parenttype": "Sales Taxes and Charges Template"},
			fields=["description", "charge_type", "rate", "tax_amount", "row_id", "included_in_print_rate", "account_head"],
			order_by="idx asc",
		)
		if template
		else []
	)
	currency = profile.currency or frappe.get_cached_value("Company", profile.company, "default_currency")
	return {
		"taxes": taxes,
		"service_account": settings.service_charge_account,
		"vat_on_service": cint(settings.get("vat_on_service")),
		"disable_rounded_total": cint(profile.get("disable_rounded_total")),
		"smallest_fraction": flt(frappe.get_cached_value("Currency", currency, "smallest_currency_fraction_value")) if currency else 0,
		"currency": currency,
		# Frappe's rounding (System Settings), and whether the bill uses what the device does not work
		# out (item tax templates, a tax per item quantity, tax rounded row by row): then an estimate.
		"rounding_method": frappe.get_system_settings("rounding_method") or "Banker's Rounding",
		"exact": int(
			not any(t.charge_type not in ("Actual", "On Net Total", "On Previous Row Amount", "On Previous Row Total") for t in taxes)
			and not (
				frappe.get_meta("Accounts Settings").has_field("round_row_wise_tax")
				and cint(frappe.db.get_single_value("Accounts Settings", "round_row_wise_tax"))
			)
			and not frappe.db.exists("Item Tax", {"parenttype": ("in", ("Item", "Item Group"))})
		),
	}


def _tax_added(pos_profile):
	"""Whether the bill adds tax on top of the menu prices (a tax template whose rates are not included
	in the price): the order screen then says the total is before tax."""
	template = frappe.db.get_value("POS Profile", pos_profile, "taxes_and_charges") if pos_profile else None
	if not template:
		return 0
	return int(
		not frappe.db.exists(
			"Sales Taxes and Charges",
			{"parent": template, "parenttype": "Sales Taxes and Charges Template", "included_in_print_rate": 1},
		)
	)


@frappe.whitelist()
def get_menu():
	require_role(*STAFF)
	return menu_data()


def menu_data():
	"""The menu as the floor shows it (also the dishes the kitchen can mark sold out, D-326)."""
	settings = get_settings()
	price_list = pricing.base_price_list(settings)
	if not price_list:
		frappe.throw(_("Set a POS Profile or a Selling Price List in Resto Settings first"))

	# The base list's prices, and each order type's own list where it has one (D-298): a dish is on
	# the menu with a price in either; the screen shows the price of the order's type.
	base_prices = pricing.list_prices(price_list)
	type_prices = {t: pricing.list_prices(plist) for t, plist in pricing.lists_by_type(settings).items()}
	prices = dict(base_prices)
	for own in type_prices.values():
		for code, rate in own.items():
			prices.setdefault(code, None)
	# A dish with an open price (D-366) is on the menu with no price too: the cashier types it.
	open_dishes = open_price.dishes(settings)
	for code in open_dishes:
		prices.setdefault(code, None)

	allowed_groups = None
	if settings.menu_item_group:
		lft, rgt = frappe.db.get_value("Item Group", settings.menu_item_group, ["lft", "rgt"])
		allowed_groups = set(
			frappe.get_all("Item Group", filters={"lft": (">=", lft), "rgt": ("<=", rgt)}, pluck="name")
		)

	items = []
	if prices:
		for it in frappe.get_all(
			"Item",
			filters={"name": ("in", list(prices)), "disabled": 0, "is_sales_item": 1, "has_variants": 0},
			fields=["name", "item_name", "item_group", "image"],
			order_by="item_name asc",
		):
			if allowed_groups is not None and it.item_group not in allowed_groups:
				continue
			items.append(
				{
					"item_code": it.name,
					"item_name": it.item_name,
					"item_group": it.item_group,
					"image": it.image,
					"rate": base_prices.get(it.name),
					# The order type's price where it has its own (else the base rate above).
					"rates": {t: own[it.name] for t, own in type_prices.items() if it.name in own},
					"has_modifiers": bool(groups_for_item(it.name, it.item_group)),
					**({"open_price": 1, "open_price_max": open_dishes[it.name]} if it.name in open_dishes else {}),
				}
			)
	# The dishes' barcodes (Item Barcode), so a scanned code finds its dish on the floor.
	barcodes = {}
	if items:
		for b in frappe.get_all(
			"Item Barcode",
			filters={"parenttype": "Item", "parent": ("in", [i["item_code"] for i in items])},
			fields=["parent", "barcode"],
		):
			barcodes.setdefault(b.parent, []).append(b.barcode)
	for i in items:
		i["barcodes"] = barcodes.get(i["item_code"], [])
	groups = sorted({i["item_group"] for i in items})
	# The offers running or to come (D-361): the dish's tag, and its price on the screen at once.
	return {"groups": groups, "items": items, "price_list": price_list, "offers": offers.menu_offers()}


@frappe.whitelist()
def get_modifiers(item_code):
	require_role(*STAFF)
	return groups_for_item(item_code)


@frappe.whitelist()
def get_order(order):
	# Not the kitchen: the order carries its bill (D-242); the kitchen screen has its own calls.
	require_role(*STAFF)
	return _order_view(frappe.get_doc("Resto Order", order))


def _order_view(doc):
	"""The order as the floor screen shows it (also returned by a line change, so the screen needs no
	second call)."""
	data = doc.as_dict()
	data["waiter_name"] = frappe.utils.get_fullname(doc.waiter) if doc.waiter else ""
	data["invoiced_total"] = doc.invoiced_total()
	data["coupon_info"] = coupons.info(doc)
	# Which unsent lines can have their sides changed (Restaurant Settings and the dish's recipe).
	data["sides_enabled"] = int(sides.enabled())
	# Whether each sent line's kitchen ticket is on paper yet, for its status on the floor.
	tickets = list({d.get("ticket") for d in data.get("items") or [] if d.get("ticket")})
	printed = set(frappe.get_all("Resto Kitchen Ticket", filters={"name": ("in", tickets), "printed": 1}, pluck="name")) if tickets else set()
	for d in data.get("items") or []:
		d["has_sides"] = int(bool(data["sides_enabled"] and d.get("kitchen_status") == "Not Sent" and sides.slots(d.get("item_code"))))
		d["extras_text"] = sides.extras_text(d)
		d["can_free_extras"] = int(not cint(d.get("sides_free")) and not _free_extras_problem(doc, d))
		d["printed"] = int(bool(d.get("ticket")) and d.get("ticket") in printed)
	return data


_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def _phone(value):
	"""A phone as one form: Arabic-Indic digits as 0-9, no spaces, dashes or brackets, and an
	Egyptian +20 / 0020 prefix as the leading 0 people dial."""
	text = (value or "").translate(_DIGITS)
	digits = "".join(ch for ch in text if ch.isdigit())
	if not digits:
		return None
	for prefix in ("0020", "20"):
		if (text.strip().startswith("+") or prefix == "0020") and digits.startswith(prefix) and len(digits) == len(prefix) + 10:
			return "0" + digits[len(prefix) :]
	return digits


def _looks_like_phone(text):
	return bool(text) and all(ch.isdigit() or ch in " -+()" for ch in text.translate(_DIGITS))


def customer_match(txt):
	"""(where on `tabCustomer` c, its %(t)s value) for a search: a phone (theirs or a linked
	contact's) of 4 digits or more, or 2 letters or more of the name or delivery address. None when
	too short to search."""
	txt = (txt or "").strip()
	if _looks_like_phone(txt):
		phone = _phone(txt) or ""
		if len(phone) < 4:
			return None
		where = """c.mobile_no like %(t)s or c.name in (
			select dl.link_name from `tabDynamic Link` dl
			join `tabContact Phone` cp on cp.parent = dl.parent and cp.parenttype = 'Contact'
			where dl.parenttype = 'Contact' and dl.link_doctype = 'Customer' and cp.phone like %(t)s)"""
		return where, f"%{phone}%"
	if len(txt) < 2:
		return None
	return "c.name like %(t)s or c.customer_name like %(t)s or c.resto_address like %(t)s", f"%{txt}%"


@frappe.whitelist()
def search_customers(txt=""):
	"""Customers by phone (theirs or a linked contact's: 4 digits or more), or by name or delivery
	address; the latest first."""
	require_role(*STAFF)
	match = customer_match(txt)
	if not match:
		return []
	where, like = match
	return frappe.db.sql(
		f"""select c.name, c.customer_name, c.mobile_no, c.resto_address, c.resto_delivery_zone
		from `tabCustomer` c
		where c.disabled = 0 and ({where})
		order by c.modified desc
		limit 8""",
		{"t": like},
		as_dict=True,
	)


def _customer_by_phone(phone):
	"""The customer with this phone (theirs or a linked contact's), if any."""
	if not phone:
		return None
	found = frappe.db.get_value("Customer", {"mobile_no": phone, "disabled": 0}, "name")
	if found:
		return found
	rows = frappe.db.sql(
		"""select dl.link_name from `tabDynamic Link` dl
		join `tabContact Phone` cp on cp.parent = dl.parent and cp.parenttype = 'Contact'
		join `tabCustomer` c on c.name = dl.link_name and c.disabled = 0
		where dl.parenttype = 'Contact' and dl.link_doctype = 'Customer' and cp.phone = %s limit 1""",
		phone,
	)
	return rows[0][0] if rows else None


def _leaf(doctype, value):
	"""value when it is a leaf of the tree, else the first leaf (a customer needs one)."""
	if value and not frappe.db.get_value(doctype, value, "is_group"):
		return value
	return frappe.db.get_value(doctype, {"is_group": 0}, "name", order_by="lft")


# A phone shorter than this is a typing slip, not a number to keep a customer by.
MIN_PHONE_DIGITS = 7


def _new_customer(name, phone, address=None):
	"""A Customer made from the floor (D-317): by whoever takes the order, with the phone when there is
	one (one customer per phone; it goes on the primary contact ERPNext makes), and the delivery address
	as typed."""
	require_role(*STAFF)
	name = (name or "").strip()
	if not name:
		frappe.throw(_("Enter the customer's name"))
	if phone and len(phone) < MIN_PHONE_DIGITS:
		frappe.throw(
			_("Phone {0} looks incomplete: correct it, or clear it to save the customer without a phone").format(phone)
		)
	selling = frappe.get_cached_doc("Selling Settings")
	doc = frappe.get_doc(
		{
			"doctype": "Customer",
			"customer_name": name,
			"customer_type": "Individual",
			"customer_group": _leaf("Customer Group", selling.customer_group),
			"territory": _leaf("Territory", selling.territory),
			"mobile_no": phone,
			"resto_address": (address or "").strip() or None,
		}
	)
	doc.flags.ignore_permissions = True  # the contact too (ERPNext passes the flag on)
	doc.insert()
	return doc.name


def _customer_details(customer, customer_name, phone, address, new_customer, order_type):
	"""(customer, name, phone, address) of an order.

	A chosen customer fills what was left empty (the address on a delivery only); a phone that is
	another customer's is refused. Without a chosen customer a known phone links its customer, and a
	new customer is saved only with a phone (a name alone stays on the order)."""
	phone = _phone(phone)
	delivery = order_type == "Delivery"
	if customer:
		c = frappe.db.get_value("Customer", customer, ["customer_name", "mobile_no", "resto_address", "disabled"], as_dict=True)
		if not c or c.disabled:
			frappe.throw(_("Customer {0} not found").format(customer))
		owner = _customer_by_phone(phone) if phone else None
		if owner and owner != customer:
			frappe.throw(
				_("Phone {0} is the phone of customer {1}; choose that customer or correct the phone").format(
					phone, frappe.bold(frappe.db.get_value("Customer", owner, "customer_name"))
				)
			)
		customer_name = customer_name or c.customer_name
		phone = phone or _phone(c.mobile_no)
		if delivery and address and not c.resto_address and owner == customer and has_role(CASHIER):
			# The first delivery address typed for this phone is kept for next time.
			frappe.db.set_value("Customer", customer, "resto_address", address.strip(), update_modified=False)
		if delivery:
			address = address or c.resto_address
		return customer, customer_name, phone, address
	if phone:
		known = _customer_by_phone(phone)
		if known:
			c = frappe.db.get_value("Customer", known, ["customer_name", "resto_address"], as_dict=True)
			frappe.msgprint(
				_("Phone {0} is customer {1}'s: the order is theirs").format(phone, frappe.bold(c.customer_name)),
				alert=True,
				indicator="blue",
			)
			return known, customer_name or c.customer_name, phone, (address or c.resto_address) if delivery else address
	if cint(new_customer):
		# Saved as a customer (D-317): a new phone with its name, or a name the cashier chose to save
		# without a phone. A phone alone names nobody.
		if not (customer_name or "").strip():
			frappe.throw(_("Enter the customer's name, or clear the phone"))
		return _new_customer(customer_name, phone, address if delivery else None), customer_name.strip(), phone, address
	return None, customer_name, phone, address


def _customer_row(name):
	return frappe.db.get_value(
		"Customer", name, ["name", "customer_name", "mobile_no", "resto_address", "resto_delivery_zone"], as_dict=True
	)


@frappe.whitelist(methods=["POST"])
def add_customer(customer_name=None, phone=None, address=None):
	"""«+ إضافة عميل جديد» (D-317): the customer made now, to be picked on the order. A phone that is
	already a customer's gives that customer instead (existing=1)."""
	require_role(*STAFF)
	phone = _phone(phone)
	known = _customer_by_phone(phone)
	if known:
		return frappe._dict(_customer_row(known), existing=1)
	return frappe._dict(_customer_row(_new_customer(customer_name, phone, address)), existing=0)


@frappe.whitelist(methods=["POST"])
def register_order_customer(order, customer_name=None, phone=None, address=None):
	"""«تسجيله كعميل» (D-317): the name typed on an order becomes a customer (or the customer its phone
	is already), linked to the order, so its bill is theirs and a rest may stay owed."""
	require_role(*STAFF)
	doc = _get_order(order)
	row = add_customer(customer_name or doc.customer_name, phone or doc.phone, address)
	doc.customer = row.name
	doc.customer_name = row.customer_name
	doc.phone = _phone(row.mobile_no) or doc.phone
	if doc.order_type == "Delivery" and not doc.address:
		doc.address = row.resto_address
	_save(doc)
	return row


# --------------------------------------------------------------------------- orders


@frappe.whitelist(methods=["POST"])
def create_order(
	order_type="Dine In", table=None, guests=1, customer=None, customer_name=None, phone=None, address=None, new_customer=0,
	delivery_zone=None, offline_id=None,
):
	"""offline_id: the device's id of this order while full offline mode is on. Asked again with it, as
	a temporary order when the answer was too slow, the order is this same one (D-370)."""
	require_role(WAITER, CASHIER)
	shift.require_ordering()
	offline_id = offline._ref(offline_id, _("offline id")) if offline_id and offline.full_offline_on() else None
	if offline_id:
		made = offline.claim(offline_id)
		if made:
			return made
	customer, customer_name, phone, address = _customer_details(
		customer, customer_name, phone, address, new_customer, order_type
	)
	order = frappe.new_doc("Resto Order")
	order.update(
		{
			"order_type": order_type,
			"resto_table": table if order_type == "Dine In" else None,
			"guests": cint(guests) or 1,
			"customer": customer,
			"customer_name": customer_name,
			"phone": phone,
			"address": address,
			"delivery_zone": delivery_zone or None,
			"delivery_status": "Pending" if order_type == "Delivery" else None,
		}
	)
	order.flags.ignore_permissions = True
	order.insert()
	if offline_id:
		offline.claimed(offline_id, order.name)
	if order.resto_table:
		# Seated on a table still held by guests who paid: they left (Seat New Guests, D-294).
		_free_paid_tables(order.resto_table, _("Table freed: new guests seated"))
	return order.name


@frappe.whitelist(methods=["POST"])
def update_order_info(
	order, guests=None, customer=None, customer_name=None, phone=None, address=None, notes=None, new_customer=0,
	delivery_zone=None,
):
	require_role(WAITER, CASHIER, HOST)
	doc = _get_order(order)
	if customer or phone or cint(new_customer):
		customer, customer_name, phone, address = _customer_details(
			customer, customer_name, phone, address, new_customer, doc.order_type
		)
		customer = customer or ""  # none found: the order's link is cleared, as asked
	for field, value in (
		("customer", customer),
		("customer_name", customer_name),
		("phone", phone),
		("address", address),
		("notes", notes),
		("delivery_zone", delivery_zone),
	):
		if value is not None:
			doc.set(field, value or None)
	if guests is not None:
		doc.guests = cint(guests) or 1
	return _save(doc).name


def _plain_unsent_line(doc, it, offer=None, percent=0):
	"""An unsent line of the same dish with nothing of its own (modifiers, note, course, hold, changed
	sides or extras), when what is added has nothing either: its quantity goes up instead. With an
	offer running (D-361), only a line with the same offer."""
	if it.get("modifiers") or (it.get("notes") or "").strip() or it.get("course") or cint(it.get("hold")):
		return None
	for d in doc.items:
		if (
			d.item_code == it.get("item_code")
			and d.kitchen_status == "Not Sent"
			and not json.loads(d.modifiers or "[]")
			and not (d.notes or "").strip()
			and not d.course
			and not cint(d.hold)
			and not d.sides
			and not d.get("sides_extras")
			and not d.get("combo")
			and not d.get("open_price_by")
			and not flt(d.billed_qty)
			# An item discount was given for its dishes, not for more (D-271); an offer's is the same for each.
			and offers.same(d, offer, percent)
		):
			return d
	return None


@frappe.whitelist(methods=["POST"])
def add_items(order, items, view=0, op=None, kitchen_printed=0, made_at=None, approver=None, pin=None):
	"""Add dishes; several taps come together in one call (D-210). view: return the order as the
	floor shows it, instead of its name. op: the change's id, so a retry adds nothing (D-213).
	kitchen_printed: these dishes were on a kitchen ticket printed without a connection (D-219): they
	were cooked, so they are recorded even if the shift closed meanwhile. made_at: when they were
	ordered on a device with no connection (D-360), for the offers running then (D-361). approver and
	pin: a manager's, for an open price above the dish's highest one (D-366)."""
	require_role(WAITER, CASHIER)
	doc, done = _get_order_once(order, op)
	if done:
		return _order_view(doc) if cint(view) else doc.name
	items = _loads(items, [])
	if not cint(kitchen_printed):
		shift.require_ordering()
		# A dish sold out today is not taken (D-326); one already cooked from a paper is recorded.
		sold_out.check_items([it.get("item_code") for it in items])
	at = offers.made_at(made_at)
	parts = combos.lines_of(doc, items, at, cooked=cint(kitchen_printed))  # the dishes of a combo (D-364)
	for i, it in enumerate(items):
		qty = flt(it.get("qty") or 1)
		part = parts.get(i)
		price = None if part else open_price.typed(doc, it, approver, pin)  # D-366
		# A combo's dish has its share of the combo's price, and no other offer; an open price none.
		alone = part or price is not None
		offer, percent = (None, 0) if alone else offers.for_line(doc, it.get("item_code"), at)
		same = None if alone else _plain_unsent_line(doc, it, offer, percent)
		if same and offers.same_sets(same.item_code, doc.order_type, same.get("ordered_at"), at):
			# The same dish tapped again: one line with more dishes, not a second line.
			same.qty = flt(same.qty) + qty
			continue
		row = doc.append(
			"items",
			{
				"item_code": it.get("item_code"),
				"qty": qty,
				"notes": it.get("notes"),
				"course": it.get("course") or None,
				"hold": cint(it.get("hold")),
				"modifiers": json.dumps(it.get("modifiers") or []),
				"kitchen_status": "Not Sent",
				"billed_qty": 0,
				"ordered_at": at,
				**(part or {}),
			},
		)
		if price is not None:
			row.flags.resto_rate = price
			row.open_price_by = frappe.session.user
		if offer:
			offers.set_on(row, offer, percent)
	# More dishes: the table is no longer served and waiting to pay (D-291).
	doc.served_marked_at = None
	_reopen_if_billed(doc)
	_save(doc)
	return _order_view(doc) if cint(view) else doc.name


@frappe.whitelist(methods=["POST"])
def update_line(order, line, qty=None, notes=None, course=None, hold=None, view=0, op=None, step=None, kitchen_printed=0):
	"""step: add to the quantity the server has (+1 / -1 from the floor's buttons, D-213), so a change
	made meanwhile on another screen is kept; at zero or below the line goes."""
	require_role(WAITER, CASHIER)
	doc, done = _get_order_once(order, op)
	if done:
		return _order_view(doc) if cint(view) else doc.name
	row = _line(doc, line)
	if row.kitchen_status != "Not Sent":
		frappe.throw(_("{0} was sent to the kitchen; void it and add it again").format(frappe.bold(row.item_name)))
	old_qty = flt(row.qty)
	if step is not None:
		qty = old_qty + flt(step)
		if qty <= 0:
			_remove_row(doc, row)
			_reopen_if_billed(doc)
			_save(doc)
			return _order_view(doc) if cint(view) else doc.name
	if row.get("combo") and qty is not None and flt(qty) != old_qty:
		frappe.throw(_("{0} is part of the combo {1}: add the combo again, or take it off").format(frappe.bold(row.item_name), frappe.bold(row.set_offer)))
	if qty is not None:
		row.qty = flt(qty)
	if flt(row.qty) > old_qty and flt(row.get("line_discount_percentage")) and not (
		row.get("resto_offer") and offers.same(row, *offers.for_line(doc, row.item_code))
	):
		# An item discount was given for those dishes (D-271): more of them take it off, so it is
		# given again (and approved again above the limit) for the new count. Fewer keep it. An
		# offer still running (D-361) is the same for one more dish.
		row.resto_offer = None
		row.line_discount_percentage = 0
		row.line_discount_reason = row.line_discount_by = None
		doc.add_comment("Info", _("Item discount on {0} taken off").format(row.item_name))
	if flt(row.qty) > old_qty and not offers.same_sets(row.item_code, doc.order_type, row.get("ordered_at"), now_datetime()):
		row.ordered_at = now_datetime()  # ordered again after an offer began or ended (D-363)
	if notes is not None:
		row.notes = notes
	if course is not None:
		row.course = course or None
	if hold is not None:
		row.hold = cint(hold)
	if qty is not None and flt(qty) > old_qty and not cint(kitchen_printed):
		shift.require_ordering()  # more dishes is ordering (not when already cooked from a paper, D-219)
		sold_out.check_items([row.item_code])  # none more of a dish sold out today (D-326)
	_reopen_if_billed(doc)
	_save(doc)
	return _order_view(doc) if cint(view) else doc.name


@frappe.whitelist()
def get_sides(order, lines, together=0):
	"""Sides of unsent lines: per dish for one line, in total for several lines (or for one line
	chosen as "several dishes": the total for its whole quantity)."""
	require_role(WAITER, CASHIER)
	if not sides.enabled():
		frappe.throw(_("Changing the sides served is off in Restaurant Settings"))
	doc = _get_order(order)
	lines = _loads(lines, [])
	# Extra portions above the recipe's sides are charged: the screen shows their price.
	charge = sides.charge_extras()
	if len(lines) == 1 and not cint(together):
		(row,) = sides._unsent_rows(doc, lines)
		choice = sides.line_choice(row)
		result = []
		for key, slot in sides.slots(row.item_code).items():
			chosen = choice.get(key, {}).get("items") or {}
			result.append(
				{
					"key": key,
					"label": slot.label,
					"max": slot.max,
					"free": sum(slot.default.values()) if charge and slot.price else 0,
					"single": int(not slot.group and slot.max == 1),
					"shared": bool(choice.get(key, {}).get("set")),
					"options": [
						{
							"item": i,
							"item_name": slot.names.get(i, i),
							"total": flt(chosen.get(i), 6),
							"price": slot.price.get(i, 0) if charge else 0,
							"default": int(i in slot.default),
						}
						for i in slot.portion
					],
				}
			)
		return {"per_dish": 1, "qty": flt(row.qty), "title": f"{row.item_name} × {sides._num(row.qty)}", "slots": result}
	rows = sides._unsent_rows(doc, lines)
	slots_ = sides.combined(doc, lines)
	if charge:
		for c in slots_:
			having = [d for d in rows if c["key"] in sides.slots(d.item_code)]
			prices, defaults = {}, set()
			for d in having:
				for i, p in sides.slots(d.item_code)[c["key"]].price.items():
					prices.setdefault(i, p)
				defaults.update(sides.slots(d.item_code)[c["key"]].default)
			c["free"] = sum(sum(sides.slots(d.item_code)[c["key"]].default.values()) * flt(d.qty) for d in having) if prices else 0
			for o in c["options"]:
				o["price"] = prices.get(o["item"], 0)
				o["default"] = int(o["item"] in defaults)
	return {"per_dish": 0, "title": "، ".join(f"{d.item_name} × {sides._num(d.qty)}" for d in rows), "slots": slots_}


@frappe.whitelist(methods=["POST"])
def set_sides(order, lines, sides_choice, together=0):
	"""sides_choice: {slot key: {item: portions}} of the slots changed, per dish for one line, in
	total for several lines (or together)."""
	require_role(WAITER, CASHIER)
	shift.require_ordering()  # extra portions are charged
	doc = _get_order(order)
	lines = _loads(lines, [])
	choice = _loads(sides_choice, {})
	if not isinstance(lines, list) or not isinstance(choice, dict):
		frappe.throw(_("The sides could not be read"))
	if not choice:
		return doc.name
	if len(lines) == 1 and not cint(together):
		sides.set_for_line(doc, lines[0], choice)
	else:
		sides.set_for_lines(doc, lines, choice)
	_reopen_if_billed(doc)
	return _save(doc).name


@frappe.whitelist(methods=["POST"])
def set_extra_packaging(order, item_code, qty):
	"""One more bag (or none) on a big order (D-217, D-224)."""
	require_role(WAITER, CASHIER)
	doc = _get_order(order)
	packaging.set_extra(doc, item_code, qty)
	return _order_view(_save(doc))


@frappe.whitelist(methods=["POST"])
def set_print_sides(order, print_sides):
	require_role(WAITER, CASHIER)
	doc = _get_order(order)
	doc.print_sides = cint(print_sides)
	return _save(doc).name


def _remove_row(doc, row):
	if row.get("combo"):
		combos.take_off(doc, row)  # the whole combo (D-364)
	else:
		doc.remove(row)


@frappe.whitelist(methods=["POST"])
def remove_line(order, line, view=0, op=None):
	require_role(WAITER, CASHIER)
	doc, done = _get_order_once(order, op)
	if done:
		return _order_view(doc) if cint(view) else doc.name
	row = _line(doc, line)
	if row.kitchen_status != "Not Sent":
		frappe.throw(_("{0} was sent to the kitchen; void it instead").format(frappe.bold(row.item_name)))
	_remove_row(doc, row)
	_reopen_if_billed(doc)
	_save(doc)
	return _order_view(doc) if cint(view) else doc.name


@frappe.whitelist(methods=["POST"])
def send_to_kitchen(order, printed=None, view=0, op=None, printed_at=None, lines=None):
	"""printed: {item: qty} a floor screen printed itself while it had no connection (D-219), sent
	from its outbox once the connection is back. Only those dishes are recorded as sent, at the time
	they were printed (printed_at), and their tickets are not printed again. op: the send's id, so a
	send that reached the server before its answer was lost is not recorded twice (the floor prints
	it on the device then, with the same id). lines: the printed lines the device had from the server,
	matched first."""
	require_role(WAITER, CASHIER)
	if printed is None:
		# What was printed on paper is recorded even if the shift closed meanwhile: it was cooked.
		shift.require_ordering()
	doc, done = _get_order_once(order, op) if op else (_get_order(order), False)
	if cint(doc.staff_meal):
		frappe.throw(_("A staff meal goes to the kitchen with Send and Post"))
	if done:
		if printed is not None:
			# The send had reached the kitchen before the device printed it too: two papers.
			doc.add_comment(
				"Info",
				_("A kitchen ticket was printed on a device after the same send had reached the kitchen: the kitchen may have these dishes on two papers."),
			)
		return _order_view(doc) if cint(view) else []
	if printed is not None:
		data = _loads(printed, {})
		budget = {k: flt(v) for k, v in (data if isinstance(data, dict) else {}).items() if flt(v) > 0}
		names = _loads(lines, []) if lines else []
		tickets = kitchen.send_lines(
			doc, printed=budget, at=_printed_at(doc, printed_at), lines=names if isinstance(names, list) else []
		)
	else:
		tickets = kitchen.send_lines(doc)
	_save(doc)
	if printed is not None:
		_note_printed_here(doc, tickets, _printed_at(doc, printed_at))
	return _order_view(doc) if cint(view) else [t.name for t in tickets]


def _printed_at(order, printed_at):
	"""When a device printed the kitchen ticket, as it said, within the order's life and not later than now."""
	now = now_datetime()
	try:
		at = get_datetime(printed_at) if printed_at else None
	except Exception:
		at = None
	if not at or at > now or (order.opened_at and at < get_datetime(order.opened_at)):
		return now
	return at


def _note_printed_here(order, tickets, printed_at):
	"""What a device printed without a connection, on the order's timeline: what was recorded, and what
	was printed but not found unsent here (taken off or sent meanwhile on another screen): the kitchen
	may have made it, so the cashier checks it."""
	order.add_comment(
		"Info",
		_("Kitchen ticket printed on a device without a connection by {0}: {1}").format(
			frappe.utils.get_fullname(frappe.session.user), ", ".join(tickets and [t.name for t in tickets] or ["-"])
		),
	)
	left = {k: v for k, v in (order.flags.resto_printed_left or {}).items() if v > 1e-9}
	if left:
		names = {k: frappe.get_cached_value("Item", k, "item_name") or k for k in left}
		order.add_comment(
			"Info",
			_("Printed for the kitchen on a device without a connection but not on the order: {0}. Check whether it was made.").format(
				", ".join(f"{v:g} × {names[k]}" for k, v in left.items())
			),
		)
		offline.log_printed_left(order, left, printed_at)


@frappe.whitelist(methods=["POST"])
def fire_course(order, course):
	require_role(WAITER, CASHIER)
	shift.require_ordering()
	doc = _get_order(order)
	if cint(doc.staff_meal):
		frappe.throw(_("A staff meal goes to the kitchen with Send and Post"))
	tickets = kitchen.send_lines(doc, course=course)
	_save(doc)
	return [t.name for t in tickets]


@frappe.whitelist(methods=["POST"])
def void_line(order, line, reason=None, cooked=0, approver=None, pin=None):
	"""Void a line. After it was sent to the kitchen: a manager, or a manager's PIN (D-204).
	cooked: the dish was already made, so its ingredients are booked as waste; otherwise they would
	stay in book stock and show up later as a count loss."""
	require_role(WAITER, CASHIER)
	reason = _reason(reason, _("Enter a reason for the void"))
	doc = _get_order(order)
	row = _line(doc, line)
	was_sent = row.kitchen_status not in ("Not Sent", "Void")
	# A combo's dish not sent yet too (D-364): the others stay at their share of the combo's price.
	if was_sent or (row.get("combo") and row.kitchen_status != "Void"):
		approval.approve(
			"void", f"{doc.name}: {row.qty:g} × {row.item_name}", flt(row.amount), approver, pin, reason.strip()
		)
	if cint(cooked) and was_sent:
		# Its share of a shared side is booked as waste with it: the other dishes keep theirs.
		doc.flags.resto_keep_sets = {e["set"] for e in json.loads(row.sides or "{}").values() if e.get("set")}
	kitchen.void_line(doc, row, reason.strip())
	_reopen_if_billed(doc)
	_save(doc)
	doc.add_comment("Info", _("Voided {0}: {1}").format(row.item_name, reason) if reason else _("Voided {0}").format(row.item_name))
	if cint(cooked) and was_sent:
		_waste_for_void(doc, row, reason.strip())
	return doc.name


def reasons_required():
	"""Resto Settings «Reasons Required for Voids and Cancellations» (D-312), on by default."""
	return bool(cint(get_settings().get("require_reasons")))


def _reason(reason, message):
	reason = (reason or "").strip()
	if not reason and reasons_required():
		frappe.throw(message)
	return reason


def _free_extras_problem(doc, row):
	"""Why a line's extra portions cannot be given free (D-253), or None."""
	if cint(doc.get("staff_meal")):
		return _("A staff meal has no bill")
	if row.get("kitchen_status") == "Void":
		return _("This item is void")
	if flt(row.get("billed_qty")) > 0:
		return _("This item is already billed")
	extras = sides._loads(row.get("sides_extras")) or {}
	if not any(flt(e.get("portions")) > 0 and flt(e.get("price")) for e in extras.values()):
		return _("This item has no charged extra portions")
	if any(e.get("set") for e in extras.values()):
		return _("Extra portions shared by several dishes cannot be given free")
	return None


@frappe.whitelist(methods=["POST"])
def set_extras_free(order, line, free=1, approver=None, pin=None):
	"""Give a line's extra portions free, or charge them again (D-253). The bill shows them at no
	price and the stock is issued as usual. Up to Free Extras Without Approval Up To (per order, at
	the extra price) the cashier gives them; above it, or with no limit set, a manager or a manager's
	PIN. Who gave them and their value stay on the line, the invoice line and the approval log."""
	require_role(CASHIER)
	doc = _get_order(order)
	row = _line(doc, line)
	free = cint(free)
	if cint(row.sides_free) == free:
		return _order_view(doc)
	if free:
		problem = _free_extras_problem(doc, row)
		if problem:
			frappe.throw(problem)
		value = flt(sides.extras_value(row) * flt(row.qty), 2)
		given = sum(flt(d.sides_free_value) * flt(d.qty) for d in doc.items if cint(d.sides_free) and d.kitchen_status != "Void")
		limit = flt(get_settings().free_extras_limit)
		if limit <= 0 or given + value > limit + 0.005:
			by = approval.approve(
				"free_extra", f"{doc.name}: {row.qty:g} × {row.item_name}", value, approver, pin, sides.extras_text(row)
			)
		else:
			by = frappe.session.user
		row.sides_free, row.sides_free_by, row.sides_free_value = 1, by, sides.extras_value(row)
		row.sides_amount = 0
	else:
		if flt(row.billed_qty) > 0:
			frappe.throw(_("This item is already billed"))
		row.sides_free, row.sides_free_by, row.sides_free_value = 0, None, 0
		row.sides_amount = sides.extras_value(row)
	row.flags.resto_free_mark = True
	_reopen_if_billed(doc)
	_save(doc)
	doc.add_comment(
		"Info",
		(_("Extra portions of {0} given free ({1})") if free else _("Extra portions of {0} charged again")).format(
			row.item_name, frappe.utils.fmt_money(flt(row.sides_free_value) * flt(row.qty))
		),
	)
	return _order_view(doc)


def _deducts_stock(item_code):
	"""A stock item, or a dish whose bundle deducts stock (a priced modifier may be neither)."""
	if frappe.get_cached_value("Item", item_code, "is_stock_item"):
		return True
	return bool(frappe.db.get_value("Product Bundle", {"new_item_code": item_code, "disabled": 0}, "name"))


# A voided line as the waste reads it: fresh from the database (the marks of a waste posted a moment ago).
_LINE_FIELDS = ["name", "item_code", "item_name", "qty", "modifiers", "sides", "sides_qty", "sides_extras", "kitchen_status", "void_waste"]


def _order_lines(order):
	return frappe.get_all("Resto Order Item", filters={"parent": order.name, "parenttype": "Resto Order"}, fields=_LINE_FIELDS)


def _slot_part(row, key):
	"""({side item: stock qty} free, {billing item: portions} extra) per dish of one shared choice of a
	line, as its bill deducts them (extra portions of a set are billed apart, as their own item)."""
	entry = (sides._loads(row.get("sides")) or {}).get(key) or {}
	extras = [e for e in (sides._loads(row.get("sides_extras")) or {}).values() if e.get("set") and e.get("set") == entry.get("set")]
	billed = {}
	for option, e in (sides._loads(row.get("sides_extras")) or {}).items():
		if e.get("set") and e.get("set") == entry.get("set"):
			billed[option] = flt(e.get("portions"))
	items = {i: flt(p) - flt(billed.get(i)) for i, p in (entry.get("items") or {}).items()}
	free = sides.qty_per_dish(row.item_code, {key: {**entry, "items": {i: p for i, p in items.items() if p > 1e-9}}})
	extra = {}
	for e in extras:
		if flt(e.get("portions")) > 0 and e.get("item"):
			extra[e["item"]] = extra.get(e["item"], 0) + flt(e["portions"])
	return free, extra


def _mark_share(line, key, flag, value=None):
	"""Set (value) or clear (None) a mark on one shared choice of a line, in the database only."""
	choice = sides._loads(frappe.db.get_value("Resto Order Item", line, "sides", for_update=True)) or {}
	entry = choice.get(key)
	if not isinstance(entry, dict):
		return
	if value is None:
		entry.pop(flag, None)
	else:
		entry[flag] = value
	frappe.db.set_value("Resto Order Item", line, "sides", sides._dumps(choice), update_modified=False)


def _waste_items(order, row, qty):
	"""({item: stock qty}, [(line, slot)]): what the kitchen made for qty dishes of a voided line, as
	billing would deduct it, and the shares of a shared side it takes from other lines.

	A shared side goes with its dish: it is deducted when the dish is billed or wasted, or it went to
	the other dishes of the set when the dish was voided uncooked (they deduct it now: "moved"). When
	an order is cancelled the kitchen had plated each set's total at once ("k"): the first waste of a
	dish of the set takes the shares of all its dishes, every dish of its own line too. Every share a
	waste holds is marked with it ("w"), so no share is wasted twice and cancelling it frees them."""
	out = {}

	def add(item, q):
		if q > 1e-9:
			out[item] = out.get(item, 0) + q

	taken = []
	choice = sides._loads(row.get("sides")) or {}
	if choice:
		# What one dish served, as frozen when it went to the kitchen; its shared choices apart.
		frozen = sides._loads(row.get("sides_qty"))  # "{}": every side of the dish is a billed extra
		free = dict(frozen if frozen is not None else sides.qty_per_dish(row.item_code, choice))
		extra = {}
		for e in (sides._loads(row.get("sides_extras")) or {}).values():
			if flt(e.get("portions")) > 0 and e.get("item"):
				extra[e["item"]] = extra.get(e["item"], 0) + flt(e["portions"])
		together = set()
		for key, set_id in sides.shared_slots(row).items():
			entry = choice[key]
			slot_free, slot_extra = _slot_part(row, key)
			for item, q in slot_free.items():
				free[item] = max(flt(free.get(item)) - q, 0)
			for item, q in slot_extra.items():
				extra[item] = max(flt(extra.get(item)) - q, 0)
			if entry.get("moved") or entry.get("w"):
				continue
			dishes = flt(row.qty) if entry.get("k") else qty
			for item, q in sides._flat(slot_free).items():
				add(item, q * dishes)
			for item, q in slot_extra.items():
				add(item, q * dishes)
			# Marked as in this waste too: cancelling it frees the share, and only it.
			taken.append((row.name, key))
			if entry.get("k"):
				together.add((set_id, key))
		for item, q in sides.dish_components(row.item_code, {k: v for k, v in free.items() if v > 1e-9}).items():
			add(item, q * qty)
		for item, q in extra.items():
			add(item, q * qty)
		for d in _order_lines(order) if together else ():
			# "w" says whose waste a share is in (a dish wasted after its share was taken has none).
			if d.name == row.name or d.kitchen_status != "Void":
				continue
			for key, set_id in sides.shared_slots(d).items():
				entry = sides._loads(d.sides)[key]
				if (set_id, key) not in together or not entry.get("k") or entry.get("moved") or entry.get("w"):
					continue
				slot_free, slot_extra = _slot_part(d, key)
				for item, q in sides._flat(slot_free).items():
					add(item, q * flt(d.qty))
				for item, q in slot_extra.items():
					add(item, q * flt(d.qty))
				taken.append((d.name, key))
	else:
		add(row.item_code, qty)
	for mod in json.loads(row.modifiers or "[]"):
		if flt(mod.get("price")) and mod.get("item") and _deducts_stock(mod["item"]):
			add(mod["item"], qty)
	return out, taken


def _waste_for_void(order, row, reason, qty=None):
	"""Post the waste of a dish voided after cooking (qty dishes of the line, all by default) and link
	it on the line. Returns the Resto Waste, or None when it could not be posted (the void stands)."""
	# A locking read: a second request at the same moment sees the waste the first one posted.
	line = frappe.db.get_value("Resto Order Item", row.name, _LINE_FIELDS, as_dict=True, for_update=True)
	if line.void_waste:
		frappe.msgprint(
			_("Waste {0} is already posted for {1}").format(line.void_waste, frappe.bold(line.item_name)), indicator="orange"
		)
		return None
	qty = flt(line.qty) if qty is None else flt(qty)
	messages = len(frappe.local.message_log or [])
	frappe.db.savepoint("resto_void_waste")
	try:
		items, taken = _waste_items(order, line, qty)
		waste = frappe.get_doc(
			{
				"doctype": "Resto Waste",
				"remarks": _("Voided after cooking on order {0}: {1}").format(order.name, reason),
				"resto_order": order.name,
				"order_item": line.name,
				"items": [{"item_code": k, "qty": v, "reason": "Other", "note": reason} for k, v in items.items()],
			}
		)
		waste.flags.ignore_permissions = True
		waste.insert()
		waste.submit()
		frappe.db.set_value("Resto Order Item", line.name, "void_waste", waste.name, update_modified=False)
		for name, key in taken:
			_mark_share(name, key, "w", waste.name)
		# A form of the order opened before this cannot be saved over the link.
		frappe.db.set_value("Resto Order", order.name, "modified", now_datetime(), update_modified=False)
		order.add_comment("Info", _("Waste {0} posted for the voided {1}").format(waste.name, line.item_name))
		return waste.name
	except Exception:
		frappe.db.rollback(save_point="resto_void_waste")
		# Only this attempt's messages go; a warning about another dish stays.
		if frappe.local.message_log:
			del frappe.local.message_log[messages:]
		frappe.log_error(title=f"Resto void waste for {order.name}")
		frappe.msgprint(
			_("{0} is void, but its waste could not be posted. Try again with Post Waste for Cooked Dishes on the order, or tell the manager.").format(
				frappe.bold(line.item_name)
			),
			indicator="orange",
		)
		return None


def _cooked_qty(value, rows):
	"""{line: dishes cooked} from a list of lines (all their dishes) or {line: qty}."""
	value = _loads(value, []) if value else []
	if isinstance(value, list):
		value = {name: None for name in value}
	if not isinstance(value, dict):
		frappe.throw(_("The cooked dishes could not be read"))
	by_name = {d.name: d for d in rows}
	out = {}
	for name, qty in value.items():
		row = by_name.get(name)
		if not row:
			frappe.throw(_("Only items sent to the kitchen can be marked as cooked"))
		qty = flt(row.qty) if qty is None else flt(qty)
		if qty < 0 or qty > flt(row.qty) + 1e-9:
			frappe.throw(_("{0}: cooked quantity must be between 0 and {1}").format(frappe.bold(row.item_name), flt(row.qty)))
		if qty > 1e-9:
			out[name] = qty
	return out


@frappe.whitelist(methods=["POST"])
def mark_served(order, ticket=None):
	"""The waiter served what is ready on this order: all of it, or one ticket (a line's, from its
	dialog). Also on a paid order (D-277): a dish left ready at the pass, off the kitchen board after
	two hours, is served from the floor, and its table shows the guests eating."""
	require_role(WAITER, CASHIER)
	filters = {"resto_order": order, "status": "Ready", "ticket_type": "Order"}
	if ticket:
		filters["name"] = ticket
	for name in frappe.get_all("Resto Kitchen Ticket", filters=filters, pluck="name"):
		kitchen.set_ticket_status(name, "Served", source="Floor")
	return order


# The floor's kitchen state buttons (D-293): the state each sets on the order's tickets.
FLOOR_STATES = {"Sent": "New", "In Progress": "In Progress", "Ready": "Ready", "Served": "Served"}
TICKET_STEP = {"New": 0, "In Progress": 1, "Ready": 2, "Served": 3}


def _kitchen_state(doc):
	"""The order's state as the floor's buttons show it: its least advanced sent dish; marked served,
	served (resto_floor.js kitchen_state)."""
	if doc.served_marked_at:
		return "Served"
	steps = list(FLOOR_STATES)
	sent = [steps.index(d.kitchen_status) for d in doc.items if d.kitchen_status in FLOOR_STATES]
	return steps[min(sent)] if sent else None


@frappe.whitelist(methods=["POST"])
def set_kitchen_state(order, state, confirm=0, seen=None):
	"""Set where the order's dishes are from the floor (D-293), for a kitchen that runs on printers
	alone and never moves them: at the kitchen, in progress, ready, or served (the table then shows
	served, waiting for payment). Any state at once, no steps between. Every sent ticket of the
	order moves, and its dishes with it; a dish not sent yet stays. A step back (a wrong tap) is
	counted first; confirm moves it anyway. The kitchen screen works as before, and whichever moves
	a ticket last wins. The times set here are flagged and left out of the kitchen times.

	seen: the state the floor showed (D-295). Changed meanwhile (the kitchen screen moved a ticket),
	nothing moves: the answer says the state now and who moved it, and the floor shows it again."""
	require_role(WAITER, CASHIER, HOST)
	if state not in FLOOR_STATES:
		frappe.throw(_("Unknown kitchen state {0}").format(state))
	doc = _get_order(order)
	now_state = _kitchen_state(doc)
	if seen and now_state and seen != now_state and now_state != state:
		last = frappe.get_all(
			"Resto Kitchen Ticket",
			filters={"resto_order": doc.name, "ticket_type": "Order"},
			fields=["moved_from"],
			order_by="modified desc",
			limit=1,
		)
		return {
			"done": 0,
			"changed": now_state,
			"message": kitchen.stale_message(
				_(now_state, context="Resto Kitchen State"), last[0].moved_from if last else None
			),
		}
	target = FLOOR_STATES[state]
	tickets = frappe.get_all(
		"Resto Kitchen Ticket",
		filters={"resto_order": doc.name, "ticket_type": "Order", "status": ("in", list(TICKET_STEP))},
		fields=["name", "status"],
		order_by="creation asc",
	)
	if not tickets:
		frappe.throw(_("Nothing on this order has been sent to the kitchen yet"))
	moving = [t for t in tickets if t.status != target]
	back = sum(1 for t in moving if TICKET_STEP[t.status] > TICKET_STEP[target])
	if back and not cint(confirm):
		return {"done": 0, "back": back}
	for t in moving:
		kitchen.set_ticket_status(t.name, target, floor=True)
	if target == "Served":
		# Served from the floor: waiting for payment from now, even with a dish not sent yet.
		frappe.db.set_value("Resto Order", doc.name, "served_marked_at", now_datetime(), update_modified=False)
	elif doc.served_marked_at:
		frappe.db.set_value("Resto Order", doc.name, "served_marked_at", None, update_modified=False)
	if moving:
		doc.add_comment("Info", _("Kitchen state set from the floor: {0}").format(_(state, context="Resto Kitchen State")))
	publish("order", order=doc.name, table=doc.resto_table)
	unsent = sum(flt(d.qty) for d in doc.active_lines() if d.kitchen_status == "Not Sent")
	return {"done": 1, "moved": len(moving), "unsent": unsent}


@frappe.whitelist(methods=["POST"])
def move_table(order, table):
	require_role(WAITER, CASHIER, HOST)
	doc = _get_order(order)
	if doc.order_type != "Dine In":
		frappe.throw(_("Only dine-in orders have a table"))
	old = doc.resto_table
	doc.resto_table = table
	# Saved offline on a table taken meanwhile (D-360): moved, it is on its new table like any order.
	doc.resto_offline_conflict = 0
	_save(doc)
	frappe.db.sql(
		"""update `tabResto Kitchen Ticket` set resto_table=%s
		where resto_order=%s and status in ('New', 'In Progress', 'Ready')""",
		(table, doc.name),
	)
	doc.add_comment("Info", _("Moved from table {0} to {1}").format(old, table))
	publish("order", order=doc.name, table=old)
	return doc.name


@frappe.whitelist(methods=["POST"])
def merge_orders(target, source):
	"""Move every line of `source` into `target` (kitchen state kept) and close `source`."""
	require_role(WAITER, CASHIER)
	if target == source:
		frappe.throw(_("Choose two different orders"))
	# Lock both orders in name order so two merges of the same pair cannot deadlock.
	first, second = sorted((target, source))
	locked = {first: _get_order(first), second: _get_order(second)}
	tgt, src = locked[target], locked[source]
	if cint(src.staff_meal) or cint(tgt.staff_meal):
		frappe.throw(_("A staff meal cannot be merged with another order"))
	if any(not d.cancelled for d in src.invoices) or any(not d.cancelled for d in tgt.invoices):
		frappe.throw(_("Orders with a paid part cannot be merged"))
	if src.company != tgt.company or src.pos_profile != tgt.pos_profile:
		frappe.throw(_("Orders of different POS Profiles cannot be merged"))
	if flt(src.discount_amount) or src.get("coupon"):
		# The merged order keeps only its own discount; nothing may disappear silently.
		frappe.throw(_("Order {0} has a discount; remove it or give it on this order before merging").format(src.name))

	offset = len(tgt.items)
	frappe.db.sql(
		"""update `tabResto Order Item` set parent=%s, idx=idx+%s
		where parent=%s and parenttype='Resto Order'""",
		(tgt.name, offset, src.name),
	)
	frappe.db.sql(
		"""update `tabResto Kitchen Ticket` set resto_order=%s, resto_table=%s
		where resto_order=%s""",
		(tgt.name, tgt.resto_table, src.name),
	)
	src.reload()
	src.status = "Merged"
	src.merged_into = tgt.name
	src.closed_at = now_datetime()
	src.discount_amount = src.discount_percentage = 0
	_save(src)

	tgt.reload()
	tgt.guests = cint(tgt.guests) + cint(src.guests)
	if cint(src.print_sides):
		tgt.print_sides = 1
	if not src.served_marked_at:
		tgt.served_marked_at = None  # dishes joined that were not marked served (D-291)
	_reopen_if_billed(tgt)
	tgt.flags.resto_set_offers = True  # the offers on the dishes of both together (D-363)
	_save(tgt)
	tgt.add_comment("Info", _("Merged order {0} into this order").format(src.name))
	return tgt.name


@frappe.whitelist(methods=["POST"])
def apply_discount(order, percentage=0, amount=0, reason=None, approver=None, pin=None):
	require_role(WAITER, CASHIER)
	doc = _get_order(order)
	# Above the waiter's or cashier's limit (Resto Settings) a manager's PIN approves it (D-204),
	# checked where the limit is (Resto Order.validate_discount).
	doc.flags.resto_approval = {"approver": approver, "pin": pin} if approver else None
	if doc.get("coupon"):
		frappe.throw(_("The order has the coupon {0}: take it off before giving another discount").format(frappe.bold(doc.coupon)))
	doc.discount_percentage = flt(percentage)
	doc.discount_amount = 0 if flt(percentage) else flt(amount)
	doc.discount_reason = reason
	_reopen_if_billed(doc)
	return _save(doc).name


@frappe.whitelist(methods=["POST"])
def set_coupon(order, code=None):
	"""The coupon of this code on the order (D-367), instead of the one it has; no code takes it off."""
	require_role(WAITER, CASHIER)
	doc = _get_order(order)
	if coupons.code_of(code):
		coupons.put(doc, code)
	elif doc.get("coupon"):
		coupons.take_off(doc)
	_reopen_if_billed(doc)
	return _save(doc).name


@frappe.whitelist(methods=["POST"])
def set_line_discount(order, line, percentage=0, amount=0, reason=None, approver=None, pin=None):
	"""A discount on one line (D-271): a % of the dish's price and its priced options, or an amount
	for the whole line, turned into its %. 100% makes the dish free; its stock is issued all the same.
	Up to the user's discount limit (the same limit as the order's discount) the cashier gives it;
	above it a manager or a manager's PIN. 0 takes it off. The order discount comes on top."""
	require_role(CASHIER)
	doc = _get_order(order)
	if cint(doc.get("staff_meal")):
		frappe.throw(_("A staff meal has no bill"))
	row = _line(doc, line)
	if row.kitchen_status == "Void":
		frappe.throw(_("This item is void"))
	if flt(row.billed_qty) > 0:
		frappe.throw(_("This item is already billed"))
	if row.get("combo"):
		frappe.throw(_("{0} is part of the combo {1}: give the discount on the order").format(frappe.bold(row.item_name), frappe.bold(row.set_offer)))
	full = flt(row.qty) * (flt(row.rate) + flt(row.modifiers_amount))
	if full <= 0:
		frappe.throw(_("This item has no price to discount"))
	percent = flt(percentage) or (flt(amount) / full * 100 if flt(amount) else 0)
	if percent < 0 or percent > 100 + 1e-9:
		frappe.throw(_("Discount % must be between 0 and 100"))
	percent = min(flt(percent, 6), 100)
	reason = (reason or "").strip()
	by = None
	# An offer on the line (D-361) is not the cashier's: only what is given above it counts.
	base = flt(row.get("line_discount_percentage")) if row.get("resto_offer") else 0
	if percent:  # with or without a reason (D-274)
		value = flt(full * max(percent - base, 0) / 100, 2)
		allowed = flt(full * discount_limit() / 100, 2)
		if percent > flt(row.get("line_discount_percentage")) + 1e-9 and value > allowed + 0.005:
			by = approval.approve("item_discount", f"{doc.name}: {sides._num(row.qty)} × {row.item_name}", value, approver, pin, reason)
		elif percent > flt(row.get("line_discount_percentage")) + 1e-9:
			by = frappe.session.user
		else:
			by = row.get("line_discount_by") or frappe.session.user  # smaller than before: no new approval
	row.line_discount_percentage = percent
	row.line_discount_reason = reason if percent else None
	row.line_discount_by = by
	row.resto_offer = None  # given by hand: it replaces the offer (D-361)
	_reopen_if_billed(doc)
	_save(doc)
	if not percent:
		note = _("Item discount on {0} taken off").format(row.item_name)
	elif reason:
		note = _("Item discount on {0}: {1}% ({2})").format(row.item_name, flt(percent, 2), reason)
	else:
		note = _("Item discount on {0}: {1}%").format(row.item_name, flt(percent, 2))
	doc.add_comment("Info", note)
	return _order_view(doc)


@frappe.whitelist(methods=["POST"])
def set_service_charge(order, percent):
	require_role(MANAGER)
	doc = _get_order(order)
	doc.service_charge_percent = flt(percent)
	_reopen_if_billed(doc)
	return _save(doc).name


@frappe.whitelist(methods=["POST"])
def set_delivery(order, delivery_status=None, driver=None, delivery_fee=None, delivery_zone=None, approver=None, pin=None):
	"""delivery_zone: the order's area, which brings its fee; delivery_fee: the fee typed, kept even
	when the area changed with it (D-365). approver and pin: a manager's, where a fee needs one."""
	require_role(CASHIER)
	doc = _get_order(order, statuses=None)
	if doc.order_type != "Delivery":
		frappe.throw(_("This is not a delivery order"))
	if delivery_status is not None:
		doc.delivery_status = delivery_status
	if driver is not None:
		doc.driver = driver or None
	if delivery_zone is not None:
		doc.delivery_zone = delivery_zone or None
	if delivery_fee not in (None, ""):
		doc.delivery_fee = flt(delivery_fee)
		doc.flags.resto_fee_typed = True
	doc.flags.resto_approval = {"approver": approver, "pin": pin} if approver else None
	doc.flags.resto_allow_closed = True
	return _save(doc).name


# The cashier or the kitchen may post waste for a dish voided after sending (a cancelled order too) this
# long after its void ticket; a manager any time.
COOKED_WASTE_HOURS = 12


@frappe.whitelist(methods=["POST"])
def cancel_order(order, reason=None, cooked=None, approver=None, pin=None):
	"""Cancel an order. With sent items this needs a manager (or a manager's PIN, D-204) and the
	kitchen gets void tickets.

	cooked: the sent lines the kitchen already made (JSON list of line names, or {line: dishes}): their
	ingredients are posted as waste, as for a void after cooking; the others stay in stock."""
	require_role(WAITER, CASHIER)
	reason = _reason(reason, _("Enter a reason"))
	doc = _get_order(order)
	if any(not d.cancelled for d in doc.invoices):
		frappe.throw(_("Part of this order is paid; it cannot be cancelled"))
	sent = [d for d in doc.items if d.kitchen_status not in ("Not Sent", "Void")]
	if sent:
		approval.approve("cancel", doc.name, sum(flt(d.amount) for d in sent), approver, pin, reason)
	cooked = _cooked_qty(cooked, sent)
	# The lines whose shared sides the kitchen plated together (a held line's share went on the ticket).
	together = [d for d in doc.items if d.kitchen_status != "Void" and sides.shared_slots(d)]
	kitchen.void_lines(doc, sent, reason)
	for d in doc.items:
		if d.kitchen_status == "Not Sent":
			d.kitchen_status = "Void"
			d.void_reason = reason
			d.voided_by = frappe.session.user
	doc.status = "Cancelled"
	doc.cancel_reason = reason
	# Nothing is left to discount (a fixed discount would be more than the zero total).
	doc.discount_amount = doc.discount_percentage = 0
	doc.closed_at = now_datetime()
	_save(doc)
	if doc.reservation:
		frappe.db.set_value("Resto Reservation", doc.reservation, "status", "Cancelled")
	if sent:
		for d in together:
			for key in sides.shared_slots(d):
				_mark_share(d.name, key, "k", 1)
	for d in sent:
		if d.name in cooked:
			_waste_for_void(doc, d, reason, cooked[d.name])
	return doc.name


def _quick_state(lines, unsent, billed):
	"""«empty»: nothing on it; «unsent»: nothing reached the kitchen or a bill; «open»: the order is
	opened to cancel it, where the cooked dishes are asked about (D-320)."""
	if billed:
		return "open"
	if not lines:
		return "empty"
	return "unsent" if unsent == lines else "open"


def _order_quick_state(doc):
	live = [d for d in doc.items if d.kitchen_status != "Void"]
	return _quick_state(
		len(live), sum(1 for d in live if d.kitchen_status == "Not Sent"), any(not d.cancelled for d in doc.invoices)
	)


@frappe.whitelist()
def quick_cancel_data(order):
	"""What the card's «Cancel Order» confirms: the dishes, and whether a reason is asked."""
	require_role(WAITER, CASHIER)
	doc = frappe.get_doc("Resto Order", order)
	return {
		"state": _order_quick_state(doc),
		"items": [{"item_name": d.item_name, "qty": flt(d.qty)} for d in doc.items if d.kitchen_status != "Void"],
		"reasons_required": int(reasons_required()),
	}


@frappe.whitelist(methods=["POST"])
def quick_cancel(order, reason=None):
	"""Cancel from the floor card (D-320), as from inside the order (cancel_order, logged the same way):
	an empty order with no reason; an order whose dishes were never sent with the reason the settings
	ask for. One sent to the kitchen or billed is opened to cancel it."""
	require_role(WAITER, CASHIER)
	doc = _get_order(order)
	state = _order_quick_state(doc)
	if state == "open":
		frappe.throw(_("Dishes of this order were sent to the kitchen or billed: open the order to cancel it"))
	if state == "empty":
		reason = (reason or "").strip() or _("Empty order")
	return cancel_order(order, reason=reason)


@frappe.whitelist(methods=["POST"])
def post_cooked_waste(order, lines):
	"""Waste for dishes the kitchen made that were voided after sending without it (the order cancelled
	without ticking them, or a void answered "not cooked"), from the order (cashier, manager) or the void
	ticket on the kitchen screen. Each line once. The cashier and the kitchen: within COOKED_WASTE_HOURS
	of its void ticket; a manager any time."""
	require_role(CASHIER, KITCHEN)
	doc = frappe.get_doc("Resto Order", order, for_update=True)
	asked = _loads(lines, []) if lines else []
	names = set(asked if isinstance(asked, list) else asked if isinstance(asked, dict) else [])
	if not names:
		frappe.throw(_("Choose the dishes that were cooked"))
	manager = has_role()
	rows = [d for d in doc.items if d.name in names]
	if len(rows) != len(names):
		frappe.throw(_("Some of these dishes are not on order {0}").format(doc.name))
	cooked = _cooked_qty(asked, rows)
	since = add_to_date(now_datetime(), hours=-COOKED_WASTE_HOURS)
	for d in rows:
		if not (d.ticket and d.kitchen_status == "Void"):
			frappe.throw(_("{0} was not voided after it was sent to the kitchen").format(frappe.bold(d.item_name)))
		# A locking read: a second press at the same moment sees the waste the first one posted.
		posted = frappe.db.get_value("Resto Order Item", d.name, "void_waste", for_update=True)
		if posted:
			frappe.throw(_("Waste {0} is already posted for {1}").format(posted, frappe.bold(d.item_name)))
		if not manager:
			voided_at = kitchen.void_sent_at(d.name)
			if not voided_at or get_datetime(voided_at) < since:
				frappe.throw(
					_("{0} was voided more than {1} hours ago: ask a manager").format(frappe.bold(d.item_name), COOKED_WASTE_HOURS)
				)
	posted = {}
	for d in rows:
		if d.name in cooked:
			posted[d.name] = _waste_for_void(doc, d, d.void_reason or doc.cancel_reason or "", cooked[d.name])
	publish("order", order=doc.name)
	publish("ticket", order=doc.name)
	return posted


# --------------------------------------------------------------------------- bill


@frappe.whitelist()
def get_bill(order, lines=None, customer=None):
	"""customer: the bill's customer chosen on the payment card (D-322); none: the order's on its first
	bill, the walk-in customer after it."""
	require_role(WAITER, CASHIER)
	doc = frappe.get_doc("Resto Order", order)
	bill = billing.bill_preview(doc, _loads(lines), customer or None)
	# Money a device took for this order with no connection and that is not billed yet (D-377).
	bill["offline_paid"] = offline.paid_waiting(doc.name)
	return bill


@frappe.whitelist(methods=["POST"])
def request_bill(order):
	"""Freeze the bill for printing; the table shows 'bill requested'."""
	require_role(WAITER, CASHIER)
	shift.require_ordering()
	doc = _get_order(order)
	unsent = [d.item_name for d in doc.active_lines() if d.kitchen_status == "Not Sent"]
	if unsent:
		frappe.throw(_("Send these items to the kitchen or remove them first: {0}").format(", ".join(unsent)))
	preview = billing.bill_preview(doc)
	doc.status = "Bill Requested"
	doc.bill_requested_at = now_datetime()
	doc.bill_service_amount = preview["service"]
	doc.bill_tax_amount = preview["tax_total"]
	doc.bill_grand_total = preview["payable"]
	doc.bill_details = json.dumps(preview, default=str, ensure_ascii=False)
	_save(doc)
	# The bill prints on the cashier printer, or the screen that asked for it prints its pages
	# (all its copies, each with its label), or it is not printed (Resto Settings).
	mode = printing.bill_mode()
	preview["on_printer"] = printing.queue_bill(doc.name) if mode == "server" else False
	preview["pages"] = []
	if mode == "browser":
		messages = len(frappe.local.message_log or [])
		try:
			preview["pages"] = printing.bill_pages(doc.name)
		except Exception:
			# The waiter sees the short red notice, not the template error.
			if frappe.local.message_log:
				del frappe.local.message_log[messages:]
			# A broken bill format must not stop the bill: it is requested, and printed once fixed.
			frappe.log_error(title=_("Bill {0} was not printed").format(doc.name))
			preview["print_error"] = 1
	return preview


@frappe.whitelist(methods=["POST"])
def settle(
	order, payments, lines=None, expected=None, request_id=None, on_account=0, approver=None, pin=None, free_table=0, customer=None,
	points=0,
):
	"""free_table: «Pay and Free the Table» (D-294): the payment that closes a dine-in order frees its
	table too; without it the table stays taken, paid, until it is freed. customer: the bill's customer
	(D-322), as get_bill showed it. points: their loyalty points used on it (D-371)."""
	customer = customer or None
	require_role(CASHIER)
	# A retried click after the last payment closed the order gets the same invoice back.
	doc = _get_order(order, statuses=None if request_id else ACTIVE)
	if doc.status not in ACTIVE:
		return _settle_result(doc, billing.settle(doc, _loads(payments, []), request_id=request_id))
	if cint(on_account) and expected not in (None, ""):
		# Refused before anything goes to the kitchen; the amount left owed is the one approved.
		used = loyalty.value_of(doc, billing.registered_customer(doc, customer), points)
		owed = max(flt(expected) - used - billing._sent_total(_loads(payments, [])), 0)
		billing.check_on_account(doc, approver, pin, owed, customer)
	if doc.order_type != "Dine In" and any(d.kitchen_status == "Not Sent" for d in doc.active_lines()):
		# Takeaway and delivery can be paid first; the kitchen still gets the order.
		# Held dishes too, in the same send (one send of the order: no "Addition" on them).
		for d in doc.items:
			if d.kitchen_status == "Not Sent" and d.hold:
				d.hold = 0
		kitchen.send_lines(doc)
		_save(doc)
		doc = _get_order(order)
	doc.flags.resto_free_table = cint(free_table)
	si = billing.settle(
		doc,
		_loads(payments, []),
		_loads(lines),
		expected=None if expected in (None, "") else flt(expected),
		request_id=request_id,
		on_account=on_account,
		approver=approver,
		pin=pin,
		customer=customer,
		points=points,
	)
	result = _settle_result(doc, si)
	if result["status"] == "Paid":
		offline.payment_billed(doc.name, si.name)
	return result


def _settle_result(doc, si):
	return {
		"sales_invoice": si.name,
		"grand_total": si.grand_total,
		"rounded_total": si.rounded_total,
		"paid_amount": si.paid_amount,
		"change_amount": si.change_amount,
		"outstanding_amount": si.outstanding_amount,
		"loyalty": loyalty.of_bill(si),
		"status": frappe.db.get_value("Resto Order", doc.name, "status"),
		"print_format": frappe.db.get_value("POS Profile", doc.pos_profile, "print_format"),
		"receipt_on_printer": printing.receipt_on_printer(),
		# server / auto / button / none (printing.receipt_mode); auto prints it unless printed before
		# (a retried payment returns the invoice already paid).
		"receipt_mode": printing.receipt_mode(),
		# Read from the document: a payment never fails on a custom column a broken migrate left out.
		"receipt_printed": cint(si.get("resto_receipt_printed")),
	}


# --------------------------------------------------------------------------- reservations


@frappe.whitelist(methods=["POST"])
def seat_reservation(reservation, table=None):
	require_role(HOST, WAITER)
	shift.require_ordering()
	res = frappe.get_doc("Resto Reservation", reservation, for_update=True)
	if res.status != "Booked":
		frappe.throw(_("Reservation {0} is {1}").format(res.name, _(res.status, context="Resto")))
	table = table or res.resto_table
	if not table:
		frappe.throw(_("Choose a table"))
	held = _paid_holding(table)
	if held:
		# Guests who paid are still at the table (D-294): it is freed first, or another table chosen.
		frappe.throw(_("Table {0} is still taken by the paid order {1}: free it first, or choose another table").format(table, held))
	order = frappe.new_doc("Resto Order")
	order.update(
		{
			"order_type": "Dine In",
			"resto_table": table,
			"guests": res.guests,
			"customer": res.customer,
			"customer_name": res.customer_name,
			"phone": res.phone,
		}
	)
	order.flags.ignore_permissions = True
	order.insert()
	order.reservation = res.name
	_save(order)
	res.status = "Seated"
	res.resto_table = table
	res.resto_order = order.name
	res.flags.ignore_permissions = True
	res.save()
	return order.name
