"""Everything a production plan says, in the order the material moves.

One payload for the plan's Overview page and for the planning dashboard, so
the two always tell the same story: how the material is bought (halves,
deliveries, suppliers), how it is raised (route stages, losses, lifts), when
it is planted, and what it cuts against the demand.

Nothing here is specific to a crop. The stages, losses, lifts and flush curve
are read off the plan's protocol version, so a seed crop, a rooted cutting, a
TC crop and a crop cut from its own mother stock all come out of the same code.
"""

import math

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, getdate, nowdate

from upande_summer_flowers.summer_flowers import supply_cycles as sc


def _week_label(d):
	if not d:
		return ""
	d = getdate(d)
	y, w, _x = d.isocalendar()
	return "%s-W%02d" % (y, w)


def _chains(v):
	"""Each way the material comes in: its share and its stages in order.

	Most crops have one. A crop bought partly as TC and partly as roots has
	two, each with its own stages, losses and timing."""
	from upande_summer_flowers.summer_flowers import crop_protocol as cp

	out = []
	for chain in cp.route_chains(v):
		stages = [{
			"stage": st.stage,
			"weeks": cint(st.get("weeks")),
			"loss_pct": flt(st.get("loss_pct")),
			"bought": cint(st.get("is_purchase")),
			"standing": cint(st.get("is_standing")),
		} for st, _steps in chain]
		out.append({"share_pct": flt(chain[0][0].get("share_pct")) if chain else 0.0,
		            "stages": stages})
	if len(out) == 1:
		out[0]["share_pct"] = 100.0
	return out


def _survival_from(route, start):
	"""What survives from the stage at `start` to a standing plant."""
	keep = 1.0
	for r in route[start:]:
		keep *= 1.0 - r["loss_pct"] / 100.0
	return keep


def _lifts(v, stages=None):
	"""The lifts of one way in: the rows whose route names its stages."""
	rows_in = list(v.get("lifts") or [])
	if stages:
		def belongs(r):
			route = str(r.get("route") or "").strip()
			if not route:
				return False
			parts = [x.strip() for x in route.split("\u2192")]
			if parts == stages:
				return True
			# Lift rows are often named in words ("TC to propagation",
			# "Bought as roots"): they belong to the way whose bought stage
			# they name.
			entry = (stages[0] or "").lower()
			return bool(entry) and entry in route.lower()
		mine = [r for r in rows_in if belongs(r)]
		if mine:
			rows_in = mine
		elif any(r.get("route") for r in rows_in):
			rows_in = [r for r in rows_in if not r.get("route")] or rows_in[:0]
	rows = [{"lift_no": cint(r.get("lift_no")) or i + 1,
	         "weeks_after": cint(r.get("weeks_after_arrival")),
	         "share_pct": flt(r.get("share_pct"))}
	        for i, r in enumerate(rows_in)]
	total = sum(r["share_pct"] for r in rows)
	if not rows or total <= 0:
		return []
	for r in rows:
		r["share_pct"] = round(r["share_pct"] * 100.0 / total, 2)
	return sorted(rows, key=lambda r: r["weeks_after"])


def waves_for(v, supplier=None):
	"""How this supplier hands a delivery over, in lifts -- its own pattern from
	Summer Flower Settings where it has one, else the protocol's. The same
	source the plantings are drawn from, so every table lifts the same way."""
	from upande_summer_flowers.summer_flowers import tc_supply as ts
	from upande_summer_flowers.summer_flowers.doctype.summer_flower_production_plan.summer_flower_production_plan import (
		_entry_stage_of,
	)
	from upande_summer_flowers.summer_flowers.route_ways import LIFT_FORM

	try:
		form = LIFT_FORM.get(_entry_stage_of(v)) or "Tissue Culture"
		rows = ts.handover_for(form, supplier or None, 0, v) or []
	except Exception:
		rows = []
	return [{"lift_no": i + 1, "weeks_after": cint(w), "share_pct": round(flt(sh) * 100, 2)}
	        for i, (w, sh) in enumerate(rows)]


