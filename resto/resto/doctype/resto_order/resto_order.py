import json

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt, now_datetime

from resto.resto import coupons, delivery, open_price, pricing, set_offers, sides
from resto.resto.utils import CASHIER, MANAGER, WAITER, get_settings, has_role

ACTIVE = ("Open", "Bill Requested")
# Posted: a staff meal taken from stock at cost, with no bill (D-231).
CLOSED = ("Paid", "Posted", "Cancelled", "Merged")
NOT_SENT = "Not Sent"
VOID = "Void"
# Fields of a line that cannot change once it went to the kitchen (void and re-add instead).
LOCKED_LINE_FIELDS = ("item_code", "qty", "rate", "modifiers_amount", "modifiers", "sides", "sides_amount")
SERVER_HEADER_FIELDS = (
	"usual_delivery_fee",
	"delivery_fee_by",
	"coupon",
	"status",
	"opened_at",
	"closed_at",
	"bill_service_amount",
	"bill_tax_amount",
	"bill_grand_total",
	"bill_requested_at",
	"bill_details",
	"merged_into",
	"cancel_reason",
	"reservation",
	"company",
	"pos_profile",
	"rebill",
	"order_no",
	# The cashier's extra packaging: only through set_extra_packaging (D-224)
	"extra_packaging",
	"send_rounds",
	"table_freed",
	"paid_before_served",
	# A staff meal (D-231): made and posted only through resto.resto.staff_meal.
	"staff_meal",
	"staff_stock_entry",
	"staff_cost",
	"resto_shift",
	# Saved from a device with no connection (D-360): only through resto.resto.offline.
	"offline_no",
	"resto_offline_id",
	"resto_offline_conflict",
)
# Changes that make a printed bill wrong.
BILL_FIELDS = ("discount_amount", "service_charge_percent", "delivery_fee", "customer", "net_total")
BILL_LINE_FIELDS = ("qty", "rate", "modifiers_amount", "sides_amount", "kitchen_status", "billed_qty", "line_discount_percentage", "set_offer_amount")
SERVER_LINE_FIELDS = ("kitchen_status", "station", "ticket", "sent_at", "billed_qty", "void_reason", "voided_by", "sides", "sides_text", "sides_qty", "sides_extras", "sides_amount", "void_waste", "sides_free", "sides_free_by", "sides_free_value", "line_discount_percentage", "line_discount_amount", "line_discount_reason", "line_discount_by", "resto_offer", "set_offer", "set_offer_units", "set_offer_amount", "combo", "ordered_at", "open_price_by")


