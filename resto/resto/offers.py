"""Offers set ahead by the manager (D-361): a % off or an offer price on dishes or menu groups,
between dates, and for a time offer (happy hour) on some days and hours only.

An offer is applied by the server when a dish is added to an order (floor.add_items), at the time
the dish was ordered, as the line's item discount (D-271): the bill, the invoice and the stock take
it the one way they take any item discount. It does not count against the cashier's discount
limit; a discount given by hand afterwards replaces it and follows the limit. When several offers
fit a dish, the one that takes most off wins.

An offer on a number of dishes together (D-363) is read here too, and worked out for the whole order
by resto.resto.set_offers.
"""

import frappe
from frappe.utils import cint, flt, get_datetime, getdate, now_datetime

from resto.resto.set_offers import KINDS
from resto.resto.utils import get_settings

DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
TYPE_FLAGS = {"Dine In": "dine_in", "Takeaway": "takeaway", "Delivery": "delivery"}
CACHE_KEY = "resto_offers_3"


def _seconds(value):
	"""A Time field (timedelta or "HH:MM[:SS]") as seconds after midnight."""
	if value in (None, ""):
		return None
	if hasattr(value, "total_seconds"):
		return int(value.total_seconds()) % 86400
	parts = [int(float(p)) for p in str(value).split(":")]
	parts += [0] * (3 - len(parts))
	return (parts[0] * 3600 + parts[1] * 60 + parts[2]) % 86400


def _groups_under(group):
	"""A menu group with the groups under it."""
	lft, rgt = frappe.db.get_value("Item Group", group, ["lft", "rgt"]) or (None, None)
	if lft is None:
		return []
	return frappe.get_all("Item Group", filters={"lft": (">=", lft), "rgt": ("<=", rgt)}, pluck="name")


def _slots(offer):
	"""A combo's choices (D-364): [{slot, qty, choices: [{item, groups, extra}]}], in their order."""
	slots = {}
	for r in frappe.get_all(
		"Resto Combo Choice",
		filters={"parent": offer, "parenttype": "Resto Offer"},
		fields=["slot", "item_code", "item_group", "qty", "extra_price"],
		order_by="idx asc",
	):
		slot = slots.setdefault(r.slot, {"slot": r.slot, "qty": max(cint(r.qty), 1), "choices": []})
		groups = _groups_under(r.item_group) if r.item_group else []
		slot["choices"].append({"item": r.item_code or None, "groups": groups, "extra": flt(r.extra_price)})
	return list(slots.values())


def _dishes(offer, table):
	"""(items, menu groups with the groups under them) of one of the offer's tables."""
	rows = frappe.get_all(
		"Resto Offer Item",
		filters={"parent": offer, "parenttype": "Resto Offer", "parentfield": table},
		fields=["item_code", "item_group"],
	)
	groups = set()
	for r in rows:
		if r.item_group:
			groups.update(_groups_under(r.item_group))
	return sorted({r.item_code for r in rows if r.item_code}), sorted(groups)


def _load():
	offers = []
	for o in frappe.get_all(
		"Resto Offer",
		filters={"enabled": 1},
		fields=[
			"name", "discount_type", "discount_percentage", "offer_price", "valid_from", "valid_upto",
			"from_time", "to_time", "dine_in", "takeaway", "delivery", "offer_type", "buy_qty", "get_qty",
			"get_percent", "set_price", "max_sets", "on_discounted", "combo_price", "image", *DAYS,
		],
	):
		if o.offer_type == "Coupon":
			continue  # on an order by its code only (resto.resto.coupons); never sent to a screen
		items, groups = _dishes(o.name, "items")
		kind = KINDS.get(o.offer_type, "dish")
		get_items, get_groups = _dishes(o.name, "get_items") if kind == "get" else ([], [])
		by_percent = kind == "percent" or (kind == "dish" and o.discount_type == "Percentage")
		offers.append(
			{
				"name": o.name,
				"kind": kind,
				"percent": flt(o.discount_percentage) if by_percent else None,
				"price": flt(o.offer_price) if kind == "dish" and o.discount_type == "Offer Price" else None,
				"buy": cint(o.buy_qty),
				"get": cint(o.get_qty),
				"get_percent": flt(o.get_percent),
				"set_price": flt(o.combo_price) if kind == "combo" else flt(o.set_price),
				"image": o.image if kind == "combo" else None,
				"slots": _slots(o.name) if kind == "combo" else [],
				"max_sets": cint(o.max_sets),
				"on_discounted": cint(o.on_discounted),
				"get_items": get_items,
				"get_groups": get_groups,
				"from_date": str(o.valid_from) if o.valid_from else None,
				"to_date": str(o.valid_upto) if o.valid_upto else None,
				"from_s": _seconds(o.from_time),
				"to_s": _seconds(o.to_time),
				"days": [i for i, d in enumerate(DAYS) if cint(o.get(d))],
				"types": [t for t, flag in TYPE_FLAGS.items() if cint(o.get(flag))],
				"items": items,
				"groups": groups,
			}
		)
	return offers


def all_offers():
	"""The enabled offers, as the server and the floor screen both read them (cached until one is
	saved, and for five minutes at most: a menu group's tree may change)."""
	offers = frappe.cache.get_value(CACHE_KEY)
	if offers is None:
		offers = _load()
		frappe.cache.set_value(CACHE_KEY, offers, expires_in_sec=300)
	return offers