def _picks(doc):
	"""The suppliers the plan has chosen, with their shares and cycles."""
	seen = {}
	for r in doc.get("plan_supply") or []:
		if r.supplier and r.supplier not in seen:
			seen[r.supplier] = {"supplier": r.supplier, "share_pct": flt(r.share_pct),
			                    "cycle_weeks": cint(r.get("cycle_count")),
			                    "lead_weeks": cint(r.lead_weeks)}
	return list(seen.values())


@frappe.whitelist()
def plan_overview(plan, with_cutting=True, multiplications=None, tc=None, line=None):
	doc = frappe.get_doc("Summer Flower Production Plan", plan)
	frappe.has_permission("Summer Flower Production Plan", "read", doc, throw=True)
	out = {"plan": doc.name, "variety": doc.variety, "farm": doc.farm,
	       "season": doc.season or doc.season_start_year, "status": doc.status,
	       "docstatus": doc.docstatus, "protocol": doc.protocol,
	       "supply_mode": doc.get("supply_mode") or "In two halves",
	       "today": _week_label(nowdate())}
	if not doc.protocol:
		out["empty"] = _("This plan has no protocol version, so there is nothing to show.")
		return out
	v = frappe.get_cached_doc("Crop Protocol Version", doc.protocol)

	chains = _chains(v)
	for c in chains:
		c["entry"] = next((i for i, r in enumerate(c["stages"]) if r["bought"]), None)
		c["survival"] = round(_survival_from(c["stages"], c["entry"] or 0), 4)
		c["lifts"] = _lifts(v, [x["stage"] for x in c["stages"]])
	main = chains[0] if chains else {"stages": [], "entry": None, "survival": 1.0, "lifts": []}
	route, entry, survive = main["stages"], main["entry"], main["survival"]
	from upande_summer_flowers.summer_flowers import root_line as rl

	try:
		per_unit = flt(rl.plants_per_unit_at_plant(v)) or 1.0
	except Exception:
		per_unit = 1.0
	from upande_summer_flowers.summer_flowers.doctype.summer_flower_production_plan.summer_flower_production_plan import (
		_cut_from_a_pool,
	)

	pooled = bool(_cut_from_a_pool(v))
	lifts = main["lifts"]
	curve = sorted(v.flush_offsets() or [], key=lambda o: o[0])
	out["route"] = route
	out["ways"] = [{"share_pct": c["share_pct"], "stages": c["stages"],
	                "buy_stage": c["stages"][c["entry"]]["stage"] if c["entry"] is not None else None,
	                "survival": c["survival"], "lifts": c["lifts"]} for c in chains]
	out["buy_stage"] = route[entry]["stage"] if entry is not None else None
	out["bought"] = entry is not None
	out["pooled"] = pooled
	out["survival"] = round(survive, 4)
	out["plants_per_unit"] = round(per_unit, 4)
	out["lifts"] = lifts
	out["flush"] = [{"weeks_after_planting": cint(o), "stems_per_plant": flt(s)}
	                for o, s in curve]
	out["stems_per_plant_life"] = round(sum(flt(s) for _o, s in curve), 3)

	# ---- buying: halves, suppliers, deliveries ------------------------------
	picks = _picks(doc)
	shares = [p["share_pct"] for p in picks] or None
	cycles = [p["cycle_weeks"] for p in picks] or None
	prop = {}
	if out["bought"]:
		try:
			prop = sc.proposal(doc, v, shares=shares, cycles=cycles) or {}
		except Exception:
			frappe.log_error(frappe.get_traceback(), "Plan overview proposal %s" % doc.name)
			prop = {}
	named = prop.get("named_houses") or []
	houses = cint(prop.get("houses")) or len(picks) or 1
	suppliers = []
	for h in range(houses):
		p = picks[h] if h < len(picks) else {}
		n = named[h] if h < len(named) else {}
		suppliers.append({
			"supplier": p.get("supplier") or n.get("label") or n.get("supplier")
			            or _("Supplier {0}").format(h + 1),
			"share_pct": flt(p.get("share_pct") or n.get("share_pct")
			                 or (100.0 / houses)),
			"cycle_weeks": cint((prop.get("cycles_by_house") or [0] * houses)[h]
			                    if h < len(prop.get("cycles_by_house") or []) else 0),
			"lead_weeks": cint(p.get("lead_weeks") or n.get("lead_weeks")
			                   or prop.get("lead_weeks")),
			"named": bool(p.get("supplier") or n.get("supplier")),
		})
	units = lambda plants: int(math.ceil(flt(plants) / per_unit - 1e-9)) if plants else 0
	halves = []
	for hf in prop.get("halves") or []:
		halves.append({
			"label": hf.get("label"), "from": hf.get("from"), "to": hf.get("to"),
			"plants": cint(hf.get("plants")), "units": units(hf.get("plants")),
			"deliveries": cint(hf.get("deliveries")),
			"per_delivery_units": units(hf.get("per_delivery")),
			"agreed": cint(hf.get("agreed")),
			"per_supplier": [{"deliveries": cint(x.get("deliveries")),
			                  "per_delivery_plants": cint(x.get("per_delivery")),
			                  "per_delivery_units": units(x.get("per_delivery"))}
			                 for x in (hf.get("per_house") or [])],
		})
	deliveries = []
	for r in prop.get("rows") or []:
		parts = [{"supplier": suppliers[h]["supplier"] if h < len(suppliers) else "",
		          "plants": cint(q), "units": units(q)}
		         for h, q in enumerate(r.get("split") or []) if cint(q)]
		deliveries.append({
			"no": r.get("no"), "order_by": r.get("order_by"), "arrives": r.get("arrives"),
			"first_planting": r.get("week"), "half": r.get("half"),
			"plants": cint(r.get("plants")), "units": units(r.get("plants")),
			"past": cint(r.get("past")), "suppliers": parts,
			"lifts": [{"lift_no": L.get("lift_no"), "share_pct": L.get("share_pct"),
			           "week": L.get("week"), "plants": cint(L.get("plants"))}
			          for L in (r.get("lifts") or [])],
		})
	# Once a supply is saved, its consignments ARE the buying: show them, not a
	# fresh proposal worked from the plantings they produced.
	saved = [c for c in (doc.get("plan_consignments") or []) if c.get("lands_week")]
	if saved:
		deliveries, halves, suppliers = _from_saved(saved, lifts, suppliers, per_unit, v)
	out["suppliers"] = suppliers
	out["propagators"] = propagators(doc)
	out["halves"] = halves
	out["deliveries"] = deliveries
	out["supply_source"] = "saved" if saved else "proposed"
	out["supply_agreed"] = cint(doc.get("supply_confirmed"))
	out["second_half_revisable_until"] = None
	if len(halves) > 1 and deliveries:
		first_h2 = next((d for d in deliveries if cint(d.get("half")) == 2), None)
		lead = max([s["lead_weeks"] for s in suppliers] or [0])
		if first_h2 and first_h2.get("arrives"):
			at = sc._week_monday(first_h2["arrives"])
			if at:
				out["second_half_revisable_until"] = _week_label(add_days(at, -7 * lead))
	out["totals"] = {
		"plants_to_plant": cint(prop.get("plants")),
		"plants_bought": (sum(d["plants"] for d in deliveries) if saved
		                  else cint(prop.get("plants_bought"))),
		"units_to_buy": (sum(d["units"] for d in deliveries) if saved
		                 else units(prop.get("plants_bought"))),
		"deliveries": len(deliveries),
		"past_deliveries": sum(1 for d in deliveries if d.get("past")),
	}

	# ---- planting ----------------------------------------------------------
	plantings = {}
	for b in doc.get("plan_blocks") or []:
		if not cint(b.is_new_planting) or not b.get("planting_date"):
			continue
		wk = _week_label(b.planting_date)
		p = plantings.setdefault(wk, {"week": wk, "date": str(getdate(b.planting_date)),
		                              "plants": 0, "plants_to_plant": 0, "area_sqm": 0.0,
		                              "blocks": [], "too_late": 0, "not_placed": 0,
		                              "first_harvest": None})
		p["plants"] += cint(b.plants)
		p["plants_to_plant"] += cint(b.get("plants_to_plant")) or cint(b.plants)
		p["area_sqm"] += flt(b.net_area_ha) * 10000.0
		if b.block and b.block not in p["blocks"]:
			p["blocks"].append(b.block)
		p["too_late"] = p["too_late"] or cint(b.get("too_late"))
		p["not_placed"] = p["not_placed"] or cint(b.get("not_placed"))
		if b.get("first_harvest_year") and b.get("first_harvest_week"):
			p["first_harvest"] = "%s-W%02d" % (b.first_harvest_year, cint(b.first_harvest_week))
	out["plantings"] = [plantings[k] for k in sorted(plantings)]

	# ---- harvest against demand ---------------------------------------------
	weeks = []
	for w in sorted(doc.get("plan_weeks") or [], key=lambda r: (r.year, r.week_no)):
		weeks.append({"week": "%s-W%02d" % (w.year, cint(w.week_no)),
		              "demand": cint(w.demand_stems), "production": cint(w.production_stems),
		              "on_time": cint(w.get("on_time_production_stems"))})
	out["weeks"] = weeks
	out["months"] = [{"label": "%s %s" % ((m.month_name or "")[:3], m.year),
	                  "demand": cint(m.demand_stems), "production": cint(m.production_stems)}
	                 for m in sorted(doc.get("plan_months") or [],
	                                 key=lambda r: (r.year, cint(r.month)))]
	short_w = [w for w in weeks if w["production"] < w["demand"]]
	out["figures"] = {
		"stems_short": sum(w["demand"] - w["production"] for w in short_w),
		"stems_over": sum(max(0, w["production"] - w["demand"]) for w in weeks),
		"demand": cint(doc.total_demand_stems), "production": cint(doc.total_production_stems),
		"coverage_pct": round(flt(doc.coverage_pct), 1),
		"on_time_pct": round(flt(doc.get("on_time_coverage_pct")), 1),
		"weeks_short": cint(doc.weeks_in_deficit),
		"plants": cint(doc.new_plants_required),
		"area_sqm": round(sum(flt(b.net_area_ha) for b in (doc.get("plan_blocks") or [])
		                      if cint(b.is_new_planting)) * 10000.0, 1),
		"earliest_planting": str(doc.get("earliest_planting_date") or "") or None,
		"too_late_plantings": cint(doc.get("too_late_plantings")),
		"not_placed": cint(doc.plantings_not_placed),
	}

	# ---- one delivery followed from arrival to its first cuts ---------------
	# A crop cut from its own mother stock: the TC builds the stock, it is not planted.
	first_sup = ((deliveries[0].get("suppliers") or [{}])[0].get("supplier")
	             if deliveries else None)
	ex_lifts = (waves_for(v, first_sup) if first_sup else []) or lifts
	out["example"] = (None if pooled else
	                  _follow_one(deliveries, ex_lifts, survive, per_unit, curve, route, entry))

	# ---- the key dates ------------------------------------------------------
	def first(seq, key):
		vals = [x.get(key) for x in seq if x.get(key)]
		return min(vals) if vals else None

	def last(seq, key):
		vals = [x.get(key) for x in seq if x.get(key)]
		return max(vals) if vals else None

	cut = [w for w in weeks if w["production"]]
	out["milestones"] = [
		{"label": _("First order"), "week": first(deliveries, "order_by")},
		{"label": _("First delivery arrives"), "week": first(deliveries, "arrives")},
		{"label": _("First planting"), "week": first(out["plantings"], "week")},
		{"label": _("Season's first harvest"), "week": cut[0]["week"] if cut else None},
		{"label": _("Last delivery arrives"), "week": last(deliveries, "arrives")},
		{"label": _("Last planting"), "week": last(out["plantings"], "week")},
		{"label": _("Season's last harvest"), "week": cut[-1]["week"] if cut else None},
	]
	out["years"] = _years(out)
	from upande_summer_flowers.summer_flowers.doctype.summer_flower_production_plan.summer_flower_production_plan import (
		establishment,
	)

	# The share of what is planted that stands once it has established.
	out["establishment"] = establishment(v)
	out["motherstock"] = _cutting_plan(doc, multiplications, tc, line) if pooled and cint(with_cutting) else None
	return out


