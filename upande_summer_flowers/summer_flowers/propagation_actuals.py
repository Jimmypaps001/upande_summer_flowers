# Copyright (c) 2026, James Kiruga and contributors
"""What the propagation unit actually did, set against what it was asked to do."""

import frappe

from upande_summer_flowers.summer_flowers.planning import season_year
from frappe import _
from frappe.utils import add_days, cint, flt, getdate, nowdate

# The events, and the material each one moves. Kept here rather than read off
TC_IN = "TC Received"
ROOTS_IN = "Roots Withdrawn"
TO_FARM = "Plants To Farm"
LOSS = "Loss"
UPLIFT = "Replan Uplift"

STOCK_READABLE = (ROOTS_IN, TO_FARM, TC_IN)

# How far from a planned week an actual may land and still be that week's.
MATCH_WEEKS = 3


def _iso(d):
	y, w, _dow = getdate(d).isocalendar()
	return "%d-W%02d" % (y, w)


def _d(x):
	return getdate(x) if x else None


# ------------------------------------------------------------------ sources
def route_items(version):
	"""The Item on each stage of the material route, where one is named."""
	from upande_summer_flowers.summer_flowers import crop_protocol as cp

	out = {}
	for r in (cp.route_rows(version) or []):
		stage, item = (r.get("stage") or ""), r.get("item")
		if stage and item and stage not in out:
			out[stage] = item
	return out


def unit_warehouses():
	"""Warehouses that are propagation units."""
	names = []
	if frappe.db.has_column("Warehouse", "custom_sf_is_propagation_unit"):
		names = [w.name for w in frappe.get_all(
			"Warehouse", filters={"custom_sf_is_propagation_unit": 1},
			fields=["name"])]
	single = frappe.db.get_single_value("Summer Flower Settings",
	                                    "propagation_warehouse")
	if single and single not in names:
		names.append(single)
	return names


def _span(doc):
	"""The window a movement has to fall in to belong to this season."""
	dates = [_d(r.week_start_date) for r in doc.intake if r.week_start_date]
	dates += [_d(r.ready_on) for r in doc.intake if r.ready_on]
	dates += [_d(r.week_start_date) for r in doc.weeks if r.week_start_date]
	dates += [_d(r.deliver_on) for r in doc.weeks if r.deliver_on]
	dates = [d for d in dates if d]
	if not dates:
		return None, None
	return add_days(min(dates), -91), add_days(max(dates), 91)


def _unit_and_children(unit):
	lft, rgt = frappe.db.get_value("Warehouse", unit, ["lft", "rgt"]) or (None, None)
	if not lft:
		return [unit]
	return frappe.get_all("Warehouse", filters={"lft": [">=", lft], "rgt": ["<=", rgt]}, pluck="name")


def from_stock(doc, version=None):
	"""Movements the stock ledger already carries, read rather than retyped.
	A unit's plan reads only that unit's warehouses."""
	units = _unit_and_children(doc.propagation_unit) if doc.get("propagation_unit") else unit_warehouses()
	if not units:
		return []
	start, end = _span(doc)
	if not start:
		return []

	version = version or (doc.protocol and
	                      frappe.get_cached_doc("Crop Protocol Version", doc.protocol))
	items = route_items(version) if version else {}
	# The plants themselves are the variety's own Item. Nothing else can be:
	wanted = [
		(items.get("Roots"), ROOTS_IN, "Roots", 1),
		(items.get("TC") or doc.variety, TC_IN, "Tissue Culture", 1),
		(doc.variety, TO_FARM, "Plants", -1),
	]

	rows = []
	for item, event, form, sign in wanted:
		if not item or not frappe.db.exists("Item", item):
			continue
		sles = frappe.get_all(
			"Stock Ledger Entry",
			filters={"item_code": item, "warehouse": ["in", units],
			         "is_cancelled": 0, "posting_date": ["between", [start, end]],
			         "actual_qty": [">" if sign > 0 else "<", 0]},
			fields=["posting_date", "actual_qty", "warehouse", "voucher_type",
			        "voucher_no", "item_code"],
			order_by="posting_date asc")
		for s in sles:
			qty = cint(abs(flt(s.actual_qty)))
			if not qty:
				continue
			rows.append({
				"event": event, "form": form, "date": str(s.posting_date),
				"week_iso": _iso(s.posting_date), "against_week": None,
				"units": qty if event != TO_FARM else 0,
				"plants": qty if event == TO_FARM else 0,
				"reference": s.voucher_no, "supplier": None,
				"warehouse": s.warehouse, "recorded_from": "Stock Ledger",
				"voucher_type": s.voucher_type, "voucher_no": s.voucher_no,
				"name": None, "reason": None, "item": s.item_code,
			})
	return rows


