# Copyright (c) 2026, James Kiruga and contributors
"""What the unit did, written once, where the plan reads it."""

import frappe
from frappe import _
from datetime import timedelta

from frappe.utils import cint, getdate

ACTUAL = "Summer Flower Propagation Actual"


def _inside(unit, plan_unit):
	"""Whether a warehouse is the plan's unit or sits under it."""
	if not unit or not plan_unit:
		return False
	if unit == plan_unit:
		return True
	a = frappe.db.get_value("Warehouse", plan_unit, ["lft", "rgt"])
	b = frappe.db.get_value("Warehouse", unit, ["lft", "rgt"])
	return bool(a and b and a[0] <= b[0] and b[1] <= a[1])


def _span(plan):
	lo = frappe.db.sql("""select min(week_start_date) from `tabSummer Flower Propagation Intake`
		where parent=%s""", plan)[0][0]
	hi = frappe.db.sql("""select max(deliver_on) from `tabSummer Flower Propagation Week`
		where parent=%s""", plan)[0][0]
	return (getdate(lo) if lo else None), (getdate(hi) if hi else None)


def _plan_for(variety, farm=None, unit=None, on=None, named=None):
	"""The propagation plan an event belongs to.

	The plan named on the record wins. Otherwise: the same variety, at the unit
	the event happened in, and the plan whose weeks cover the date. With two
	units raising one crop, the first plan for the variety is often the other
	unit's, so variety alone is never enough."""
	if named and frappe.db.exists("Summer Flower Propagation Plan", named):
		return named
	if not variety:
		return None
	cands = frappe.get_all("Summer Flower Propagation Plan",
	                       filters={"variety": variety, "docstatus": ["<", 2],
	                                "status": ["!=", "Rejected"]},
	                       fields=["name", "farm", "propagation_unit"], order_by="creation desc")
	if unit:
		cands = [c for c in cands if _inside(unit, c.propagation_unit)]
	if farm and any(c.farm == farm for c in cands):
		cands = [c for c in cands if c.farm == farm]
	if not cands:
		return None
	if on and len(cands) > 1:
		on = getdate(on)

		def distance(c):
			lo, hi = _span(c.name)
			if not lo:
				return 10 ** 6
			hi = hi or lo
			return 0 if lo - timedelta(days=91) <= on <= hi + timedelta(days=91) else min(abs((on - lo).days), abs((on - hi).days))
		cands.sort(key=distance)
	return cands[0].name


def _batch(name):
	if not name:
		return {}
	b = frappe.db.get_value("Propagation Batch", name,
	                        ["variety", "propagation_unit", "propagation_plan", "plant_consignment"],
	                        as_dict=True) or {}
	if b and not b.get("propagation_plan") and b.get("plant_consignment"):
		b["propagation_plan"] = frappe.db.get_value("Plant Consignment", b["plant_consignment"], "propagation_plan")
	return b


def _write(reference, **kw):
	"""One actual, written once. Returns its name, or None if it was there.

	Nothing is written for a variety with no propagation plan -- a rose raised
	for a seedling request, say -- because there is no plan to report to."""
	if not kw.get("propagation_plan"):
		return None
	if frappe.db.exists(ACTUAL, {"reference": reference, "docstatus": ["<", 2]}):
		return None
	doc = frappe.get_doc(dict(doctype=ACTUAL, reference=reference,
	                          recorded_from="Typed In", **kw))
	doc.flags.ignore_permissions = True
	doc.insert()
	doc.submit()
	return doc.name


def _result(name, skipped_because=None):
	if skipped_because:
		return {"actual": None, "skipped": skipped_because}
	return {"actual": name, "skipped": None if name else _("already recorded")}


