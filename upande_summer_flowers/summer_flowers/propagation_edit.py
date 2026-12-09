"""Who propagates a plan's material, and what they deliver to the farm.

Choosing is all that is asked: an own propagation unit or an outside
propagator. Everything else has a default -- equal shares between those
chosen, the propagator's own lead time and rate per plant -- and their
deliveries to the farm follow the plan's plantings: each planting week,
each propagator hands over its share of that week's plants, started its
lead time before.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt

from upande_summer_flowers.summer_flowers import supply_cycles as sc


def _doc(plan, write=False):
	from upande_summer_flowers.summer_flowers.planning_api import _guard

	_guard()
	doc = frappe.get_doc("Summer Flower Production Plan", plan)
	frappe.has_permission("Summer Flower Production Plan", "write" if write else "read",
	                      doc, throw=True)
	return doc


def _state(doc):
	from upande_summer_flowers.summer_flowers import root_line as rl

	try:
		choices = rl.raising_choices(doc.name) or {}
	except Exception:
		frappe.log_error(frappe.get_traceback(), "raising choices %s" % doc.name)
		choices = {}
	units = [{"name": u["name"], "kind": "unit", "farm": u.get("farm"),
	          "free": cint(u.get("free")), "capacity": cint(u.get("capacity")),
	          "here": cint(u.get("here"))} for u in (choices.get("units") or [])]
	outside = [{"name": p["name"], "kind": "outside", "lead_weeks": cint(p.get("lead_weeks")),
	            "rate": flt(p.get("rate"))} for p in (choices.get("propagators") or [])]
	kinds = {u["name"]: "unit" for u in units}
	kinds.update({p["name"]: "outside" for p in outside})
	chosen = [{"party": r.party, "kind": "outside" if (r.alloc_type or "").startswith("Outside")
	           else "unit", "share_pct": flt(r.share_pct), "plants": cint(r.plants),
	           "rate": flt(r.rate_per_plant), "amount": flt(r.amount),
	           "lead_weeks": cint(r.lead_weeks),
	           "propagation_plan": r.get("propagation_plan"),
	           "plan_status": (frappe.db.get_value("Summer Flower Propagation Plan",
	                                               r.get("propagation_plan"), "status")
	                           if r.get("propagation_plan") else None)}
	          for r in (doc.get("plan_raisers") or [])]
	arrivals = [{"week": a.week_iso, "party": a.party, "plants": cint(a.plants_handed),
	             "standing": cint(a.plants_standing), "start": a.start_week}
	            for a in (doc.get("plan_arrivals") or [])]
	deliveries, propagators = [], []
	if doc.get("plan_consignments") and doc.protocol:
		deliveries, arrivals, propagators = _by_delivery(doc, chosen)
	return {"plan": doc.name, "docstatus": doc.docstatus,
	        "deliveries": deliveries, "propagators": propagators,
	        "plants": sum(cint(b.get("plants_to_plant")) or cint(b.plants)
	                      for b in (doc.get("plan_blocks") or []) if cint(b.is_new_planting)),
	        "units": units, "outside": outside, "chosen": chosen, "arrivals": arrivals,
	        "cost": flt(doc.get("propagation_cost"))}


def _by_delivery(doc, chosen):
	"""Each TC delivery, who propagates it, and what each propagator hands the
	farm week by week as a result. A delivery given to someone is all theirs;
	one left open is split by the shares under Who propagates."""
	from upande_summer_flowers.summer_flowers import plan_overview as po
	from upande_summer_flowers.summer_flowers.doctype.summer_flower_production_plan.summer_flower_production_plan import (
		establishment,
	)

	ov = po.plan_overview(doc.name, with_cutting=False)
	units = set(frappe.get_all("Warehouse", filters={"custom_sf_is_propagation_unit": 1}, pluck="name"))
	est = flt(establishment(frappe.get_cached_doc("Crop Protocol Version", doc.protocol))) or 1.0
	shares = [(c["party"], flt(c["share_pct"]) / 100.0) for c in chosen if flt(c["share_pct"])]
	rows, out = [], {}
	for d in ov.get("deliveries") or []:
		who = d.get("propagated_by") or ""
		rows.append({"row": d.get("row"), "no": d.get("no"), "arrives": d.get("arrives"),
		             "supplier": ", ".join(x["supplier"] for x in d.get("suppliers") or []),
		             "units": cint(d.get("units")), "plants": cint(d.get("plants")),
		             "propagated_by": who,
		             "kind": ("unit" if who in units else "outside") if who else ""})
		for party, part in ([(who, 1.0)] if who else shares):
			for L in d.get("lifts") or []:
				if not L.get("week"):
					continue
				a = out.setdefault((L["week"], party), {"week": L["week"], "party": party,
				                                        "plants": 0, "start": d.get("arrives")})
				a["plants"] += int(round(cint(L.get("plants")) * part))
				if d.get("arrives") and (not a["start"] or d["arrives"] < a["start"]):
					a["start"] = d["arrives"]
	arrivals = []
	for k in sorted(out):
		a = out[k]
		if a["plants"]:
			a["standing"] = int(round(a["plants"] * est))
			arrivals.append(a)
	return rows, arrivals, ov.get("propagators") or []


@frappe.whitelist()
def propagation(plan):
	return _state(_doc(plan))


@frappe.whitelist()
def set_propagators(plan, picks):
	"""Save who propagates. picks: [{party, kind, share_pct?, rate?}].

	Shares left out are split evenly over what is left of 100; rate and lead
	time default to the propagator's own."""
	doc = _doc(plan, write=True)
	picks = frappe.parse_json(picks) if isinstance(picks, str) else (picks or [])
	picks = [p for p in picks if (p.get("party") or "").strip()]
	state = _state(doc)
	outside = {p["name"]: p for p in state["outside"]}
	given = sum(flt(p.get("share_pct")) for p in picks if p.get("share_pct") not in (None, ""))
	blank = [p for p in picks if p.get("share_pct") in (None, "")]
	rest = max(0.0, 100.0 - given)
	each = round(rest / len(blank), 4) if blank else 0
	rows = []
	for p in picks:
		name = p["party"].strip()
		kind = p.get("kind") or ("outside" if name in outside else "unit")
		share = flt(p.get("share_pct")) if p.get("share_pct") not in (None, "") else each
		row = {"share_pct": share}
		if kind == "outside":
			row["supplier"] = name
			row["rate_per_plant"] = (flt(p.get("rate")) if p.get("rate") not in (None, "")
			                         else flt((outside.get(name) or {}).get("rate")))
		else:
			row["propagation_unit"] = name
		rows.append(row)
	sc.save_raisers(doc.name, rows)
	doc = frappe.get_doc("Summer Flower Production Plan", doc.name)
	drafts = draft_propagation_plans(doc)
	carry_to_procurement(doc.name)
	doc.reload()
	out = _state(doc)
	out["drafts"] = drafts
	return out


