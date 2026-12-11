"""Offers on a number of dishes (D-363): buy some and get others free or cheaper, any number of them
for one price, or a % off from a number of them up, whichever dishes of a group they are (mix and match).

They are worked out for the whole order each time its dishes change (Resto Order.validate), never by
the screen alone. What a dish gets is kept on its line as units at their own price (set_offer_units:
[[qty, price]]), so a line of three with one free stays one line at the kitchen, and the bill gives the
free one its own row: at its menu price, 100% off, with its recipe and stock.

The floor screen works them out the same way (set_offers in resto_floor.js) for a total at once and the
bill printed with no connection. resto/tests/set_offer_cases.json holds the cases both are tested on.
"""

import json
import math

import frappe
from frappe.utils import cint, flt, now_datetime

EPS = 1e-9
# Resto Offer "Offer Type" -> how the sets are worked out.
KINDS = {"Buy and Get": "get", "Any Quantity for a Price": "price", "Discount on a Quantity": "percent", "Combo": "combo"}


def _cents(value):
	return math.floor(flt(value) * 100 + 0.5 + EPS)


def _off(cents, percent):
	"""A price in piasters less a %."""
	return math.floor(cents * (100 - flt(percent)) / 100 + 0.5 + EPS)


def share(prices, total, rest=None):
	"""`total` shared among dishes by their prices, to the piaster (all in piasters). What rounding
	leaves goes on the dish at `rest`, or the dearest. Never above their own prices."""
	whole = sum(prices)
	if whole <= total:
		return list(prices)
	rest = prices.index(max(prices)) if rest is None else rest
	out = [(2 * p * total + whole) // (2 * whole) for p in prices]
	out[rest] = total - (sum(out) - out[rest])
	return out


def _in(line, items, groups):
	return line["item"] in items or line["group"] in groups


def work_out(lines, offers, runs):
	"""{line key: {"offer", "units": [[qty, price]], "off"}} for every line that is part of a set.

	lines: [{key, item, group, qty, price (of one dish, after its own discount), discounted, at}], in
	order. runs(offer, at): whether the offer runs when that dish was ordered. A line is in one offer
	only; the offer that takes most off goes first, then the next on the dishes left."""
	taken, left = {}, sorted(offers, key=lambda o: o["name"])
	while left:
		best = None
		for offer in left:
			units = _units([l for l in lines if l["key"] not in taken], offer, runs)
			prices = _sets(units, offer)
			off = sum(units[i]["cents"] - c for i, c in prices.items())
			if off > 0 and (best is None or off > best[0]):
				best = (off, offer, units, prices)
		if best is None:
			break
		_total, offer, units, prices = best
		left = [o for o in left if o is not offer]
		for i, cents in prices.items():
			u = units[i]
			row = taken.setdefault(u["key"], {"offer": offer["name"], "units": [], "off": 0})
			if cents == u["cents"]:
				continue  # bought in the set at its own price
			row["off"] = round(row["off"] + (u["cents"] - cents) / 100, 2)
			same = next((x for x in row["units"] if x[1] == cents / 100), None)
			if same:
				same[0] += 1
			else:
				row["units"].append([1, cents / 100])
	return taken


def _units(lines, offer, runs):
	"""The dishes the offer may count, one by one, the dearest first."""
	out = []
	for pos, l in enumerate(lines):
		buys = _in(l, offer["items"], offer["groups"])
		gets = _in(l, offer.get("get_items") or [], offer.get("get_groups") or [])
		cents = _cents(l["price"])
		if not (buys or gets) or cents <= 0 or (l.get("discounted") and not cint(offer.get("on_discounted"))):
			continue
		if not runs(offer, l.get("at")):
			continue
		out += [{"key": l["key"], "pos": pos, "cents": cents, "buys": buys, "gets": gets}] * math.floor(flt(l["qty"]) + EPS)
	out.sort(key=lambda u: (-u["cents"], u["pos"]))
	return out


def _sets(units, offer):
	"""{index of a unit in a set: its price in piasters}."""
	buy, most = cint(offer.get("buy")), cint(offer.get("max_sets"))
	if buy < 1:
		return {}
	if offer["kind"] == "get":
		if offer.get("get_items") or offer.get("get_groups"):
			return _get_others(units, offer, buy, most)
		return _get_same(units, offer, buy, most)
	bought = [i for i, u in enumerate(units) if u["buys"]]
	if offer["kind"] == "percent":
		if len(bought) < buy:
			return {}
		# From that many up, every dish; with a limit, that many sets of them.
		return {i: _off(units[i]["cents"], offer.get("percent")) for i in (bought[: buy * most] if most else bought)}
	out, price = {}, _cents(offer.get("set_price"))
	for n in range(len(bought) // buy):
		if most and n >= most:
			break
		group = bought[n * buy : (n + 1) * buy]
		total = sum(units[i]["cents"] for i in group)
		if total <= price:
			break  # the sets after it are cheaper still
		out.update(zip(group, share([units[i]["cents"] for i in group], price, buy - 1), strict=True))
	return out


def _get_same(units, offer, buy, most):
	"""Buy 3 get 1 of the same dishes: of each four, the dearest first, the cheapest is the gift."""
	out, size = {}, buy + max(cint(offer.get("get")), 1)
	bought = [i for i, u in enumerate(units) if u["buys"]]
	for n in range(0, len(bought), size):
		group = bought[n : n + size]
		if len(group) <= buy or (most and n // size >= most):
			break
		for k, i in enumerate(group):
			out[i] = units[i]["cents"] if k < buy else _off(units[i]["cents"], offer.get("get_percent"))
	return out


def _get_others(units, offer, buy, most):
	"""Buy 2 sandwiches get a drink: the cheapest of the gift dishes ordered are the gifts. A dish in
	both lists is a gift only when no other is left."""
	get = max(cint(offer.get("get")), 1)
	gifts = sorted((i for i, u in enumerate(units) if u["gets"]), key=lambda i: (units[i]["buys"], units[i]["cents"], units[i]["pos"]))
	bought = [i for i, u in enumerate(units) if u["buys"]]
	sets = len(bought) // buy
	if most:
		sets = min(sets, most)
	for n in range(sets, 0, -1):
		for r in range(min(n * get, len(gifts)), (n - 1) * get, -1):
			chosen = gifts[:r]
			rest = [i for i in bought if i not in chosen]
			if len(rest) >= n * buy:
				out = {i: units[i]["cents"] for i in rest[: n * buy]}
				out.update({i: _off(units[i]["cents"], offer.get("get_percent")) for i in chosen})
				return out
	return {}


# --------------------------------------------------------------------------- on an order


def units_of(row):
	"""[[qty, price of one]] of a line's dishes with their own price from a set offer."""
	value = row.get("set_offer_units")
	units = json.loads(value) if isinstance(value, str) else value
	return [[flt(q), flt(p)] for q, p in units or []]


def apply(order, price_of):
	"""Work the order's set offers out again when its dishes changed. price_of(row): one dish of the
	line after its own discount, without its options and extras (they are paid on top).

	Once a part of the order is paid, its sets stay as they were billed; only dishes in none of them
	are counted for new ones."""
	from resto.resto import combos, offers

	if cint(order.get("staff_meal")) or order.flags.resto_billing:
		return
	before = order.before_doc
	if before and not order.flags.resto_set_offers and _signature(before) == _signature(order):
		return
	live = [d for d in order.items if d.kitchen_status != "Void"]
	paid = any(not cint(d.cancelled) for d in order.invoices)
	kept = [d for d in live if paid and (d.get("set_offer") or flt(d.billed_qty))]
	running = [o for o in offers.set_offers_on() if order.order_type in o["types"]]
	found = {}
	if running:
		lines = [
			{
				"key": pos,
				"item": d.item_code,
				"group": frappe.get_cached_value("Item", d.item_code, "item_group"),
				"qty": d.qty,
				"price": price_of(d),
				"discounted": bool(flt(d.get("line_discount_percentage"))),
				"at": d.get("ordered_at"),
			}
			for pos, d in enumerate(order.items)
			if d in live and d not in kept and not d.get("combo") and not d.get("open_price_by")
		]
		found = work_out(lines, running, lambda o, at: offers.runs(o, at or now_datetime()))
	for pos, d in enumerate(order.items):
		if d in kept:
			continue
		if d.get("combo"):
			combos.keep(order, d, price_of(d), bool(before and before.order_type != order.order_type))
			continue
		got = found.get(pos)
		d.set_offer = got["offer"] if got else None
		d.set_offer_units = json.dumps(got["units"]) if got and got["units"] else None


def _signature(order):
	return (
		order.order_type,
		[
			(d.name, d.item_code, flt(d.qty, 6), d.kitchen_status == "Void", flt(d.rate, 6), flt(d.get("line_discount_percentage"), 6))
			for d in order.items
		],
	)


def off(row, price):
	"""What the set offer takes off the whole line, whose dishes cost `price` each."""
	left, total = flt(row.qty), 0
	for qty, net in units_of(row):
		qty = min(qty, left)
		left -= qty
		total += qty * max(flt(price) - net, 0)
	return total


def left_units(order, row):
	"""[[qty, price]] of a line's set offer not on an invoice yet."""
	units = units_of(row)
	for inv in order.invoices if units else []:
		if cint(inv.cancelled):
			continue
		for qty, net in (json.loads(inv.get("offer_units") or "{}")).get(row.name, []):
			for u in units:
				if abs(u[1] - flt(net)) < 1e-6 and flt(qty) > EPS:
					used = min(u[0], flt(qty))
					u[0] -= used
					qty = flt(qty) - used
	return [u for u in units if u[0] > EPS]


def split(order, row, qty):
	"""[(qty, price or None)] for billing `qty` dishes of a line: those at their own price first, then
	the set offer's, so a bill split among guests gives the offer once."""
	units = left_units(order, row)
	if not units:
		return [(flt(qty), None)]
	plain = max(flt(row.qty) - flt(row.billed_qty) - sum(u[0] for u in units), 0)
	left, out = flt(qty), []
	for have, net in [(plain, None), *units]:
		n = min(have, left)
		if n > EPS:
			out.append((n, net))
			left -= n
	if left > 1e-6:
		out.append((left, None))
	return out
