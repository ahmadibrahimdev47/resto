"""Payment sources (D-310): where the shift menu's buttons pay from and receive into.

Resto Settings lists them (label, counted by the shift, mode of payment, account): the drawer, the
main safe, a wallet and the like. A source counted by the shift is one of the shift's payment
methods: what is paid from it or into it moves what the shift should hold. Any other source is an
account the money leaves or reaches directly; the shift keeps the entry on its list, but its count
does not change.

With no source listed, every button works as before: paid from (or into) the drawer's cash method,
and a transfer goes to or comes from the main safe.
"""

import frappe
from frappe import _
from frappe.utils import cint

from resto.resto.utils import get_settings

OUT, IN, TRANSFER = "out", "in", "transfer"
SAFE = "__main_safe__"
ACCOUNT_TYPES = ("Cash", "Bank")


def account_problem(account, company):
	"""Why `account` cannot be a payment source of `company`, or None."""
	acc = frappe.db.get_value("Account", account, ["company", "is_group", "disabled", "account_type"], as_dict=True)
	if not acc or acc.company != company or cint(acc.is_group) or cint(acc.disabled):
		return _("{0} must be an account of company {1}, not a group").format(frappe.bold(account), frappe.bold(company))
	if acc.account_type not in ACCOUNT_TYPES:
		return _("{0} must be a cash or bank account").format(frappe.bold(account))
	return None


def configured():
	return [r for r in get_settings().get("payment_sources") or [] if (r.label or "").strip()]


def _source(key, label, mode_of_payment, drawer, account=None):
	return frappe._dict(key=key, label=label, mode_of_payment=mode_of_payment, drawer=bool(drawer), account=account)


def _shift_modes(shift, kind):
	from resto.resto import shift as shifts

	# Only cash leaves a drawer (D-205); money comes in by any of the shift's methods.
	return shifts._cash_modes(shift) if kind != IN else [p.mode_of_payment for p in shift.payments]


def sources(shift, kind):
	"""The sources a button of `kind` offers: OUT pays from them, IN receives into them, TRANSFER is
	the other side of money moved into or out of the drawer (never the drawer itself)."""
	from resto.resto import shift as shifts

	rows = configured()
	if rows:
		out = []
		modes = [p.mode_of_payment for p in shift.payments]
		for r in rows:
			label = r.label.strip()
			if cint(r.affects_drawer):
				if kind == TRANSFER:
					continue
				mode = r.mode_of_payment if r.mode_of_payment in modes else None
				if not r.mode_of_payment:
					mode = shifts._cash_mode(modes)
				if mode:
					out.append(_source(label, label, mode, True))
			elif r.account and not account_problem(r.account, shift.company):
				out.append(_source(label, label, r.mode_of_payment or None, False, r.account))
		return out
	if kind == TRANSFER:
		from resto.resto.drawer_cash import main_safe_problem

		safe = get_settings().get("main_safe_account")
		if safe and not main_safe_problem(safe, shift.company):
			return [_source(SAFE, _("Main Safe", context="Resto Payment Source"), None, False, safe)]
		return []
	return [_source(m, m, m, True) for m in _shift_modes(shift, kind)]


def bill_modes(modes):
	"""The payment methods a bill offers (D-316). With sources listed, only theirs: a source's own
	method, and for the drawer without one the profile's cash method. A source with no method (the
	main safe) takes no bill payments. With none listed, or none of theirs on the profile, every
	method of the POS Profile, as before."""
	from resto.resto import shift as shifts

	modes = list(modes)
	rows = configured()
	if not rows:
		return modes
	wanted = set()
	for r in rows:
		if r.mode_of_payment:
			wanted.add(r.mode_of_payment)
		elif cint(r.affects_drawer):
			wanted.add(shifts._cash_mode(modes))
	return [m for m in modes if m in wanted] or modes


def public(shift, kind):
	"""The sources as the floor's dialogs show them; `main` marks the main safe, which a transfer into
	or out of the drawer starts on (D-318)."""
	safe = get_settings().get("main_safe_account")
	return [
		{"key": s.key, "label": s.label, "drawer": int(s.drawer), "main": int(s.key == SAFE or bool(safe and s.account == safe))}
		for s in sources(shift, kind)
	]


def resolve(shift, kind, source=None, mode_of_payment=None):
	"""The source a button was given, checked, with its account. An older screen sends the drawer's
	payment method instead: it is the drawer, as before."""
	from resto.resto import shift as shifts

	if source:
		found = next((s for s in sources(shift, kind) if s.key == source), None)
		if not found:
			frappe.throw(_("{0} is not a payment source here (Resto Settings)").format(frappe.bold(source)))
	elif mode_of_payment:
		if mode_of_payment not in _shift_modes(shift, kind):
			if kind == IN:
				frappe.throw(_("Payment method {0} is not in this shift").format(frappe.bold(mode_of_payment)))
			frappe.throw(_("Payment method {0} is not a cash method of this shift").format(frappe.bold(mode_of_payment)))
		found = _source(mode_of_payment, mode_of_payment, mode_of_payment, True)
	else:
		frappe.throw(_("Choose where the money is paid from or received into"))
	if found.drawer:
		found.account = shifts._mode_account(found.mode_of_payment, shift.company)
	return found


def row_fields(src):
	"""What a shift's list row keeps of the source: the payment method only when the shift counts it."""
	return {"mode_of_payment": src.mode_of_payment if src.drawer else None, "source": src.label, "source_account": src.account}