def carry_to_procurement(plan_name):
	"""Put the plan's propagators on its draft procurement plan.

	The procurement plan will not be submitted until it says who raises what
	it buys; the plan's Propagation tab is where that is chosen."""
	q = frappe.db.get_value("Summer Flower Procurement Plan",
	                        {"production_plan": plan_name, "docstatus": 0}, "name")
	if not q:
		return None
	rows = frappe.get_all("Summer Flower Plan Raiser", filters={"parent": plan_name},
	                      fields=["alloc_type", "party", "share_pct", "rate_per_plant", "raises"],
	                      order_by="idx")
	proc = frappe.get_doc("Summer Flower Procurement Plan", q)
	# The sellers too. Approval rebuilds this procurement plan, and the houses
	# written on it when the supply was agreed went with the old one, so it
	# was refused on submit for naming nobody to buy from.
	if not any(r.supplier for r in (proc.get("purchase_allocation") or [])):
		sellers = {}
		for r in frappe.get_all("Summer Flower Plan Supply", filters={"parent": plan_name},
		                        fields=["supplier", "share_pct", "lead_weeks"], order_by="idx"):
			if r.supplier and r.supplier not in sellers:
				sellers[r.supplier] = r
		from upande_summer_flowers.summer_flowers.supply_cycles import seller_stage

		stage = seller_stage(proc)
		for s in sellers.values():
			proc.append("purchase_allocation", {"entry_stage": stage, "supplier": s.supplier,
			                                    "share_pct": flt(s.share_pct), "lead_weeks": cint(s.lead_weeks)})
		proc.flags.choosing_sellers = True
	if not rows:
		proc.flags.ignore_permissions = True
		proc.save()
		return proc.name
	# Every way the material comes in has to be raised by somebody -- a crop
	# bought partly as TC and partly as roots is two lots to raise. The
	# propagators chosen on the plan raise each of them at the same shares.
	ways = [w for w in (proc.ways_in() if hasattr(proc, "ways_in") else []) if w] or [None]
	proc.set("propagation_allocation", [])
	for way in ways:
		for r in rows:
			outside = (r.alloc_type or "").startswith("Outside")
			proc.append("propagation_allocation", {
				"alloc_type": "Outside Propagator" if outside else "Own Unit",
				"raises": way or r.raises,
				"propagation_unit": None if outside else r.party,
				"supplier": r.party if outside else None,
				"share_pct": flt(r.share_pct),
				"rate_per_plant": flt(r.rate_per_plant) if outside else 0})
	proc.flags.ignore_permissions = True
	proc.save()
	return proc.name