# ------------------------------------------------------------------- mortality
def from_mortality(log):
	"""Plants that died on the bench."""
	d = frappe.get_doc("Daily Propagation Log", log)
	dead = cint(d.get("mortality_today")) or cint(d.get("affected_qty"))
	if dead <= 0:
		return _result(None, _("no mortality on this log"))
	batch = _batch(d.propagation_batch)
	variety = (batch or {}).get("variety") or d.get("rose_variety")
	if not variety:
		return _result(None, _("the log names no variety"))
	return _result(_write(
		"%s#loss" % d.name,
		propagation_plan=_plan_for(variety, unit=batch.get("propagation_unit") or d.get("greenhouse"),
		                           on=d.log_date, named=batch.get("propagation_plan")),
		variety=variety, event="Loss", actual_date=getdate(d.log_date),
		units=dead, plants=dead, form="Plants",
		warehouse=(batch or {}).get("propagation_unit") or d.get("greenhouse"),
		reason=d.get("observations") or d.get("disease"),
		remarks=_("Mortality logged on {0}{1}.").format(
			d.name, _(" for batch %s") % d.propagation_batch
			if d.propagation_batch else "")))


# ----------------------------------------------------------------- consignment
def from_consignment(consignment):
	"""A delivery checked in. Skipped where a purchase receipt already booked it."""
	d = frappe.get_doc("Plant Consignment", consignment)
	if d.docstatus != 1:
		return _result(None, _("not submitted"))
	if d.get("purchase_receipt"):
		return _result(None, _("{0} booked it on the ledger, which the plan already "
		                       "reads").format(d.purchase_receipt))
	qty = cint(d.get("qty_accepted")) or cint(d.get("qty_received"))
	if qty <= 0:
		return _result(None, _("nothing was accepted"))
	form = d.get("form") or "Tissue Culture"
	return _result(_write(
		"%s#in" % d.name,
		propagation_plan=_plan_for(d.variety, unit=d.get("warehouse"), on=d.arrival_date,
		                           named=d.get("propagation_plan")),
		variety=d.variety,
		event="Roots Withdrawn" if form == "Roots" else "TC Received",
		actual_date=getdate(d.arrival_date), units=qty, plants=0, form=form,
		warehouse=d.get("warehouse"), supplier=d.get("supplier"),
		remarks=_("{0} received from {1}, {2} accepted of {3}.").format(
			d.name, d.supplier or _("a supplier"), f"{qty:,}",
			f"{cint(d.qty_received):,}")))


# -------------------------------------------------------------------- dispatch
def from_dispatch(dispatch):
	"""Seedlings going to the farm. Skipped where a stock entry already moved them."""
	d = frappe.get_doc("Seedling Dispatch", dispatch)
	if d.docstatus != 1:
		return _result(None, _("not submitted"))
	if d.get("stock_entry"):
		return _result(None, _("{0} moved them on the ledger, which the plan "
		                       "already reads").format(d.stock_entry))
	qty = cint(d.get("qty_dispatched"))
	if qty <= 0:
		return _result(None, _("nothing was dispatched"))
	return _result(_write(
		"%s#out" % d.name,
		propagation_plan=_plan_for(d.variety, d.get("farm"),
		                           unit=_batch(d.propagation_batch).get("propagation_unit") or d.get("source_warehouse"),
		                           on=d.dispatch_date, named=_batch(d.propagation_batch).get("propagation_plan")),
		variety=d.variety, farm=d.get("farm"), event="Plants To Farm",
		actual_date=getdate(d.dispatch_date), units=0, plants=qty, form="Plants",
		warehouse=d.get("source_warehouse"),
		remarks=_("{0}: {1} plants to {2} as a paper dispatch -- no stock entry "
		          "was raised.").format(d.name, f"{qty:,}",
		                                d.get("farm") or d.get("target_greenhouse")
		                                or _("the farm"))))


# ------------------------------------------------------------------- the hook
EVENTS = {"Daily Propagation Log": from_mortality,
          "Plant Consignment": from_consignment,
          "Seedling Dispatch": from_dispatch}


def feed(doctype, name):
	fn = EVENTS.get(doctype)
	if not fn:
		return None
	try:
		return fn(name)
	except Exception:
		frappe.log_error(frappe.get_traceback(),
		                 "Could not feed %s %s to the production plan" % (doctype, name))
		return None
