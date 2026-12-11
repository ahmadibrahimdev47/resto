"""Combos (D-364): some dishes for one price, each from its own choices (a sandwich, a side, a drink).

A combo is a Resto Offer with a table of choices. Each dish of it is a real line of the order, for its
own station, recipe and stock. The combo's price is shared among them by what each costs on the menu,
kept on the line as a set offer's units are (set_offers.py), so the bill, a split bill and a void take
each dish at its share. The lines of one combo carry the same `combo` id.

The floor screen sends the dishes picked and shows the same shares at once (share_cents in
resto_floor.js); the price is always worked out here.
"""

import json

import frappe
from frappe import _
from frappe.utils import cint, flt

from resto.resto import offers, set_offers


def _choice(slot, item_code):
	"""The choice of a slot a dish comes under: named itself, or by its menu group; None if neither."""
	group = frappe.get_cached_value("Item", item_code, "item_group")
	return next((c for c in slot["choices"] if c["item"] == item_code), None) or next(
		(c for c in slot["choices"] if group in c["groups"]), None
	)


def _units(doc, combo, parts, count):
	"""{index: [[qty, price of one]]} of one combo's dishes. parts: [(index, item)]. Refused when the
	dishes are not a whole combo."""
	wrong = _("The dishes chosen do not make up the combo {0}").format(frappe.bold(combo["name"]))
	picked, each, extra = {}, [], 0
	slots = {s["slot"]: s for s in combo["slots"]}
	for i, it in parts:
		slot = slots.get(it.get("slot"))
		per_one = flt(it.get("qty") or 1) / count
		choice = _choice(slot, it.get("item_code")) if slot else None
		if not choice or per_one < 1 or per_one != int(per_one):
			frappe.throw(wrong)
		picked[slot["slot"]] = picked.get(slot["slot"], 0) + int(per_one)
		extra += set_offers._cents(choice["extra"]) * int(per_one)
		each += [(i, set_offers._cents(doc.line_rate(it.get("item_code"))))] * int(per_one)
	if any(picked.get(name, 0) != s["qty"] for name, s in slots.items()):
		frappe.throw(wrong)
	units = {i: [] for i, _it in parts}
	for (i, _price), net in zip(each, set_offers.share([c for _i, c in each], set_offers._cents(combo["set_price"]) + extra), strict=True):
		same = next((u for u in units[i] if u[1] == net / 100), None)
		if same:
			same[0] += count
		else:
			units[i].append([count, net / 100])
	return units


def lines_of(doc, items, at, cooked=False):
	"""{index in `items`: the fields of its line} for the dishes that came as parts of a combo.

	cooked: printed for the kitchen on a device with no connection. They are recorded whatever
	happened to the combo since: at the menu's prices when it is no longer there."""
	groups = {}
	for i, it in enumerate(items):
		if it.get("combo_id"):
			groups.setdefault(str(it["combo_id"]), []).append((i, it))
	if not groups or cint(doc.get("staff_meal")):
		return {}
	if not doc.flags.resto_base_price_list:
		doc.set_price_list()
	running = {o["name"]: o for o in offers.combos_on() if doc.order_type in o["types"] and offers.runs(o, at)}
	used = {d.get("combo") for d in doc.items if d.get("combo")}
	found = {}
	for key, parts in groups.items():
		name = parts[0][1].get("combo")
		combo = running.get(name)
		if not combo:
			if cooked:
				continue
			frappe.throw(_("The combo {0} is not on now").format(frappe.bold(name)))
		if key in used or len(key) > 40 or any(it.get("combo") != name for _i, it in parts):
			frappe.throw(_("The dishes chosen do not make up the combo {0}").format(frappe.bold(name)))
		for i, units in _units(doc, combo, parts, max(cint(parts[0][1].get("combo_qty")), 1)).items():
			found[i] = {"combo": key, "set_offer": name, "set_offer_units": json.dumps(units)}
	return found


def keep(order, row, price, new_type):
	"""A combo's line when the order changed: its share stays as agreed, but never above the dish's own
	price. On an order type the combo is not for, the line is a dish like any other."""
	if new_type and not cint(frappe.db.get_value("Resto Offer", row.set_offer, offers.TYPE_FLAGS[order.order_type])):
		row.combo = row.set_offer = row.set_offer_units = None
		return
	units = [[qty, min(net, flt(price))] for qty, net in set_offers.units_of(row)]
	row.set_offer_units = json.dumps(units) if units else None


def take_off(doc, row):
	"""A combo not sent to the kitchen yet goes as a whole: what is left of it would be dishes at less
	than their price. Once a part of it was sent, a part is voided, with the approval a void needs."""
	parts = [d for d in doc.items if d.get("combo") == row.combo]
	if any(d.kitchen_status != "Not Sent" for d in parts):
		frappe.throw(
			_("Part of the combo {0} was sent to the kitchen: void {1} instead").format(
				frappe.bold(row.set_offer), frappe.bold(row.item_name)
			)
		)
	for d in parts:
		doc.remove(d)