def draft_propagation_plans(doc):
	"""A draft propagation plan for each of our own units chosen, kept in step.

	An outside propagator gets none -- it is bought from on an order. A unit no
	longer chosen has its untouched draft withdrawn; one that has had anything
	raised off it stays, as the record of what was asked."""
	from upande_summer_flowers.summer_flowers.doctype.summer_flower_propagation_plan.summer_flower_propagation_plan import (
		build_from_plan,
	)

	if cint(doc.docstatus) != 0:
		return {"drafted": [], "withdrawn": []}
	# The builder reads the plan from the cache; the propagators were just saved.
	frappe.clear_document_cache("Summer Flower Production Plan", doc.name)
	from upande_summer_flowers.summer_flowers.delivery_edit import own_units_for

	made, wanted = [], set(own_units_for(doc))
	for r in doc.get("plan_raisers") or []:
		if (r.alloc_type or "").startswith("Outside") or not r.party:
			continue
		try:
			res = build_from_plan(doc.name, as_dict=True, propagation_unit=r.party)
		except Exception as e:
			frappe.log_error(frappe.get_traceback(), "Draft propagation plan %s %s" % (doc.name, r.party))
			made.append({"unit": r.party, "error": frappe.utils.strip_html(str(e))[:140]})
			continue
		frappe.db.set_value("Summer Flower Plan Raiser", r.name, "propagation_plan", res["name"],
		                    update_modified=False)
		made.append({"unit": r.party, "plan": res["name"], "created": res.get("created")})
	# Units named only on a delivery get their plan too.
	for unit in wanted - {r.party for r in doc.get("plan_raisers") or []}:
		try:
			res = build_from_plan(doc.name, as_dict=True, propagation_unit=unit)
			made.append({"unit": unit, "plan": res["name"], "created": res.get("created")})
		except Exception as e:
			frappe.log_error(frappe.get_traceback(), "Draft propagation plan %s %s" % (doc.name, unit))
			made.append({"unit": unit, "error": frappe.utils.strip_html(str(e))[:140]})
	gone = []
	for d in frappe.get_all("Summer Flower Propagation Plan",
	                        filters={"production_plan": doc.name, "status": "Draft"},
	                        fields=["name", "propagation_unit"]):
		if d.propagation_unit in wanted:
			continue
		frappe.delete_doc("Summer Flower Propagation Plan", d.name, ignore_permissions=True, force=True)
		gone.append(d.name)
	return {"drafted": made, "withdrawn": gone}