def typed(doc):
	"""Submitted records somebody entered, for this variety and season."""
	if not (doc.variety and season_year(doc.season_start_year)):
		return []
	rows = []
	mine = set(_unit_and_children(doc.propagation_unit)) if doc.get("propagation_unit") else set()
	for a in frappe.get_all(
			"Summer Flower Propagation Actual",
			filters={"variety": doc.variety,
			         "season_start_year": season_year(doc.season_start_year),
			         "docstatus": 1},
			fields=["name", "event", "form", "actual_date", "week_iso",
			        "against_week", "units", "plants", "reference", "supplier",
			        "warehouse", "reason", "propagation_plan"],
			order_by="actual_date asc"):
		# A unit's plan takes what was recorded against it or at its unit,
		# not what another unit raising the same crop recorded.
		if doc.get("propagation_unit") and a.propagation_plan != doc.name \
				and a.warehouse not in mine:
			continue
		rows.append({
			"event": a.event, "form": a.form, "date": str(a.actual_date),
			"week_iso": a.week_iso or _iso(a.actual_date),
			"against_week": str(a.against_week) if a.against_week else None,
			"units": cint(a.units), "plants": cint(a.plants),
			"reference": a.reference, "supplier": a.supplier,
			"warehouse": a.warehouse,
			# Written by the propagation app: name the app's own record.
			"recorded_from": (a.reference.split("#")[0] if "#" in (a.reference or "") else "Typed In"),
			"voucher_type": "Summer Flower Propagation Actual",
			"voucher_no": a.name, "name": a.name, "reason": a.reason,
			"item": None,
		})
	return rows


def collect(doc, version=None):
	"""Both sources, merged, with the ledger winning an event it covers."""
	ledger = from_stock(doc, version)
	hand = typed(doc)
	owned = {r["event"] for r in ledger}

	rows = []
	for r in ledger:
		r["counted"] = 1
		rows.append(r)
	for r in hand:
		# An uplift is a decision, not an observation, so no ledger entry can
		r["counted"] = 0 if (r["event"] in owned and r["event"] != UPLIFT) else 1
		rows.append(r)

	rows.sort(key=lambda r: (r["date"], r["event"]))
	superseded = sorted({r["event"] for r in rows if not r["counted"]})
	return {
		"rows": rows,
		"ledger_events": sorted(owned),
		"superseded_events": superseded,
		"units": unit_warehouses(),
	}