def _cutting_plan(doc, multiplications=None, tc=None, line=None):
	"""For a crop cut from its own mothers: week by week, what to cut and where it goes.

	Worked out fresh from the motherstock line, on the TC quantity its
	Motherstock Plan has agreed, and not saved. Given a number of
	multiplications, the line is worked out for that instead (TC re-sized to
	it), so the form can show what another choice would do before agreeing it."""
	from upande_summer_flowers.summer_flowers import propagation_solver as ps

	ms = "Summer Flower Motherstock Plan"
	# A later line (season beyond one line's life) is tried on its own; line 1
	# and the header stay as agreed.
	line = cint(line) or 1
	later = None
	if line > 1:
		later = (cint(tc) or None, cint(multiplications) if multiplications not in (None, "") else None, 0)
		multiplications, tc = None, None
	trying = multiplications not in (None, "") or cint(tc) > 0
	derived = None
	try:
		name = frappe.db.get_value(ms, {"production_plan": doc.name}, "name")
		m = frappe.get_doc(ms, name) if name else frappe.new_doc(ms)
		agreed = cint(m.multiplications) if name else None
		agreed_tc = cint(m.tc_to_order) if name else None
		m.production_plan = doc.name
		if later and (later[0] or later[1] is not None):
			# Keep what line 2+ already had agreed unless this is that line.
			m.flags.sf_line_choice = {line: later}
		if cint(tc) > 0:
			# A TC figure typed in: buy that many, and multiply as often as it
			# takes to still reach the peak (line 1's stretch of the season).
			m.tc_to_order = cint(tc)
			if multiplications in (None, ""):
				wins = ps.line_windows(doc)
				with ps.in_window(doc, wins[0] if len(wins) > 1 else None):
					derived = ps.multiplications_for_tc(doc, cint(tc))
				multiplications = cint(derived["needed"]) if derived else None
			if multiplications not in (None, ""):
				m.multiplications = cint(multiplications)
		elif trying:
			m.multiplications = cint(multiplications)
			m.tc_to_order = 0
		m.rebuild()
	except Exception:
		frappe.clear_last_message()
		frappe.log_error(frappe.get_traceback(), "Plan overview cutting plan %s" % doc.name)
		return None
	rows = []
	# Every week of the line is shown: a mother keeps cutting for its whole life
	# whether or not the field wants the cuttings. Generation 1 is the TC; each
	# later generation is a multiplication round, M1, M2 ...
	def label(g):
		g = (g or "").strip()
		line = ""
		if g[:1] == "L" and "-" in g:
			line, g = g[1:].split("-", 1)
			line = "Line %s " % line
		n = cint(g[1:]) if g[:1] == "G" else 0
		return line + ("TC" if n == 1 else ("M%d" % (n - 1) if n > 1 else g))

	# What the line hands the farm, keyed by the week it is planted: a cutting
	# for the field roots and hardens before it goes in the ground.
	from upande_summer_flowers.summer_flowers.doctype.summer_flower_production_plan.summer_flower_production_plan import (
		field_cutting_weeks,
	)
	_v = frappe.get_cached_doc("Crop Protocol Version", doc.protocol)
	_fw = field_cutting_weeks(_v)
	# Kept as the share of that week's need the line meets, so the planting
	# table applies it to its own plants-to-plant figure.
	by_planting, _got = {}, {}
	for r in m.get("schedule") or []:
		if cint(r.to_field) or cint(r.demand):
			wk = _week_label(add_days(getdate(r.week_start), 7 * _fw))
			g = _got.setdefault(wk, [0, 0])
			g[0] += cint(r.to_field); g[1] += cint(r.demand)
	for wk, (got, need) in _got.items():
		by_planting[wk] = round(min(1.0, got / float(need)), 4) if need else 1.0

	prev_gens, prev_mothers = [], 0
	for r in m.get("schedule") or []:
		field, mult = cint(r.to_field), cint(r.to_multiplication)
		mothers, cut = cint(r.mothers_standing), cint(r.cuttings_cut)
		gens = [g.strip() for g in (r.generations_live or "").split(",") if g.strip()]
		if not (mothers or field or mult or cint(r.demand)):
			prev_gens, prev_mothers = gens, mothers
			continue
		new = [label(g) for g in gens if g not in prev_gens]
		joined = mothers - prev_mothers if new and mothers > prev_mothers else 0
		rows.append({"week": _week_label(r.week_start), "mothers": mothers,
		             "standing": " + ".join(label(g) for g in gens),
		             "joins": (", ".join(new) if joined else ""), "joined": joined,
		             "to_field": field, "to_multiplication": mult, "cut": cut,
		             "full_pct": round(100.0 * cut / mothers) if mothers else 0,
		             "spare": cint(r.cuttings_spare),
		             "needed": cint(r.demand), "short": cint(r.shortfall),
		             "removed": cint(r.mothers_removed)})
		prev_gens, prev_mothers = gens, mothers
	v = frappe.get_cached_doc("Crop Protocol Version", doc.protocol)
	return {"motherstock_plan": name, "tc": cint(m.tc_to_order),
	        "multiplications": cint(m.multiplications),
	        "agreed_multiplications": agreed, "trying": trying,
	        "agreed_tc": agreed_tc, "typed_tc": cint(tc) or None,
	        "trying_line": line if later and (later[0] or later[1] is not None) else None,
	        "beyond_protocol": bool(derived and derived.get("beyond_protocol")),
	        "lines": [{"line": cint(l.line_no), "from": l.from_week, "to": l.to_week,
	                   "tc": cint(l.tc_to_order), "multiplications": cint(l.multiplications),
	                   "order_by": _week_label(l.order_by_date) if l.order_by_date else None,
	                   "tc_arrives": _week_label(l.tc_arrival_date) if l.tc_arrival_date else None,
	                   "first_cut": _week_label(l.first_cut_date) if l.first_cut_date else None,
	                   "cleared": _week_label(l.line_end_date) if l.line_end_date else None,
	                   "weeks_met": cint(l.weeks_met), "weeks": cint(l.weeks_required),
	                   "short": cint(l.shortfall), "set_by_hand": cint(l.set_by_hand)}
	                  for l in (m.get("lines") or [])],
	        "by_planting": by_planting,
	        "max_cycles": cint(v.max_multiplication_cycles) or ps.max_multiplications(),
	        "ramp": v.get("ramp_profile") or "",
	        "tc_arrives": _week_label(m.tc_arrival_date) if m.tc_arrival_date else None,
	        "first_cut": _week_label(m.first_cut_date) if m.first_cut_date else None,
	        "cleared": _week_label(m.line_end_date) if m.line_end_date else None,
	        "peak_mothers": cint(m.peak_pool), "short": cint(m.shortfall),
	        "weeks": rows}


