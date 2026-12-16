# Copyright (c) 2026, James Kiruga and contributors
"""How a Production Plan's cuttings get sourced."""

import math

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, cint, flt, getdate

from upande_summer_flowers.summer_flowers.lifecycle_sim import ramp_ratio
from upande_summer_flowers.summer_flowers.planning import (
	iso_monday,
	season_year,
)


def _back(week, weeks):
	"""The week material had to be set down to be plants by `week`."""
	if not week:
		return None
	return add_days(getdate(week), -7 * cint(weeks))


def _iso(d):
	y, w, _dow = getdate(d).isocalendar()
	return "%d-W%02d" % (y, w)


class SummerFlowerPropagationPlan(Document):
	def validate(self):
		self.pull_header()
		self.check_unit()
		self.check_one_per_season()
		self.build_from_supply()
		self.apply_actuals()

	def check_unit(self):
		"""A propagation plan is what one of our own units is asked to raise."""
		if not self.propagation_unit:
			frappe.throw(_("A propagation plan is only made for one of our own propagation "
			               "units. Choose the unit under Who propagates on the production plan."),
			             title=_("No propagation unit"))
		if frappe.db.has_column("Warehouse", "custom_sf_is_propagation_unit") and not cint(
				frappe.db.get_value("Warehouse", self.propagation_unit, "custom_sf_is_propagation_unit")):
			frappe.throw(_("{0} is not one of our own propagation units.").format(
				self.propagation_unit), title=_("Not our unit"))

	def unit_share(self):
		"""The part of the plan this unit raises, from Who propagates on the plan."""
		raisers = [r for r in (self._plan.get("plan_raisers") or []) if r.party]
		if not raisers:
			return 1.0
		mine = [r for r in raisers if r.party == self.propagation_unit
		        and not (r.alloc_type or "").startswith("Outside")]
		return sum(flt(r.share_pct) for r in mine) / 100.0

	def build_from_supply(self):
		"""What arrives at the unit, and what it hands to the farm, week by week.

		Read off the production plan's own deliveries and lifts -- the same rows
		its TC arriving table shows -- and the roots it takes out of the
		coldstore, each scaled to this unit's share."""
		from upande_summer_flowers.summer_flowers import plan_overview as po
		from upande_summer_flowers.summer_flowers import root_line as rl

		share = self.unit_share()
		v = self._version
		ov = po.plan_overview(self.production_plan, with_cutting=False)
		try:
			ap = rl.arrival_plan(self._plan) or {}
		except Exception:
			frappe.clear_last_message()
			ap = {}
		pooled = bool(ov.get("pooled"))
		if pooled and self.build_from_line(share):
			return
		forms = {"TC": "Tissue Culture", "Roots": "Roots", "Seeds": "Seeds"}
		form = forms.get(ov.get("buy_stage") or "TC", ov.get("buy_stage") or "Tissue Culture")
		monday = lambda wk: po._monday(wk) if wk else None
		scale = lambda q: int(round(cint(q) * share))

		intake, planting = [], {}

		def plant(wk, qty):
			if wk and qty > 0:
				planting[wk] = planting.get(wk, 0) + qty

		for d in ov.get("deliveries") or []:
			# A delivery given to someone is all theirs; one left open is split
			# by the shares under Who propagates.
			who = d.get("propagated_by")
			mine = (1.0 if who == self.propagation_unit else 0.0) if who else share
			if not mine:
				continue
			first = (d.get("lifts") or [{}])[0].get("week") or d.get("first_planting")
			for part in d.get("suppliers") or []:
				units = int(round(cint(part.get("units")) * mine))
				if not units:
					continue
				intake.append({"week_start_date": monday(d.get("arrives")), "week_iso": d.get("arrives") or "",
				               "form": form, "source": part.get("supplier"), "reference": _("Delivery {0}").format(d.get("no")),
				               "units": units, "plants": int(round(cint(part.get("plants")) * mine)),
				               "ready_on": monday(first), "ready_week": first or "",
				               "deliver_on": monday(first), "plant_week": first or ""})
			if not pooled:
				for L in d.get("lifts") or []:
					plant(L.get("week"), int(round(cint(L.get("plants")) * mine)))
		for r in ap.get("root_withdrawals") or []:
			if scale(r.get("roots")):
				intake.append({"week_start_date": monday(r.get("week_iso")), "week_iso": r.get("week_iso"),
				               "form": "Roots", "source": _("Coldstore"),
				               "units": scale(r.get("roots")), "plants": scale(r.get("roots"))})
		# Roots plant alongside the TC only where the plan can size them, so
		# what the unit hands over never runs ahead of what it was given.
		roots_in = bool(ap.get("root_withdrawals"))
		for r in ap.get("propagation_request") or []:
			if pooled:
				plant(r.get("week_iso"), scale(r.get("plants")))
			elif roots_in:
				plant(r.get("week_iso"), scale(r.get("from_roots")))

		self.set("intake", sorted(intake, key=lambda x: (x["week_iso"] or "", x["form"])))
		self.set("weeks", [])
		for wk in sorted(planting):
			at = monday(wk)
			y, w, _d = at.isocalendar()
			self.append("weeks", {"year": y, "week_no": w, "week_start_date": at,
			                      "plants_to_stick": planting[wk],
			                      "cuttings_required": v.cuttings_for_plants(planting[wk]),
			                      "from_bought": 0 if pooled else planting[wk],
			                      "deliver_on": at, "plant_week": wk})

	def build_from_line(self, share):
		"""A crop cut from its own mothers: the unit's weeks are the motherstock
		line's. The TC arrives once; every week after, the mothers are cut --
		building up over the protocol's ramp -- and each cutting goes either to
		the farm (rooted, hardened, planted) or back to multiply. Each round of
		multiplication joins the pool, builds up the same way, and is cut every
		week until the whole line is cleared."""
		from upande_summer_flowers.summer_flowers.doctype.summer_flower_production_plan.summer_flower_production_plan import (
			field_cutting_weeks,
		)

		ms = self.motherstock_line()
		if ms:
			# Worked out again on the agreed figures, so a plan changed since the
			# line was last saved is not raised on last week's numbers.
			try:
				ms.rebuild()
			except Exception:
				frappe.clear_last_message()
		if not ms or not ms.get("schedule"):
			return False
		v = self._version
		to_farm_weeks = field_cutting_weeks(v)
		per_plant = flt(v.cuttings_per_plant_required) or 1.0
		per_week = flt(v.cuttings_per_plant_per_week) or 1.0
		sc = lambda q: int(round(cint(q) * share))

		def label(g):
			g = (g or "").strip()
			line = ""
			if g[:1] == "L" and "-" in g:
				line, g = g[1:].split("-", 1)
				line = "Line %s " % line
			n = cint(g[1:]) if g[:1] == "G" else 0
			return line + ("TC" if n == 1 else ("M%d" % (n - 1) if n > 1 else g))

		intake, weeks, prev, prev_mothers = [], [], [], 0
		# One TC order per line: a season further apart than one line's life has
		# a second line with its own order.
		orders = [(l.line_no, l.tc_to_order, l.tc_arrival_date, l.first_cut_date) for l in (ms.get("lines") or [])] \
			or [(1, ms.tc_to_order, ms.tc_arrival_date, ms.first_cut_date)]
		many = len(orders) > 1
		for no, tc, arrives, first_cut in orders:
			if not (cint(tc) and arrives):
				continue
			at = getdate(arrives)
			intake.append({"week_start_date": at, "week_iso": _iso(at), "form": "Tissue Culture",
			               "source": _("TC order"),
			               "reference": (_("Line {0}").format(no) + " · " if many else "") + (ms.name or ""),
			               "units": sc(tc), "plants": sc(tc),
			               "ready_on": first_cut, "ready_week": _iso(first_cut) if first_cut else ""})
		for r in ms.schedule:
			at = getdate(r.week_start)
			gens = [g.strip() for g in (r.generations_live or "").split(",") if g.strip()]
			mothers, cut = cint(r.mothers_standing), cint(r.cuttings_cut)
			field, mult, need = cint(r.to_field), cint(r.to_multiplication), cint(r.demand)
			joined = [label(g) for g in gens if g not in prev and not label(g).endswith("TC")]
			if joined and mothers > prev_mothers:
				intake.append({"week_start_date": at, "week_iso": _iso(at), "form": "Tissue Culture",
				               "source": _("Multiplication"), "reference": ", ".join(joined) + _(" joins"),
				               "units": 0, "plants": sc(mothers - prev_mothers),
				               "ready_on": at, "ready_week": _iso(at)})
			full = int(round(mothers * per_week))
			building = full and cut and cut < full
			if field or mult or need or building:
				out = add_days(at, 7 * to_farm_weeks) if (field or need) else None
				notes = []
				if joined and mothers > prev_mothers:
					notes.append(_("{0} joins").format(", ".join(joined)))
				if mult:
					notes.append(_("cut for multiplication"))
				weeks.append({
					"year": at.isocalendar()[0], "week_no": at.isocalendar()[1], "week_start_date": at,
					"plants_to_stick": sc(round(need / per_plant)) if need else 0,
					"cuttings_required": sc(need),
					"from_new_ms": sc(field), "to_multiplication": sc(mult),
					"capacity_available": sc(cut),
					"ramp_pct": round(100.0 * cut / full, 1) if full else 0,
					"shortfall": sc(r.shortfall),
					"deliver_on": out, "plant_week": _iso(out) if out else "",
					"notes": "; ".join(notes) or None,
				})
			prev, prev_mothers = gens, mothers
		self.set("intake", sorted(intake, key=lambda x: x["week_iso"] or ""))
		self.set("weeks", weeks)
		return True

	# --------------------------------------------------------------- header
	def snapshot(self):
		"""The figures worth comparing across a rebuild, read off the child rows."""
		return {
			"plants": sum(cint(r.plants_to_stick) for r in self.weeks),
			"cuttings": sum(cint(r.cuttings_required) for r in self.weeks),
			"uncovered": sum(cint(r.shortfall) for r in self.weeks),
			"weeks": len(self.weeks),
		}

	def describe_changes(self, before):
		"""What moved, in the farm's terms rather than field names."""
		labels = (("plants", _("Plants to stick")), ("cuttings", _("Cuttings required")),
		          ("uncovered", _("Cuttings not covered")), ("weeks", _("Sticking weeks")))
		now = self.snapshot()
		lines = []
		for key, label in labels:
			if cint(before.get(key)) != cint(now.get(key)):
				lines.append(_("{0}: {1} to {2}").format(
					label, "{:,}".format(cint(before.get(key))),
					"{:,}".format(cint(now.get(key)))))
		return lines

	def check_one_per_season(self):
		"""One propagation plan per variety per season PER UNIT."""
		if not (self.variety and self.season_start_year):
			return
		filters = {"variety": self.variety, "season_start_year": self.season_start_year,
		           "status": ["!=", "Rejected"],
		           "propagation_unit": self.propagation_unit or ""}
		if not self.is_new():
			filters["name"] = ["!=", self.name]
		dupe = frappe.db.get_value("Summer Flower Propagation Plan", filters, "name")
		if dupe:
			where = _("at {0}").format(self.propagation_unit) if self.propagation_unit \
				else _("with no unit allocated")
			frappe.throw(_(
				"{0} is already the propagation plan for {1} in season {2} {3}. Rebuild "
				"it from the production plan rather than creating a second one -- one "
				"variety at one unit in one season has one pool of motherstock and one "
				"TC order. A different unit may have its own plan."
			).format(dupe, self.variety, self.season, where), title=_("Plan exists"))

	def pull_header(self):
		p = frappe.get_cached_doc("Summer Flower Production Plan",
		                          self.production_plan)
		self.market_demand = p.market_demand
		self.variety = p.variety
		self.farm = p.farm
		self.protocol = p.protocol
		self.company = p.company
		# The season comes from the production plan, so the two cannot disagree about
		self.season_start_year = season_year(p.season_start_year)
		self.season = p.season
		self._plan = p
		self._version = frappe.get_cached_doc("Crop Protocol Version", p.protocol)
		# A pool cuts its way up to full capacity; it does not arrive there. Every
		self._ramp = self._version.ramp_ratios()

	# ---------------------------------------------------------- requirement
	def build_requirement(self):
		"""Plants to stick per week, scaled up into cuttings."""
		v = self._version
		# One definition of "cuttings for these plants", the protocol's own, which
		by_week = {}
		# A unit raises its share of the plan, as allocated on the production
		# plan's Propagation tab. Given the whole season, two units at 50/50
		# were each asked to raise all of it.
		share = 1.0
		raisers = [r for r in (self._plan.get("plan_raisers") or []) if r.party]
		if self.propagation_unit and raisers:
			mine = [r for r in raisers if r.party == self.propagation_unit]
			share = (flt(mine[0].share_pct) / 100.0) if mine else 0.0
		for b in self._plan.plan_blocks:
			if not cint(b.is_new_planting):
				continue
			y, w = cint(b.sticking_year), cint(b.sticking_week)
			if not (y and w):
				continue
			slot = by_week.setdefault((y, w), {"plants": 0, "out": set(), "no_block": 0})
			# What is stuck is what goes into the ground, not what stands after.
			slot["plants"] += int(round((cint(b.get("plants_to_plant")) or cint(b.plants)) * share))
			# Counted, not skipped. Skipping them was defensible on its own terms --
			if cint(b.get("not_placed")):
				slot["no_block"] += cint(b.plants)
			if b.planting_year and b.planting_week:
				slot["out"].add("%s-W%02d" % (b.planting_year, cint(b.planting_week)))
				# The day the field wants them. A sticking week says when the
				out_on = iso_monday(cint(b.planting_year), cint(b.planting_week))
				if not slot.get("deliver") or out_on < slot["deliver"]:
					slot["deliver"] = out_on

		self.set("weeks", [])
		for (y, w) in sorted(by_week):
			slot = by_week[(y, w)]
			self.append("weeks", {
				"year": y, "week_no": w, "week_start_date": iso_monday(y, w),
				"plants_to_stick": slot["plants"],
				"cuttings_required": v.cuttings_for_plants(slot["plants"]),
				"plant_week": ", ".join(sorted(slot["out"]))[:140],
				"deliver_on": slot.get("deliver"),
				"notes": _("{0} of these plants have no block yet").format(
					slot["no_block"]) if slot["no_block"] else None,
			})

		self._plants_without_block = sum(
			slot["no_block"] for slot in by_week.values())

	# ------------------------------------------------- existing motherstock
	def apply_existing_motherstock(self):
		"""Net off what standing motherstock can already cut in each week."""
		v = self._version
		ramp = self._ramp
		per_week = flt(v.cuttings_per_plant_per_week) or 1.0
		# Only a batch the farm has actually committed to. A draft is a working
		batches = frappe.get_all(
			"Summer Flower Motherstock Batch",
			filters={"variety": self.variety, "farm": self.farm,
			         "docstatus": 1,
			         "batch_status": ["!=", "Expired"]},
			fields=["name", "mother_plants", "first_sticking_date", "expiry_date",
			        "batch_status"])
		# Full capacity per sticking week, accumulated across every pool. ramp_pct is
		self._at_full = {}
		pools = []
		for b in batches:
			if not (b.mother_plants and b.first_sticking_date):
				continue
			cap = int(round(cint(b.mother_plants) * per_week))
			pools.append({
				"cap": cap, "from": getdate(b.first_sticking_date),
				"to": getdate(b.expiry_date) if b.expiry_date else None,
			})

		for r in self.weeks:
			monday = getdate(r.week_start_date)
			available = 0
			at_full = 0
			for p in pools:
				if monday < p["from"]:
					continue
				if p["to"] and monday > p["to"]:
					continue
				at_full += p["cap"]
				available += int(round(p["cap"] * ramp_ratio(
					(monday - p["from"]).days // 7, ramp)))
			covered = min(cint(r.cuttings_required), available)
			r.from_existing_ms = covered
			r.shortfall = cint(r.cuttings_required) - covered
			r.from_new_ms = 0
			r.capacity_available = available
			self._at_full[(r.year, r.week_no)] = at_full

	# ------------------------------------------------------ new motherstock
	def apply_motherstock_plan(self):
		"""Take the pool from the Motherstock Plan instead of sizing one here."""
		self._peak_shortfall = 0
		self._first_needed = None
		self._ms_line = None
		self._at_full = getattr(self, "_at_full", {})

		ms = self._ms_line = self.motherstock_line()
		if not ms:
			# Nothing standing to cut from, which for a bought crop is the normal
			self.apply_bought_material()
			return

		v = self._version
		per_week = flt(v.cuttings_per_plant_per_week) or 1.0
		by_date = {getdate(w.week_start): w for w in ms.schedule}

		short = [r for r in self.weeks if cint(r.shortfall) > 0]
		if short:
			self._peak_shortfall = max(cint(r.shortfall) for r in short)
			self._first_needed = min(getdate(r.week_start_date) for r in short)

		for r in self.weeks:
			w = by_date.get(getdate(r.week_start_date))
			if not w:
				# Outside the line: before its first cut, or after the block is
				continue
			# What the field can have is the week's cut less whatever went back as
			cap = max(0, cint(w.cuttings_cut) - cint(w.to_multiplication))
			r.capacity_available = cint(r.capacity_available) + cap
			key = (r.year, r.week_no)
			self._at_full[key] = self._at_full.get(key, 0) + int(round(
				cint(w.mothers_standing) * per_week))
			if cint(r.shortfall) <= 0:
				continue
			take = min(cint(r.shortfall), cap)
			r.from_new_ms = cint(r.from_new_ms) + take
			r.shortfall = cint(r.shortfall) - take

	def apply_bought_material(self):
		"""Source a crop that has no motherstock from what is bought for it."""
		from upande_summer_flowers.summer_flowers import root_line as rl

		if not self.production_plan:
			return
		try:
			plan = frappe.get_doc("Summer Flower Production Plan",
			                      self.production_plan)
			m = rl.arrival_plan(plan)
		except Exception:
			frappe.clear_last_message()
			return
		if not m:
			return

		sg = m.get("suggested") or {}
		self._tc_plants = cint(sg.get("tc"))
		# The agreed order is the order. A suggestion is what to buy if nobody
		c = self._committed_choice()
		if c and cint(c.get("tc_plants_committed")):
			self._tc_plants = cint(c["tc_plants_committed"])
		self._cover_from_bought(m)

	def _plants_per_unit(self, stage):
		"""What one bought unit of `stage` actually puts in the ground."""
		from upande_summer_flowers.summer_flowers import sourcing

		if not self.protocol:
			return 1.0
		version = frappe.get_cached_doc("Crop Protocol Version", self.protocol)
		j = sourcing.journey(version, stage)
		return flt((j or {}).get("plants_per_unit")) or 1.0

	def _units_for(self, stage, plants):
		per_unit = self._plants_per_unit(stage)
		return int(math.ceil(cint(plants) / per_unit)) if (plants and per_unit) else 0

	def _root_withdrawals(self, m):
		"""What comes out of the cold store, and when."""
		pulls = m.get("root_withdrawals") or []
		if not pulls:
			return []

		def by_demand():
			out = []
			for pull in pulls:
				w = next((x for x in (m.get("weeks") or [])
				          if str(x.get("root_out_week")) == str(pull["week"])), None)
				out.append({
					"week_start_date": pull["week"], "week_iso": pull["week_iso"],
					"form": "Roots", "source": _("Cold store"),
					"reference": _("One consignment, drawn down"),
					"units": self._units_for("Roots",
					                         cint((w or {}).get("by_roots"))),
					"plants": cint((w or {}).get("by_roots")),
					"ready_on": (w or {}).get("week"),
					"ready_week": (w or {}).get("week_iso"),
					"deliver_on": (w or {}).get("week"),
					"plant_week": (w or {}).get("week_iso"),
				})
			return out

		if not self.propagation_unit:
			return by_demand()
		try:
			from upande_propagation import troughs as T
		except ImportError:
			return by_demand()

		per_root = flt(m.get("returns_per_plant")) or 1.0
		# The trough schedule works in PLANTS -- that is what a trough holds.
		weeks = [(getdate(p["week"]), int(round(cint(p["roots"]) * per_root)))
		         for p in pulls if cint(p["roots"]) > 0]
		if not weeks:
			return by_demand()
		try:
			sched = T.schedule(self.propagation_unit, self.protocol, "Roots", weeks)
		except Exception:
			frappe.clear_last_message()
			return by_demand()
		if sched.get("reason") or not sched.get("rows"):
			return by_demand()

		out = []
		for row in sched["rows"]:
			lifts = row.get("lifts") or []
			first = lifts[0] if lifts else None
			last = lifts[-1] if lifts else None
			out.append({
				"week_start_date": row["planted_on"],
				"week_iso": _iso(row["planted_on"]),
				"form": "Roots", "source": _("Cold store"),
				# Which trough, and what it holds: the two facts that make the
				"reference": _("{0} filled - {1} plants, lifted {2}x").format(
					row["trough"], "{:,}".format(cint(row["plants"])), len(lifts)),
				# Roots out of store, which is the trough\'s fill converted back.
				"units": self._units_for("Roots", cint(row["plants"])),
				"plants": cint(row["plants"]),
				"ready_on": (first or {}).get("ready_on"),
				# _iso(None) is today's week, not "unknown" -- a blank date must
				"ready_week": _iso(first["ready_on"]) if first else "",
				"deliver_on": (last or {}).get("ready_on"),
				"plant_week": _iso(last["ready_on"]) if last else "",
			})
		# What the troughs could not take still has to come out of store, or the
		for when, short in (sched.get("unplaced") or []):
			if cint(short) <= 0:
				continue
			out.append({
				"week_start_date": str(getdate(when)),
				"week_iso": _iso(when),
				"form": "Roots", "source": _("Cold store"),
				"reference": _("No trough free - raised outside or bought as plants"),
				"units": self._units_for("Roots", cint(short)),
				"plants": cint(short),
				"ready_on": None, "ready_week": "", "deliver_on": None, "plant_week": "",
			})
		out.sort(key=lambda r: str(r["week_start_date"]))
		return out

	def _cover_from_bought(self, m):
		"""Cover each week from the material arriving for it, and list it."""
		from upande_summer_flowers.summer_flowers import tc_supply as ts

		by_plant_week = {}
		for w in (m.get("weeks") or []):
			by_plant_week[str(w.get("week"))] = w

		version = frappe.get_cached_doc("Crop Protocol Version", self.protocol)
		for r in self.weeks:
			w = by_plant_week.get(str(r.deliver_on))
			if not w:
				continue
			# `from_bought` is PLANTS -- that is what a lab ships and what the
			r.from_bought = cint(w.get("plants"))
			covered = version.cuttings_for_plants(cint(r.from_bought))
			r.shortfall = max(0, cint(r.cuttings_required)
			                  - cint(r.from_existing_ms) - cint(r.from_new_ms)
			                  - covered)

		self.set("intake", [])
		# Roots first: they are in store a year before any of it, and the unit
		for pull in self._root_withdrawals(m):
			self.append("intake", pull)

		# Then the tissue culture, consignment by consignment and lift by lift,
		plan = self._plan
		allocs = plan.get("tc_supplier_allocations")
		if allocs:
			try:
				batched = ts.batch_plan(plan, allocs,
				                        tc_target=cint(self._tc_plants))
			except Exception:
				frappe.clear_last_message()
				batched = None
			for h in ((batched or {}).get("handovers") or []):
				self.append("intake", {
					"week_start_date": _back(h["week"], m.get("tc_weeks_to_ground")),
					"week_iso": "", "form": "Tissue Culture",
					"source": h.get("supplier"),
					"reference": _("Batch {0}, lift {1} of {2}%").format(
						h.get("batch"), h.get("lift"), h.get("share_pct")),
					"units": self._units_for("TC", cint(h["plants"])),
					"plants": cint(h["plants"]),
					"ready_on": h["week"], "ready_week": h["week_iso"],
					# The batcher has already worked out which planting week this
					"deliver_on": h.get("to_farm"),
					"plant_week": h.get("to_farm_iso"),
				})
		elif cint(self._tc_plants):
			# Nothing allocated to a lab yet, so the best that can be said is the
			for w in (m.get("weeks") or []):
				if not cint(w.get("by_tc")):
					continue
				self.append("intake", {
					"week_start_date": _back(w.get("week"),
					                         m.get("tc_weeks_to_ground")),
					"week_iso": "", "form": "Tissue Culture",
					"source": _("Not allocated to a lab yet"),
					"units": self._units_for("TC", cint(w["by_tc"])),
					"plants": cint(w["by_tc"]),
					"ready_on": w.get("week"), "ready_week": w.get("week_iso"),
					"deliver_on": w.get("week"), "plant_week": w.get("week_iso"),
				})
		for row in self.intake:
			if row.week_start_date and not row.week_iso:
				row.week_iso = _iso(row.week_start_date)

	def motherstock_line(self):
		"""The Motherstock Plan behind this season, built if it is not there yet."""
		from upande_summer_flowers.summer_flowers.doctype \
			.summer_flower_motherstock_plan.summer_flower_motherstock_plan import (
				for_plan,
			)

		if not self.production_plan:
			return None
		name = frappe.db.get_value("Summer Flower Motherstock Plan",
		                           {"production_plan": self.production_plan}, "name")
		if not name:
			try:
				name = for_plan(self.production_plan)
			except Exception:
				# A variety that is not raised through a motherstock has no line, and
				frappe.clear_last_message()
				return None
		return frappe.get_doc("Summer Flower Motherstock Plan", name)

	# --------------------------------------------------------------- totals
	def roll_up(self):
		full = getattr(self, "_at_full", {})
		for r in self.weeks:
			at_full = full.get((r.year, r.week_no), 0)
			r.ramp_pct = (cint(r.capacity_available) * 100.0 / at_full) if at_full else 0

	def _committed_choice(self):
		"""The TC choice the production plan has committed to, if it has."""
		if not self.production_plan:
			return None
		row = frappe.db.get_value(
			"Summer Flower Production Plan", self.production_plan,
			["tc_choice_committed", "tc_plants_committed", "tc_order_date_committed",
			 "tc_cycles_committed"], as_dict=True)
		return row if row and cint(row.tc_choice_committed) else None

	def apply_uplifts(self):
		"""Take in cover an accepted re-plan has already added to a forward week."""
		from upande_summer_flowers.summer_flowers import propagation_actuals as pa

		try:
			extra = pa.uplifts(self)
		except Exception:
			frappe.clear_last_message()
			return
		version = frappe.get_cached_doc("Crop Protocol Version", self.protocol)
		for r in self.weeks:
			got = extra.get(getdate(r.deliver_on)) if r.deliver_on else None
			r.uplift_plants = cint(got["plants"]) if got else 0
			if not r.uplift_plants:
				continue
			# Plants in, cuttings out -- same conversion as _cover_from_bought,
			r.from_bought = cint(r.from_bought) + r.uplift_plants
			covered = version.cuttings_for_plants(cint(r.from_bought))
			r.shortfall = max(0, cint(r.cuttings_required)
			                  - cint(r.from_existing_ms) - cint(r.from_new_ms)
			                  - covered)

	def apply_actuals(self):
		"""Set the plan against what the unit actually did, and offer the gap forward."""
		from upande_summer_flowers.summer_flowers import propagation_actuals as pa

		try:
			pa.apply_to(self)
		except Exception:
			# The child rows keep the plan's figures; a failed read is not a failed plan.
			frappe.clear_last_message()

	def _procurement_plans(self):
		"""Every procurement plan for this production plan, newest first."""
		if not self.production_plan:
			return []
		return frappe.get_all(
			"Summer Flower Procurement Plan",
			filters={"production_plan": self.production_plan, "docstatus": ["<", 2]},
			fields=["name", "status", "docstatus", "method", "entry_stage",
			        "supplier", "total_units_to_order", "total_plants_at_field",
			        "plants_per_unit", "first_order_by", "last_order_by",
			        "orders_late", "propagates_here", "beds_required",
			        "beds_available", "capped_by_space"],
			order_by="creation desc")

	def procurement_summary(self):
		return self._procurement_plans()

	def allocation_summary(self):
		"""Who else is raising this season, and how much of it."""
		plans = self._procurement_plans()
		if not plans:
			return {"rows": [], "season_plants": 0, "allocated": 0, "to_buy": 0}

		rows = []
		for p in plans:
			for r in frappe.get_all(
					"Summer Flower Propagation Allocation",
					filters={"parent": p["name"], "parenttype":
					         "Summer Flower Procurement Plan"},
					fields=["propagation_unit", "supplier", "plants", "share_pct",
					        "planted", "surplus", "troughs_used", "plantings",
					        "propagation_plan", "note"],
					order_by="idx"):
				r["procurement_plan"] = p["name"]
				r["entry_stage"] = p["entry_stage"]
				# Which row is this plan's own. Matching on the back-link first
				r["is_this_plan"] = 1 if (
					r.get("propagation_plan") == self.name
					or (not r.get("propagation_plan")
					    and r.get("propagation_unit") == self.propagation_unit)
				) else 0
				rows.append(r)

		season = self.season_plants()
		allocated = sum(cint(r.get("plants")) for r in rows)
		return {
			"rows": rows,
			"season_plants": season,
			"allocated": allocated,
			"to_buy": max(season - allocated, 0),
			"units": len({r["propagation_unit"] for r in rows if r.get("propagation_unit")}),
		}

	def season_plants(self):
		"""The plantings the production plan asks for, which shares are shares of."""
		if not self.production_plan:
			return 0
		try:
			from upande_propagation.allocation import plan_weeks
		except ImportError:
			return cint(frappe.db.get_value("Summer Flower Production Plan",
			                                self.production_plan, "total_plants"))
		try:
			return int(sum(q for _d, q in plan_weeks(self.production_plan)))
		except Exception:
			return 0

	def planting_summary(self):
		"""When what this unit raises actually goes in the ground."""
		if not self.production_plan:
			return {"rows": [], "totals": {}}
		try:
			from upande_summer_flowers.summer_flowers.planning_api import planting_plan
			pp = planting_plan(plan=self.production_plan)
		except Exception as e:
			return {"rows": [], "totals": {}, "error": str(e)}
		rows = pp.get("plantings") or []
		return {
			"rows": rows,
			"totals": pp.get("totals") or {},
			"protocol_status": pp.get("protocol_status"),
			"protocol_stale": cint(pp.get("protocol_stale") or 0),
		}

class SeasonTaken(frappe.ValidationError):
	pass


def season_holder(prop, production_plan):
	"""The other live production plan a propagation plan belongs to, if any."""
	other = prop.production_plan
	if not other or other == production_plan:
		return None
	return other if (frappe.db.get_value("Summer Flower Production Plan", other, "docstatus") or 2) < 2 else None


def check_season_free(plan):
	"""Refuse a production plan whose units already propagate this variety and
	season for another live production plan."""
	from upande_summer_flowers.summer_flowers.delivery_edit import own_units_for

	for unit in own_units_for(plan):
		for p in frappe.get_all("Summer Flower Propagation Plan",
		                        filters={"variety": plan.variety, "propagation_unit": unit,
		                                 "season_start_year": season_year(plan.season_start_year),
		                                 "status": ["!=", "Rejected"], "docstatus": ["<", 2]},
		                        fields=["name", "production_plan"]):
			other = season_holder(p, plan.name)
			if other:
				frappe.throw(_(
					"{0} at {1} in season {2} is already propagated under {3} ({4}). "
					"{5} is a second production plan for the same variety and season. "
					"Cancel one of the two, then try again."
				).format(plan.variety, unit, plan.season_start_year, other, p.name, plan.name),
					title=_("Another plan has this season"), exc=SeasonTaken)


@frappe.whitelist()
def build_from_plan(production_plan, as_dict=False, propagation_unit=None):
	"""The propagation plan for a variety, season and unit: create or rebuild it."""
	if frappe.session.user == "Guest":
		frappe.throw(_("Please sign in."), frappe.PermissionError)

	plan = frappe.get_cached_doc("Summer Flower Production Plan", production_plan)
	if not propagation_unit:
		# Only our own units get a plan. Without a unit named, rebuild the plan
		# of each own unit chosen under Who propagates; none chosen, none made.
		from upande_summer_flowers.summer_flowers.delivery_edit import own_units_for

		units = own_units_for(plan)
		if not units:
			out = {"name": None, "created": False, "changes": [],
			       "skipped": _("None of our own propagation units raises this plan.")}
			return out if as_dict else None
		results = [build_from_plan(production_plan, as_dict=True, propagation_unit=u) for u in units]
		first = dict(results[0], names=[r["name"] for r in results])
		return first if as_dict else first["name"]
	existing = frappe.db.get_value(
		"Summer Flower Propagation Plan",
		{"variety": plan.variety, "season_start_year": season_year(plan.season_start_year),
		 "status": ["!=", "Rejected"],
		 "propagation_unit": propagation_unit or ""}, "name")

	if existing:
		d = frappe.get_doc("Summer Flower Propagation Plan", existing)
		# Another live production plan already holds this unit's season: two
		# plans for one variety and season. Taking its propagation plan would
		# leave that one with nothing behind it, so say so instead.
		if season_holder(d, production_plan):
			frappe.throw(_(
				"{0} at {1} in season {2} is already propagated under {3} ({4}). "
				"{5} is a second production plan for the same variety and season. "
				"Cancel one of the two, then try again."
			).format(plan.variety, propagation_unit, plan.season_start_year,
			         d.production_plan, d.name, production_plan),
				title=_("Another plan has this season"), exc=SeasonTaken)
		if d.docstatus:
			frappe.throw(_(
				"{0} is already submitted, so it cannot be rebuilt. Cancel and amend it "
				"if the plan really has changed."
			).format(d.name))
		before = d.snapshot()
		was_plan = d.production_plan
		d.production_plan = production_plan
		if propagation_unit:
			d.propagation_unit = propagation_unit
		d.flags.ignore_permissions = True
		d.save()
		changes = d.describe_changes(before)
		if was_plan != production_plan:
			changes.insert(0, _("Built from {0} instead of {1}").format(
				production_plan, was_plan))
		result = {"name": d.name, "created": False, "changes": changes,
		          "variety": d.variety, "season": d.season}
		return result if as_dict else d.name

	d = frappe.new_doc("Summer Flower Propagation Plan")
	d.production_plan = production_plan
	d.propagation_unit = propagation_unit
	d.flags.ignore_permissions = True
	# No commit here. This runs inside the Procurement Plan's on_submit, and a
	d.insert()
	result = {"name": d.name, "created": True, "changes": [],
	          "variety": d.variety, "season": d.season}
	return result if as_dict else d.name