class RestoOrder(Document):
	def before_insert(self):
		self.status = "Open"
		self.opened_at = now_datetime()
		if self.flags.resto_offline_opened_at:
			# Made on a device with no connection (D-360): opened when the device opened it.
			self.opened_at = self.flags.resto_offline_opened_at
		settings = get_settings()
		if not self.flags.resto_api:
			# A new order made outside Resto's API starts clean: no bill, no invoices, the
			# settings' company, POS Profile and service charge.
			for field in SERVER_HEADER_FIELDS:
				if field not in ("status", "opened_at"):
					self.set(field, None)
			self.set("invoices", [])
			self.set("staff_items", [])
			if not has_role():
				self.service_charge_percent = None
		if not self.company:
			self.company = settings.company
		if not self.pos_profile:
			self.pos_profile = settings.pos_profile
		if not self.service_charge_percent:
			self.service_charge_percent = default_service_percent(settings, self.order_type)
		if cint(self.staff_meal):
			# Never billed: no service charge, delivery fee or packaging (D-231).
			self.service_charge_percent = 0
		if not self.waiter:
			self.waiter = frappe.session.user
		# Its number in the business day (D-221), the big number on every paper of the order.
		from resto.resto.kitchen import daily_order_no

		self.order_no = daily_order_no(self.opened_at)

	def validate(self):
		self.before_doc = self.get_doc_before_save() if not self.is_new() else None
		self.validate_closed()
		if self.before_doc and not self.flags.resto_api:
			for field in SERVER_HEADER_FIELDS:
				self.set(field, self.before_doc.get(field))
			# Invoices are written only by billing, a staff meal's free ingredients only by its API.
			self.set("invoices", [d.as_dict() for d in self.before_doc.invoices])
			self.set("staff_items", [d.as_dict() for d in self.before_doc.staff_items])
		if cint(self.staff_meal) and not has_role(CASHIER) and not self.flags.resto_allow_closed:
			# A waiter or the kitchen cannot make or change a staff meal (D-231).
			frappe.throw(_("Only a cashier or a manager makes a staff meal"), frappe.PermissionError)
		self.set_price_list()
		self.validate_order_type()
		self.validate_table()
		self.validate_lines()
		self.check_ordering()
		# The offers on a number of dishes together (D-363), when the dishes changed.
		set_offers.apply(self, dish_price)
		self.calculate_totals()
		self.validate_discount()
		if (
			self.before_doc
			and flt(self.before_doc.service_charge_percent) != flt(self.service_charge_percent)
			and not has_role()
		):
			frappe.throw(_("Only a Resto Manager can change the service charge"), frappe.PermissionError)
		self.reopen_changed_bill()
		self.close_when_all_billed()
		self.set_title()

	def reopen_changed_bill(self):
		"""A printed bill is only valid while nothing on it changes: any change sends the order back
		to Open, whatever screen or API made the change (a partial payment included)."""
		before = self.before_doc
		if not before or before.status != "Bill Requested" or self.status != "Bill Requested":
			return
		changed = any(flt(before.get(f)) != flt(self.get(f)) if f != "customer" else before.get(f) != self.get(f) for f in BILL_FIELDS)
		old_lines = {d.name: tuple(_norm(d.get(f)) for f in BILL_LINE_FIELDS) for d in before.items}
		new_lines = {d.name: tuple(_norm(d.get(f)) for f in BILL_LINE_FIELDS) for d in self.items}
		if changed or old_lines != new_lines:
			self.status = "Open"
			self.bill_requested_at = None
			self.bill_details = None
			self.bill_service_amount = self.bill_tax_amount = self.bill_grand_total = 0

	def close_kitchen_tickets(self):
		"""Paid: food waiting at the pass was served. Cancelled: nothing is left to cook."""
		if self.status == "Paid":
			ready = frappe.get_all("Resto Kitchen Ticket", filters={"resto_order": self.name, "status": "Ready"}, pluck="name")
			frappe.db.sql(
				"""update `tabResto Kitchen Ticket` set status = 'Served', served_at = %s
				where resto_order = %s and status = 'Ready'""",
				(now_datetime(), self.name),
			)
			if ready:
				# Their dishes too (D-276): served, so the table shows the guests eating.
				frappe.db.sql(
					"""update `tabResto Order Item` i join `tabResto Kitchen Ticket Item` k on k.order_item = i.name
					set i.kitchen_status = 'Served'
					where k.parent in %s and i.kitchen_status = 'Ready'""",
					(ready,),
				)
		elif self.status == "Cancelled":
			frappe.db.sql(
				"""update `tabResto Kitchen Ticket` set status = 'Cancelled'
				where resto_order = %s and ticket_type = 'Order' and status in ('New', 'In Progress', 'Ready')""",
				self.name,
			)

	def mark_paid_before_served(self):
		"""Paid now: a dine-in order with a dish not served yet keeps its table, the guests waiting for
		their food or eating it, until it is freed (D-276). Paid after every dish was served: the guests
		are leaving, so the table frees at once."""
		self.paid_before_served = cint(
			self.order_type == "Dine In" and any(d.kitchen_status not in ("Served", "Void") for d in self.items)
		)
		self.free_table_when_paid()

	def free_table_when_paid(self):
		"""A paid dine-in table stays taken until it is freed (D-294): the guests may still be waiting
		for a dish, and with a kitchen on printers alone «served» is not known. It is freed at once
		when the cashier pays with «Pay and Free the Table», or, when Resto Settings frees tables
		after payment, when every dish was served (the rule before D-294)."""
		if self.order_type != "Dine In" or not self.resto_table:
			return
		if self.flags.resto_free_table or (
			cint(get_settings().get("auto_free_table_after_payment")) and not cint(self.paid_before_served)
		):
			self.table_freed = 1

	def close_when_all_billed(self):
		"""Part of the order was paid and the rest was voided or removed: nothing is left to bill."""
		if self.status in ACTIVE and any(not d.cancelled for d in self.invoices) and not self.unbilled_lines():
			self.status = "Paid"
			self.closed_at = self.closed_at or now_datetime()
			self.rebill = 0
			self.mark_paid_before_served()

	# ------------------------------------------------------------------ checks

	def validate_closed(self):
		if self.before_doc and self.before_doc.status in CLOSED and not self.flags.resto_allow_closed:
			frappe.throw(_("Order {0} is {1} and cannot be changed").format(self.name, _(self.before_doc.status, context="Resto")))

	def set_price_list(self):
		"""The order's list follows its type (D-298): the type's own list in Resto Settings, else the
		base list (Resto Settings, else the POS Profile's). A dish missing from the type's list is
		priced from the base list (flags.resto_base_price_list)."""
		settings = get_settings()
		if self.pos_profile:
			profile_company, price_list = frappe.db.get_value(
				"POS Profile", self.pos_profile, ["company", "selling_price_list"]
			)
			if profile_company != self.company:
				frappe.throw(
					_("POS Profile {0} does not belong to company {1}").format(
						frappe.bold(self.pos_profile), frappe.bold(self.company)
					)
				)
			base = settings.selling_price_list or price_list
		else:
			base = settings.selling_price_list
		own = pricing.type_price_list(self.order_type, settings)
		if own or base or not self.price_list:
			self.price_list = own or base
		self.flags.resto_base_price_list = base or self.price_list
		if not self.price_list:
			frappe.throw(_("Set a POS Profile or a Selling Price List in Resto Settings first"))

	def reprice_offer(self, row):
		"""The order's type changed (its prices with it): an offer on a line is worked out again for
		the new type and price (D-361)."""
		if not row.get("resto_offer") or flt(row.billed_qty):
			return
		from resto.resto import offers

		offers.set_on(row, *offers.for_line(self, row.item_code))

	def line_rate(self, item_code):
		# A staff meal is at cost: a dish with an open price needs none on the list for it (D-366).
		free = cint(self.get("staff_meal")) and open_price.is_open(item_code)
		return pricing.order_rate(item_code, self.price_list, self.flags.resto_base_price_list, throw=not free)

	def validate_order_type(self):
		if (
			self.before_doc
			and self.before_doc.order_type != self.order_type
			and any(not cint(d.cancelled) for d in self.invoices)
		):
			# Packaging and consumables follow the order's type (D-224): a part already billed keeps it.
			frappe.throw(_("Part of this order is billed: its order type cannot change any more"))
		if self.order_type == "Dine In":
			if not self.resto_table:
				frappe.throw(_("Choose a table for a dine-in order"))
			if cint(self.guests) < 1:
				self.guests = 1
		else:
			self.resto_table = None
			self.hall = None
		delivery.check(self)  # the area, its fee, and a fee changed from it (D-365)
		if self.order_type == "Delivery" and flt(self.delivery_fee) and not get_settings().delivery_fee_item:
			frappe.throw(_("Set the Delivery Fee Item in Resto Settings first"))

	def validate_table(self):
		if (
			not self.resto_table
			or self.status not in ACTIVE
			or self.flags.resto_allow_closed
			or cint(self.rebill)
			or cint(self.get("resto_offline_conflict"))
			or self.flags.resto_offline_conflict
		):
			# An order re-opened by a cancelled invoice (rebill) keeps its table even if the table
			# has a new guest by now; it is listed apart on the floor.
			return
		if not cint(frappe.db.get_value("Resto Table", self.resto_table, "is_active")):
			frappe.throw(_("Table {0} is not active").format(frappe.bold(self.resto_table)))
		# Two waiters opening the same table at once: the second one waits here, then sees the first.
		frappe.db.sql("select name from `tabResto Table` where name = %s for update", self.resto_table)
		other = frappe.db.get_value(
			"Resto Order",
			{"resto_table": self.resto_table, "status": ("in", ACTIVE), "name": ("!=", self.name), "rebill": 0},
			"name",
			for_update=True,  # a locking read sees the order the other waiter just committed
		)
		if other:
			frappe.throw(
				_("Table {0} already has the open order {1}").format(frappe.bold(self.resto_table), other)
			)

	def check_ordering(self):
		"""Started, or a dish added or raised, from the form or the REST API: an open shift is needed
		as on the floor (D-211). Resto's own API checks it itself, where it applies; an order made on a
		device with no connection is saved even if the shift was closed meanwhile (D-360, D-381)."""
		if self.flags.resto_api or self.flags.resto_offline_opened_at:
			return
		old = {d.name: (flt(d.qty), d.item_code) for d in self.before_doc.items} if self.before_doc else {}
		if self.is_new() or any(
			d.name not in old or flt(d.qty) > old[d.name][0] or d.item_code != old[d.name][1] for d in self.items
		):
			from resto.resto import shift

			shift.require_ordering()

	def validate_lines(self):
		sides.clear_cache()
		old_rows = {d.name: d for d in self.before_doc.items} if self.before_doc else {}
		# The order type changed (D-298): every line takes the new type's price, sent or not. Nothing
		# is billed yet (validate_order_type), and the kitchen does not see prices.
		reprice = bool(self.before_doc and self.before_doc.order_type != self.order_type)
		current = {d.name for d in self.items if d.name}

		for name, old in old_rows.items():
			if old.kitchen_status != NOT_SENT and name not in current:
				frappe.throw(
					_("Item {0} was sent to the kitchen and cannot be removed; void it instead").format(
						frappe.bold(old.item_name or old.item_code)
					)
				)
			if flt(old.billed_qty) and name not in current:
				frappe.throw(_("Item {0} is already billed").format(frappe.bold(old.item_name)))

		for row in self.items:
			old = old_rows.get(row.name)
			if not self.flags.resto_api:
				# Kitchen and billing state is only changed by Resto's own server code.
				for field in SERVER_LINE_FIELDS:
					row.set(field, old.get(field) if old else None)
				if not old:
					row.kitchen_status = NOT_SENT
					row.billed_qty = 0
			if not old and not row.get("ordered_at"):
				row.ordered_at = now_datetime()  # for the offers running then (D-363)
			if old and old.kitchen_status != NOT_SENT:
				for field in LOCKED_LINE_FIELDS:
					if field == "sides_amount" and self.flags.resto_api and row.flags.resto_free_mark:
						continue  # marked free or charged again by floor.set_extras_free (D-253)
					if _norm(old.get(field)) != _norm(row.get(field)):
						frappe.throw(
							_("Row {0}: {1} was sent to the kitchen; void it and add it again to change it").format(
								row.idx, frappe.bold(row.item_name or row.item_code)
							)
						)
				if reprice and row.kitchen_status != VOID and not row.get("open_price_by"):
					row.rate = self.line_rate(row.item_code)
					self.reprice_offer(row)
				continue

			if flt(row.qty) <= 0:
				frappe.throw(_("Row {0}: quantity must be more than zero").format(row.idx))
			if row.kitchen_status == VOID and not old:
				frappe.throw(_("Row {0}: a new line cannot be void").format(row.idx))

			item = frappe.get_cached_value(
				"Item", row.item_code, ["item_name", "disabled", "is_sales_item", "has_variants"], as_dict=True
			)
			if not item or item.disabled or not item.is_sales_item or item.has_variants:
				frappe.throw(_("Row {0}: item {1} cannot be sold").format(row.idx, frappe.bold(row.item_code)))
			row.item_name = item.item_name
			if not old and row.flags.resto_rate is not None:
				# The rest of a line split by Resto's own server code keeps the line's price (D-219); a
				# dish with an open price has the one typed, checked by open_price.typed (D-366).
				row.rate = row.flags.resto_rate
			elif not old or old.item_code != row.item_code or (reprice and not row.get("open_price_by")):
				# Every other price comes from the price list, never from the screen.
				row.open_price_by = None
				row.rate = self.line_rate(row.item_code)
				if old and reprice:
					self.reprice_offer(row)
			else:
				# Same line: keep the price it got (a form or REST edit cannot change it).
				row.rate = old.rate
			set_line_modifiers(row)
			sides.set_line_sides(row, old)
			if not row.kitchen_status:
				row.kitchen_status = NOT_SENT
		sides.check_shared(self)
		sides.set_order_texts(self)

	def calculate_totals(self):
		total_qty = net_total = 0
		for row in self.items:
			row.amount = flt(flt(row.qty) * unit_amount(row), row.precision("amount"))
			# What the item discount takes off the whole line (D-271), for the screen and the report.
			row.line_discount_amount = (
				flt(flt(row.qty) * (flt(row.rate) + flt(row.modifiers_amount) + flt(row.sides_amount)) - row.amount, row.precision("amount"))
				if flt(row.get("line_discount_percentage"))
				else 0
			)
			row.set_offer_amount = flt(set_offers.off(row, dish_price(row)), row.precision("set_offer_amount"))
			row.amount = flt(row.amount - row.set_offer_amount, row.precision("amount"))
			if row.kitchen_status == VOID:
				continue
			total_qty += flt(row.qty)
			net_total += row.amount
		self.total_qty = total_qty
		self.net_total = flt(net_total, self.precision("net_total"))

		coupons.work_out(self)  # D-367
		if flt(self.discount_percentage) < 0 or flt(self.discount_percentage) > 100:
			frappe.throw(_("Discount % must be between 0 and 100"))
		if flt(self.discount_percentage):
			self.discount_amount = flt(
				self.net_total * flt(self.discount_percentage) / 100, self.precision("discount_amount")
			)
		if flt(self.discount_amount) < 0:
			frappe.throw(_("Discount amount cannot be negative"))
		if flt(self.discount_amount) > self.net_total:
			frappe.throw(_("Discount cannot be more than the items total"))
		if flt(self.service_charge_percent) < 0:
			frappe.throw(_("Service charge cannot be negative"))

	def validate_discount(self):
		"""Check the discount against the user's limit whenever it grows: a new discount, or the
		same discount on fewer items (removed lines, or a part already paid)."""
		if self.get("coupon") or not flt(self.discount_amount) or self.flags.resto_billing:
			# A coupon's discount was set ahead by the manager (D-367), and settling or cancelling an
			# invoice does not change the discount.
			return
		# The reason is optional (D-274): kept when given, blank in the control report when not.
		base, discount = discount_base(self)
		if self.before_doc and not self.is_new():
			old_base, old_discount = discount_base(self.before_doc)
			if old_base and discount <= old_discount * base / old_base + 0.01:
				return  # not bigger than before (as a share of what it applies to)
		limit = discount_limit()
		# Compared in money, to the piaster: 10% of 33.25 is 3.33, not "10.02%".
		allowed = flt(base * limit / 100, self.precision("discount_amount"))
		if discount > allowed + 0.005:
			percent = flt(discount / base * 100 if base else 100, 2)
			from resto.resto import approval

			ask = self.flags.resto_approval
			if ask or not approval.pin_required():
				# A manager approved it with their PIN on this screen (D-204), or Resto Settings asks
				# for no PIN (D-312, D-348): it goes through as the line discount does, logged with who.
				ask = ask or {}
				approval.approve("discount", f"{self.name}: {percent}%", discount, ask.get("approver"), ask.get("pin"), self.discount_reason)
				# Approved as this amount: a percentage would grow with every item added after.
				self.discount_percentage = 0
				return
			frappe.throw(
				_("A discount of {0}% needs a manager's approval (your limit is {1}%)").format(percent, flt(limit, 2)),
				frappe.PermissionError,
			)

	def set_title(self):
		if cint(self.staff_meal):
			self.title = f"{_('Staff Meal', context='Resto')} {self.staff_for or ''}".strip()
		elif self.order_type == "Dine In":
			self.title = _("Table {0}", context="Resto").format(self.resto_table)
		else:
			self.title = f"{_(self.order_type, context='Resto')} {self.customer_name or self.phone or ''}".strip()

	# ------------------------------------------------------------------ helpers

	def active_lines(self):
		return [d for d in self.items if d.kitchen_status != VOID]

	def unbilled_lines(self):
		return [d for d in self.active_lines() if flt(d.qty) - flt(d.billed_qty) > 0.0000001]

	def invoiced_total(self):
		return sum(flt(d.grand_total) for d in self.invoices if not d.cancelled)

	def on_update(self):
		from resto.resto.utils import publish

		if self.has_value_changed("status"):
			self.close_kitchen_tickets()
		delivery.remember(self)
		publish("order", order=self.name, table=self.resto_table, status=self.status)