def _kind(who):
	"""unit, outside, or blank for a delivery left to the shares."""
	if not who:
		return ""
	return "unit" if cint(frappe.db.get_value("Warehouse", who, "custom_sf_is_propagation_unit")) else "outside"


def propagators(doc):
	"""Who can raise a delivery: our own propagation units, then the outside
	propagators named under Who propagates on the plan."""
	names = []
	if frappe.db.has_column("Warehouse", "custom_sf_is_propagation_unit"):
		names += frappe.get_all("Warehouse", filters={"custom_sf_is_propagation_unit": 1},
		                        pluck="name", order_by="name")
	for r in doc.get("plan_raisers") or []:
		if r.party and r.party not in names:
			names.append(r.party)
	for c in doc.get("plan_consignments") or []:
		if c.get("propagated_by") and c.propagated_by not in names:
			names.append(c.propagated_by)
	return names


def _monday(week):
	"""The Monday of an ISO week written 2026-W37."""
	import datetime

	try:
		y, w = week.split("-W")
		return datetime.date.fromisocalendar(int(y), int(w), 1)
	except (ValueError, AttributeError):
		return None


def _years(out):
	"""The calendar years the plan's weeks fall in, each as {label, from, to}."""
	seen = set()
	for r in out.get("deliveries") or []:
		seen.update(w for w in (r.get("order_by"), r.get("arrives")) if w)
		seen.update(L.get("week") for L in (r.get("lifts") or []) if L.get("week"))
	seen.update(p.get("week") for p in out.get("plantings") or [] if p.get("week"))
	seen.update(w.get("week") for w in out.get("weeks") or [] if w.get("week"))
	years = sorted({str(w).split("-W")[0] for w in seen if "-W" in str(w)})
	return [{"label": y, "from": "%s-W01" % y, "to": "%s-W53" % y} for y in years]