def is_timed(offer):
	return offer.get("from_s") is not None or bool(offer.get("days"))


def dish_offers():
	"""The offers on one dish by itself."""
	return [o for o in all_offers() if o["kind"] == "dish"]


def set_offers_on(settings=None):
	"""The offers on a number of dishes together, while Resto Settings has them on."""
	if not cint((settings or get_settings()).get("quantity_offers")):
		return []
	return [o for o in all_offers() if o["kind"] not in ("dish", "combo")]


def combos_on(settings=None):
	"""The combos (D-364), while Resto Settings has them on."""
	if not cint((settings or get_settings()).get("combos")):
		return []
	return [o for o in all_offers() if o["kind"] == "combo"]


def same_sets(item_code, order_type, then, now):
	"""Whether the same set offers run for this dish at both times: if not, one more of it is a line of
	its own, so the dishes ordered in time keep their offer and the later ones do not take it."""
	group = frappe.get_cached_value("Item", item_code, "item_group")
	for o in set_offers_on():
		if order_type in o["types"] and (
			item_code in o["items"] or group in o["groups"] or item_code in o["get_items"] or group in o["get_groups"]
		):
			if runs(o, then or now) != runs(o, now):
				return False
	return True


def kinds_on(settings=None):
	settings = settings or get_settings()
	return cint(settings.get("item_offers")), cint(settings.get("time_offers"))


def runs(offer, at):
	"""Whether the offer runs at this moment. Past midnight (a To Time before the From Time), the
	hours after midnight belong to the day the offer started."""
	at = get_datetime(at)
	day = at.date()
	weekday = at.weekday()
	f, t = offer.get("from_s"), offer.get("to_s")
	if f is not None and t is not None:
		now_s = at.hour * 3600 + at.minute * 60 + at.second
		if f < t:
			if not f <= now_s < t:
				return False
		elif now_s >= f:
			pass
		elif now_s < t:
			weekday = (weekday - 1) % 7
			day = frappe.utils.add_days(day, -1)
		else:
			return False
	if offer.get("days") and weekday not in offer["days"]:
		return False
	if offer.get("from_date") and getdate(day) < getdate(offer["from_date"]):
		return False
	if offer.get("to_date") and getdate(day) > getdate(offer["to_date"]):
		return False
	return True


def percent_off(offer, rate):
	"""What the offer takes off a dish of this price, as a % of it (an offer price above the dish's
	own price takes nothing off)."""
	rate = flt(rate)
	if rate <= 0:
		return 0
	if offer.get("percent") is not None:
		return min(flt(offer["percent"]), 100)
	price = flt(offer.get("price"))
	if price >= rate:
		return 0
	return flt((rate - price) / rate * 100, 6)


def best(item_code, item_group, order_type, rate, at=None, settings=None):
	"""(offer name, %) of the offer that takes most off this dish now, or (None, 0)."""
	item_on, time_on = kinds_on(settings)
	if not (item_on or time_on):
		return None, 0
	at = at or now_datetime()
	found, top = None, 0
	for o in dish_offers():
		if order_type not in o["types"]:
			continue
		if item_code not in o["items"] and item_group not in o["groups"]:
			continue
		if not (time_on if is_timed(o) else item_on):
			continue
		if not runs(o, at):
			continue
		pct = percent_off(o, rate)
		if pct > top + 1e-9:
			found, top = o["name"], pct
	return found, top


def for_line(doc, item_code, at=None):
	"""(offer, %) for a dish added to this order now (or at `at`, when it was ordered)."""
	if cint(doc.get("staff_meal")):
		return None, 0
	group = frappe.get_cached_value("Item", item_code, "item_group")
	# No offer can fit this dish: its price is not even read.
	if not any(item_code in o["items"] or group in o["groups"] for o in dish_offers()):
		return None, 0
	if not doc.flags.resto_base_price_list:
		# Not validated yet (a dish being added): the order's lists as validate sets them, so a dish
		# missing from the order type's list is priced from the base list (D-298).
		doc.set_price_list()
	return best(item_code, group, doc.order_type, doc.line_rate(item_code), at)


def set_on(row, offer, percent):
	"""The offer on a line, as its item discount (D-271), with the offer as the reason."""
	row.resto_offer = offer or None
	row.line_discount_percentage = percent if offer else 0
	row.line_discount_reason = offer or None
	row.line_discount_by = None


def same(row, offer, percent):
	"""The line already has this offer, or none and no discount: one more dish may join it."""
	if offer:
		return row.get("resto_offer") == offer and abs(flt(row.get("line_discount_percentage")) - flt(percent)) < 1e-6
	return not row.get("resto_offer") and not flt(row.get("line_discount_percentage"))


def made_at(value):
	"""When a dish was ordered on a device with no connection (D-360), within reason."""
	from resto.resto.offline import _made_at

	return _made_at(value) if value else now_datetime()


def menu_offers():
	"""The offers for the floor screen's menu: its tags, and its bill printed with no connection."""
	item_on, time_on = kinds_on()
	return [o for o in dish_offers() if (time_on if is_timed(o) else item_on)] + set_offers_on() + combos_on()