def _norm(value):
	"""Compare 2 and 2.0 (a form sends numbers as it likes), and None, "" and 0, as equal."""
	if isinstance(value, str):
		try:
			value = float(value)
		except ValueError:
			return value
	if isinstance(value, int | float):
		return flt(value, 9) or ""
	return value or ""


def default_service_percent(settings, order_type):
	field = {
		"Dine In": "service_on_dine_in",
		"Takeaway": "service_on_takeaway",
		"Delivery": "service_on_delivery",
	}.get(order_type)
	return flt(settings.service_charge_percent) if field and cint(settings.get(field)) else 0


def effective_discount_percent(doc):
	if not doc or not flt(doc.net_total):
		return 0
	return flt(doc.discount_amount) / flt(doc.net_total) * 100


def discount_base(doc):
	"""(amount the discount still applies to, discount still to give).

	Once a part of the order is paid, what is left of the discount goes on the unbilled items
	only, so that is what the limit is checked against.
	"""
	active = [d.sales_invoice for d in doc.invoices if not d.cancelled]
	if not active:
		return flt(doc.net_total), flt(doc.discount_amount)
	given = flt(
		frappe.db.sql("select sum(discount_amount) from `tabSales Invoice` where name in %s and docstatus = 1", (active,))[0][0]
	)
	unbilled = sum(
		(flt(d.qty) - flt(d.billed_qty)) * unit_amount(d)
		- sum(qty * max(dish_price(d) - net, 0) for qty, net in set_offers.left_units(doc, d))
		for d in doc.unbilled_lines()
	)
	return unbilled, max(flt(doc.discount_amount) - given, 0)