def _from_saved(saved, lifts, suppliers, per_unit, v=None):
	"""Deliveries, halves and suppliers read off the saved consignments."""
	today = getdate(nowdate())
	default = lifts or [{"lift_no": 1, "weeks_after": 0, "share_pct": 100.0}]
	by_house = {}
	names = []
	for c in saved:
		if c.supplier and c.supplier not in names:
			names.append(c.supplier)
	known = {s["supplier"]: s for s in suppliers}
	sup = [known.get(n) or {"supplier": n, "share_pct": 0, "cycle_weeks": 0,
	                        "lead_weeks": 0, "named": True} for n in names]
	rows = []
	for c in sorted(saved, key=lambda x: (sc._week_monday(x.lands_week) or today, x.supplier or "")):
		if c.supplier not in by_house:
			by_house[c.supplier] = (waves_for(v, c.supplier) if v else []) or default
		waves = by_house[c.supplier]
		first_after = min(w["weeks_after"] for w in waves)
		planted = sc._week_monday(c.lands_week)
		arrives = add_days(planted, -7 * first_after) if planted else None
		order = sc._week_monday(c.order_week) if c.order_week else None
		plants = cint(c.plants)
		given, parts = 0, []
		for i, w in enumerate(waves):
			got = plants - given if i == len(waves) - 1 else int(round(plants * w["share_pct"] / 100.0))
			given += got
			parts.append({"lift_no": w["lift_no"], "share_pct": w["share_pct"], "plants": got,
			              "week": _week_label(add_days(planted, 7 * (w["weeks_after"] - first_after)))
			              if planted else None})
		units = cint(c.units) or int(math.ceil(plants / per_unit - 1e-9))
		rows.append({"no": len(rows) + 1, "row": c.name, "by_hand": cint(c.get("by_hand")),
		             "propagated_by": c.get("propagated_by") or "",
		             "propagator_kind": _kind(c.get("propagated_by")),
		             "order_by": c.order_week, "arrives": _week_label(arrives),
		              "first_planting": c.lands_week, "plants": plants, "units": units,
		              "past": 1 if order and order < today else 0,
		              "suppliers": [{"supplier": c.supplier, "plants": plants, "units": units}],
		              "lifts": parts, "_at": arrives})
	halves = []
	if rows:
		periods = sc.half_year_periods(rows[0]["_at"], rows[-1]["_at"])
		edges = [p[0] for p in periods]
		for n, (lo, label) in enumerate(periods):
			hi = edges[n + 1] if n + 1 < len(edges) else None
			mine = [r for r in rows if getdate(r["_at"]) >= getdate(lo) and (hi is None or getdate(r["_at"]) < getdate(hi))]
			if not mine:
				continue
			for r in mine:
				r["half"] = len(halves) + 1
			per = []
			for s in sup:
				ds = [r for r in mine if r["suppliers"][0]["supplier"] == s["supplier"]]
				per.append({"deliveries": len(ds),
				            "per_delivery_units": int(round(sum(r["units"] for r in ds) / len(ds))) if ds else 0,
				            "per_delivery_plants": int(round(sum(r["plants"] for r in ds) / len(ds))) if ds else 0})
			units = sum(r["units"] for r in mine)
			halves.append({"label": label, "from": _week_label(min(r["_at"] for r in mine)),
			               "to": _week_label(max(r["_at"] for r in mine)),
			               "plants": sum(r["plants"] for r in mine), "units": units,
			               "deliveries": len(mine),
			               "per_delivery_units": int(round(units / len(mine))),
			               "agreed": 1, "per_supplier": per})
	# A half carrying only a sliver of the season is ordered with the half
	# next to it, as the proposal does.
	total = sum(h["units"] for h in halves) or 0
	while len(halves) > 1 and total:
		small = [n for n, h in enumerate(halves) if h["units"] < sc.SMALL_HALF_SHARE * total]
		if not small:
			break
		n = small[0]
		k = n + 1 if n + 1 < len(halves) else n - 1
		lo, hi = min(n, k), max(n, k)
		a, b = halves[lo], halves[hi]
		mine = [r for r in rows if r.get("half") in (lo + 1, hi + 1)]
		units = a["units"] + b["units"]
		per = []
		for i, s in enumerate(sup):
			ds = [r for r in mine if r["suppliers"][0]["supplier"] == s["supplier"]]
			per.append({"deliveries": len(ds),
			            "per_delivery_units": int(round(sum(r["units"] for r in ds) / len(ds))) if ds else 0,
			            "per_delivery_plants": int(round(sum(r["plants"] for r in ds) / len(ds))) if ds else 0})
		merged = {"label": "%s + %s" % (a["label"], b["label"]), "from": a["from"], "to": b["to"],
		          "plants": a["plants"] + b["plants"], "units": units,
		          "deliveries": a["deliveries"] + b["deliveries"],
		          "per_delivery_units": int(round(units / ((a["deliveries"] + b["deliveries"]) or 1))),
		          "agreed": 1, "per_supplier": per}
		halves[lo:hi + 1] = [merged]
		for r in rows:
			if r.get("half") and r["half"] > lo + 1:
				r["half"] -= 1
	for r in rows:
		r.pop("_at", None)
	return rows, halves, sup