# ----------------------------------------------------------------- matching
def apportion(total, shares):
	"""Split `total` across `shares` so the parts sum to exactly `total`."""
	base = sum(shares)
	if not base or total <= 0:
		# Nothing to go on. An even split is the only honest guess, and it
		n = len(shares) or 1
		out = [total // n] * n
		for i in range(total - sum(out)):
			out[i % n] += 1
		return out
	exact = [total * s / base for s in shares]
	out = [int(x) for x in exact]
	for i in sorted(range(len(out)), key=lambda i: exact[i] - out[i],
	                reverse=True)[:total - sum(out)]:
		out[i] += 1
	return out


def _nearest(target_dates, when, window_days):
	"""The planned date an actual belongs to, or None if it belongs to none."""
	best, gap = None, None
	for d in target_dates:
		g = abs((getdate(when) - d).days)
		if g <= window_days and (gap is None or g < gap):
			best, gap = d, g
	return best


def match(doc, bundle):
	"""Tie each counted actual to the planned row it answers."""
	window = MATCH_WEEKS * 7
	intake_dates = {}
	for r in doc.intake:
		if r.week_start_date:
			intake_dates.setdefault(r.form, set()).add(_d(r.week_start_date))
	week_dates = sorted({_d(r.deliver_on) for r in doc.weeks if r.deliver_on})

	by_intake, by_week, loose, losses = {}, {}, [], []
	for a in bundle["rows"]:
		if not a["counted"]:
			continue
		if a["event"] == LOSS:
			losses.append(a)
			continue
		if a["event"] == UPLIFT:
			# Uplifts are cover the plan has already taken in; they are not a
			continue

		if a["event"] in (TC_IN, ROOTS_IN):
			form = "Tissue Culture" if a["event"] == TC_IN else "Roots"
			dates = sorted(intake_dates.get(form, set()))
			hit = (_d(a["against_week"]) if a["against_week"] and
			       _d(a["against_week"]) in dates else None)
			hit = hit or _nearest(dates, a["date"], window)
			if not hit:
				loose.append(a)
				continue
			slot = by_intake.setdefault((form, hit),
			                            {"units": 0, "plants": 0, "on": None,
			                             "rows": [], "from": set()})
		else:
			hit = (_d(a["against_week"]) if a["against_week"] and
			       _d(a["against_week"]) in week_dates else None)
			hit = hit or _nearest(week_dates, a["date"], window)
			if not hit:
				loose.append(a)
				continue
			slot = by_week.setdefault(hit, {"units": 0, "plants": 0, "on": None,
			                                "rows": [], "from": set()})

		slot["units"] += cint(a["units"])
		slot["plants"] += cint(a["plants"])
		slot["rows"].append(a["voucher_no"] or a["reference"])
		slot["from"].add(a["recorded_from"])
		when = _d(a["date"])
		# The date an arrival is judged on is the last of it. A consignment
		if not slot["on"] or when > slot["on"]:
			slot["on"] = when

	return {"intake": by_intake, "weeks": by_week, "loose": loose,
	        "losses": losses}


# ------------------------------------------------------------------ verdict
def apply_to(doc):
	"""Write the comparison onto the plan's own child rows."""
	version = (doc.protocol and
	           frappe.get_cached_doc("Crop Protocol Version", doc.protocol))
	bundle = collect(doc, version)
	hits = match(doc, bundle)
	today = getdate(nowdate())
	cutoff = reported_to(bundle, today)

	# ---- consignments
	shared = _share(doc.intake, hits["intake"],
	                lambda r: (r.form, _d(r.week_start_date)),
	                lambda r: cint(r.units))
	for r in doc.intake:
		slot = hits["intake"].get((r.form, _d(r.week_start_date)))
		mine = shared.get(id(r))
		planned = cint(r.units)
		if slot:
			r.actual_units = cint(mine["units"])
			r.actual_on = slot["on"]
			r.recorded_from = ", ".join(sorted(slot["from"]))
			r.days_late = (slot["on"] - _d(r.week_start_date)).days
			r.variance_units = r.actual_units - planned
			r.state = ("Short" if r.actual_units < planned
			           else "Over" if r.actual_units > planned else "Arrived")
		else:
			r.actual_units = 0
			r.actual_on = None
			r.recorded_from = None
			r.days_late = 0
			r.variance_units = 0
			r.state = _unreported(_d(r.week_start_date), cutoff, "Awaited")

	# ---- hand-overs to the farm
	for r in doc.weeks:
		r.baseline_plants = cint(r.plants_to_stick)
	# Two sticking weeks can hand over in the same week, so the same split
	shared_w = _share(doc.weeks, hits["weeks"], lambda r: _d(r.deliver_on),
	                  lambda r: cint(r.baseline_plants))
	for r in doc.weeks:
		when = _d(r.deliver_on)
		slot = hits["weeks"].get(when) if when else None
		mine = shared_w.get(id(r))
		promised = cint(r.baseline_plants)
		if slot:
			r.actual_plants = cint(mine["plants"])
			r.actual_on = slot["on"]
			r.recorded_from = ", ".join(sorted(slot["from"]))
		else:
			r.actual_plants = 0
			r.actual_on = None
			r.recorded_from = None
		# A week is closed when something was recorded for it, or when the unit
		is_closed = bool(slot) or bool(cutoff and when and when <= cutoff)
		r.state = ("Delivered" if slot and r.actual_plants >= promised
		           else "Part" if slot
		           else "Missed" if is_closed
		           else _unreported(when, cutoff, "To Come"))
		r.variance_plants = (r.actual_plants - promised) if is_closed else 0

	hits["behind"] = [r.deliver_on for r in doc.weeks if r.state == "Not Reported"]
	return {"bundle": bundle, "hits": hits}


def reported_to(bundle, today=None):
	"""How far the unit has actually reported, which is not the same as today."""
	today = today or getdate(nowdate())
	dates = [_d(a["date"]) for a in bundle["rows"]
	         if a["counted"] and a["event"] != UPLIFT]
	if not dates:
		return None
	return min(max(dates), today)


def _unreported(when, cutoff, if_future):
	"""A week nobody has reported on yet, told apart from one still to come."""
	today = getdate(nowdate())
	if when and when < today and (not cutoff or when > cutoff):
		return "Not Reported"
	return if_future


def _share(rows, slots, key_of, weight_of):
	"""Give each row its part of the pool its key collected."""
	groups = {}
	for r in rows:
		k = key_of(r)
		if k in slots:
			groups.setdefault(k, []).append(r)

	out = {}
	for k, members in groups.items():
		slot = slots[k]
		weights = [max(0, weight_of(r)) for r in members]
		units = apportion(cint(slot["units"]), weights)
		plants = apportion(cint(slot["plants"]), weights)
		for r, u, p in zip(members, units, plants):
			out[id(r)] = {"units": u, "plants": p}
	return out


# ------------------------------------------------------------------ re-plan


def uplifts(doc):
	"""Accepted re-plan cover, by the week it was added to."""
	if not (doc.variety and season_year(doc.season_start_year)):
		return {}
	out = {}
	for a in frappe.get_all(
			"Summer Flower Propagation Actual",
			filters={"variety": doc.variety,
			         "season_start_year": season_year(doc.season_start_year),
			         "event": UPLIFT, "docstatus": 1},
			fields=["against_week", "plants", "name"]):
		if not a.against_week:
			continue
		slot = out.setdefault(_d(a.against_week), {"plants": 0, "names": []})
		slot["plants"] += cint(a.plants)
		slot["names"].append(a.name)
	return out


# ------------------------------------------------------------ from the app
def _app_installed():
	return bool(frappe.db.table_exists("Propagation Batch")
	            and frappe.db.table_exists("Plant Consignment"))


@frappe.whitelist()
def app_actuals(plan):
	"""Everything the propagation app recorded for one propagation plan:
	arrivals, batches put on the bench, deaths and dispatches to the farm."""
	doc = frappe.get_doc("Summer Flower Propagation Plan", plan)
	doc.check_permission("read")
	if not _app_installed():
		return {"installed": 0}

	cons = frappe.get_all("Plant Consignment",
	                      filters={"propagation_plan": doc.name, "docstatus": 1},
	                      fields=["name", "consignment", "arrival_date", "supplier", "form",
	                              "qty_received", "qty_accepted", "qty_rejected", "status"],
	                      order_by="arrival_date")
	# Arrivals checked in with no plan named belong here if this is the plan
	# for that variety, at that unit, covering that date.
	from upande_summer_flowers.summer_flowers.propagation_feed import _plan_for

	for c in frappe.get_all("Plant Consignment",
	                        filters={"variety": doc.variety, "docstatus": 1,
	                                 "propagation_plan": ["in", ["", None]]},
	                        fields=["name", "consignment", "arrival_date", "supplier", "form",
	                                "qty_received", "qty_accepted", "qty_rejected", "status",
	                                "warehouse"]):
		if _plan_for(doc.variety, unit=c.warehouse, on=c.arrival_date) == doc.name:
			cons.append(c)
	cons.sort(key=lambda c: str(c.arrival_date or ""))
	cnames = [c.name for c in cons]
	bf = {"docstatus": 1}
	batches = frappe.get_all("Propagation Batch", filters=dict(bf, propagation_plan=doc.name),
	                         fields=["name"], pluck="name")
	if cnames:
		batches += frappe.get_all("Propagation Batch",
		                          filters=dict(bf, plant_consignment=["in", cnames]), pluck="name")
	batches = sorted(set(batches))
	brows = frappe.get_all("Propagation Batch", filters={"name": ["in", batches or [""]]},
	                       fields=["name", "start_date", "current_stage", "plant_consignment",
	                               "total_cuttings_received", "total_cuttings_actual",
	                               "total_mortality", "total_survived", "total_dispatched",
	                               "success_rate"],
	                       order_by="start_date")
	deaths = frappe.get_all("Daily Propagation Log",
	                        filters={"propagation_batch": ["in", batches or [""]],
	                                 "mortality_today": [">", 0], "docstatus": ["<", 2]},
	                        fields=["log_date", "mortality_today"]) if batches else []
	sends = frappe.get_all("Seedling Dispatch",
	                       filters={"propagation_batch": ["in", batches or [""]], "docstatus": 1},
	                       fields=["name", "dispatch_date", "qty_dispatched", "farm",
	                               "target_greenhouse", "propagation_batch"],
	                       order_by="dispatch_date") if batches else []

	weeks = {}

	def add(d, key, n):
		if not d or not n:
			return
		w = weeks.setdefault(_iso(d), {"week": _iso(d), "arrived": 0, "put_in": 0,
		                               "died": 0, "to_farm": 0})
		w[key] += cint(n)

	for c in cons:
		add(c.arrival_date, "arrived", c.qty_accepted or c.qty_received)
	for b in brows:
		add(b.start_date, "put_in", b.total_cuttings_actual or b.total_cuttings_received)
	for x in deaths:
		add(x.log_date, "died", x.mortality_today)
	for s in sends:
		add(s.dispatch_date, "to_farm", s.qty_dispatched)

	died = sum(cint(b.total_mortality) for b in brows)
	return {
		"installed": 1,
		"totals": {
			"arrived": sum(cint(c.qty_accepted or c.qty_received) for c in cons),
			"rejected": sum(cint(c.qty_rejected) for c in cons),
			"put_in": sum(cint(b.total_cuttings_actual or b.total_cuttings_received) for b in brows),
			"died": died,
			"standing": sum(max(0, cint(b.total_survived) - cint(b.total_dispatched)) for b in brows),
			"to_farm": sum(cint(b.total_dispatched) for b in brows),
			"planned_in": sum(cint(r.units) for r in doc.intake),
			"planned_out": sum(cint(r.plants_to_stick) for r in doc.weeks),
		},
		"consignments": cons,
		"batches": brows,
		"dispatches": sends,
		"weeks": [weeks[k] for k in sorted(weeks)],
	}