def discounted(price, percent):
	"""A price less an item discount, rounded as the invoice row rounds its rate (D-271)."""
	if not flt(percent):
		return flt(price)
	return flt(flt(price) * (1 - flt(percent) / 100), frappe.get_precision("Sales Invoice Item", "rate") or 2)


def dish_price(row):
	"""One dish of the line less its item discount, without its options and extra portions."""
	return discounted(row.rate, row.get("line_discount_percentage"))


def option_prices(row):
	"""The priced options of a line, one price each per dish (each is its own invoice row)."""
	return [flt(m.get("price")) for m in json.loads(row.get("modifiers") or "[]") if flt(m.get("price"))]


def unit_amount(row):
	"""What one dish of the line comes to: its price and priced options less the item discount
	(D-271), and its extra portions at their own price."""
	percent = flt(row.get("line_discount_percentage"))
	if not percent:
		return flt(row.rate) + flt(row.modifiers_amount) + flt(row.sides_amount)
	return discounted(row.rate, percent) + sum(discounted(p, percent) for p in option_prices(row)) + flt(row.sides_amount)


def discount_limit():
	if has_role():  # Resto Manager or System Manager
		return 100
	settings = get_settings()
	limits = []
	if CASHIER in frappe.get_roles():
		limits.append(flt(settings.cashier_discount_limit))
	if WAITER in frappe.get_roles():
		limits.append(flt(settings.waiter_discount_limit))
	return max(limits) if limits else 0