def _follow_one(deliveries, lifts, survive, per_unit, curve, route, entry):
	"""The first delivery: how its units become plants and then stems."""
	if not deliveries:
		return None
	d = deliveries[0]
	tc = cint(d.get("units"))
	if not tc:
		return None
	waves = lifts or [{"lift_no": 1, "weeks_after": 0, "share_pct": 100.0}]
	first_after = min(w["weeks_after"] for w in waves)
	start = sc._week_monday(d.get("first_planting"))
	stages = route[(entry or 0) + 1:]
	rows, given = [], 0
	for i, w in enumerate(waves):
		share = w["share_pct"] / 100.0
		got = tc - given if i == len(waves) - 1 else int(round(tc * share))
		given += got
		after = []
		q = float(got)
		for st in stages:
			q *= 1.0 - st["loss_pct"] / 100.0
			after.append({"stage": st["stage"], "plants": int(round(q))})
		rows.append({"lift_no": w["lift_no"], "share_pct": w["share_pct"],
		             "planted": _week_label(add_days(start, 7 * (w["weeks_after"] - first_after)))
		             if start else None,
		             "offset": w["weeks_after"] - first_after,
		             "units": got, "after": after,
		             "standing": int(round(got * survive))})
	cuts = []
	if curve and start:
		weeks_out = {}
		for r in rows:
			for off, spp in curve:
				k = cint(off) + r["offset"]
				weeks_out.setdefault(k, [0.0] * len(rows))
				weeks_out[k][rows.index(r)] += r["standing"] * flt(spp)
		for k in sorted(weeks_out)[:6]:
			parts = [int(round(x)) for x in weeks_out[k]]
			cuts.append({"week": _week_label(add_days(start, 7 * k)), "by_lift": parts,
			             "stems": sum(parts)})
	life = int(round(sum(r["standing"] for r in rows) * sum(flt(s) for _o, s in curve)))
	return {"delivery": d.get("no"), "arrives": d.get("arrives"), "units": tc,
	        "stages": [s["stage"] for s in stages], "lifts": rows, "cuts": cuts,
	        "standing": sum(r["standing"] for r in rows), "life_stems": life}