def get_item_rate(item_code, price_list, throw=True):
	"""Selling rate of an item from the price list today (no customer-specific prices)."""
	return pricing.order_rate(item_code, price_list, throw=throw)


def set_line_modifiers(row):
	"""Resolve the chosen modifiers of a line against the modifier groups, server side.

	row.modifiers is a JSON list of {"group": ..., "option": ...}; prices and billing items are
	taken from the group, never from the client.
	"""
	from resto.resto.doctype.resto_modifier_group.resto_modifier_group import groups_for_item

	chosen = row.modifiers
	if isinstance(chosen, str):
		chosen = json.loads(chosen or "[]")
	chosen = chosen or []
	groups = {g["name"]: g for g in groups_for_item(row.item_code)}

	resolved, texts, extra = [], [], 0
	count_by_group = {}
	for choice in chosen:
		group = groups.get(choice.get("group"))
		if not group:
			frappe.throw(
				_("Row {0}: modifier group {1} is not available for {2}").format(
					row.idx, frappe.bold(choice.get("group")), frappe.bold(row.item_code)
				)
			)
		option = next((o for o in group["options"] if o["option_name"] == choice.get("option")), None)
		if not option:
			frappe.throw(
				_("Row {0}: {1} is not an option of {2}").format(
					row.idx, frappe.bold(choice.get("option")), frappe.bold(group["name"])
				)
			)
		count_by_group[group["name"]] = count_by_group.get(group["name"], 0) + 1
		resolved.append(
			{"group": group["name"], "option": option["option_name"], "price": option["price"], "item": option["item"]}
		)
		texts.append(option["option_name"] + (f" (+{frappe.format(option['price'], 'Currency')})" if option["price"] else ""))
		extra += flt(option["price"])

	for group in groups.values():
		n = count_by_group.get(group["name"], 0)
		if group["min_select"] and n < group["min_select"]:
			frappe.throw(
				_("Row {0}: choose at least {1} from {2}").format(row.idx, group["min_select"], frappe.bold(group["name"]))
			)
		if group["max_select"] and n > group["max_select"]:
			frappe.throw(
				_("Row {0}: choose at most {1} from {2}").format(row.idx, group["max_select"], frappe.bold(group["name"]))
			)

	row.modifiers = json.dumps(resolved, ensure_ascii=False) if resolved else None
	row.modifiers_text = "، ".join(texts) if texts else None
	row.modifiers_amount = extra
