# Copyright (c) 2026, James Kiruga and contributors
"""The motherstock line, decided and written down."""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, cint, flt, getdate


class SummerFlowerMotherstockPlan(Document):
	def validate(self):
		self.pull_from_plan()
		if not self.get("schedule"):
			self.rebuild()

	def pull_from_plan(self):
		if not self.production_plan:
			return
		p = frappe.get_cached_doc("Summer Flower Production Plan", self.production_plan)
		self.variety = p.variety
		self.farm = p.farm
		self.protocol = p.protocol
		self.season = p.get("season")
		if not self.company:
			self.company = p.get("company")

	@frappe.whitelist()
	def rebuild(self):
		"""Work the whole line out again from the two numbers at the top."""
		from upande_summer_flowers.summer_flowers import propagation_solver as ps

		if not self.production_plan:
			frappe.throw(_("Pick a production plan first."))
		self.pull_from_plan()
		plan = frappe.get_doc("Summer Flower Production Plan", self.production_plan)

		# Not every crop has a motherstock, and peak_sizing will happily size one
		from upande_summer_flowers.summer_flowers import sourcing

		v = frappe.get_cached_doc("Crop Protocol Version", self.protocol)
		decided = sourcing.route_plan(v) or {}
		entry = decided.get("entry_stage")
		if not entry or not sourcing.standing_stage(v, entry):
			frappe.throw(decided.get("reason") or _(
				"{0} is not raised through a motherstock, so there is no line to "
				"plan. It is bought and propagated, and the material plan on the "
				"dashboard is where that is decided.").format(self.variety))

		# A season further apart than one line's life is served by more than one
		# line, each with its own TC order. Line 1 is the one the two numbers at
		# the top describe; the later lines size themselves the same way.
		windows = ps.line_windows(plan)
		plan.flags.sf_line_window = windows[0] if len(windows) > 1 else None

		sizing = ps.peak_sizing(
			plan, cycles=(self.multiplications
			              if self.multiplications not in (None, "") else None))
		if not sizing:
			frappe.throw(_("This plan has no new plantings, so there is no peak "
			               "week to size a motherstock line from."))
		sch = ps.peak_schedule(plan, sizing,
		                       cycles=(self.multiplications
		                               if self.multiplications not in (None, "")
		                               else None),
		                       tc=self.tc_to_order or None)
		if not sch:
			frappe.throw(_("No order of plantlets covers this plan."))

		self.tc_to_order = cint(sch["tc"])
		self.multiplications = cint(sch["cycles"])
		self.generations = len(sch.get("generations") or [])
		self.cuttings_per_mother_per_week = flt(
			sizing["cuttings_per_mother_per_week"])

		self.order_by_date = sch["order_by"]
		# The plantlets land one establishment before the first cut, not on the
		self.tc_arrival_date = add_days(getdate(sch["first_cut_date"]),
		                                -7 * cint(sizing["establishment_weeks"]))
		self.first_cut_date = sch["first_cut_date"]
		self.line_end_date = sch["line_end_date"]
		self.peak_pool = cint(sch["peak_pool"])
		self.mothers_removed = cint(sch.get("mothers_removed"))
		self.cuttings_spare = cint(sch.get("cuttings_spare"))
		self.plants_to_field = cint(sch["to_field"])
		self.cuttings_required = cint(sizing["season_cuttings"])
		self.weeks_met = cint(sch["weeks_met"])
		self.weeks_required = cint(sch["weeks"])
		self.covers = 1 if sch["covers"] else 0
		self.shortfall = cint(sch["shortfall"])

		bits = [_("Peak week {0} wants {1} cuttings. Across {2} generations that "
		          "is {3} plantlets, rounded up to a whole planting area.").format(
			sizing["peak_week_label"], "{:,}".format(cint(sizing["peak_cuttings"])),
			self.generations, "{:,}".format(self.tc_to_order))]
		if cint(sch["sends_made"]):
			bits.append(_("Sent back to multiplication {0} time(s) out of {1} "
			              "allowed; the field is served first every week, so only "
			              "the surplus goes back.").format(
				cint(sch["sends_made"]), cint(sch["sends_allowed"])))
		else:
			bits.append(_("Nothing is sent back: the field asks for the whole cut, "
			              "so the pool has to be bought outright."))
		steps = sch.get("pool_steps") or []
		if len(steps) > 1:
			bits.append(_("The pool is thinned as demand falls, {0} -- held for the "
			              "biggest week left, not the biggest week of the year.")
			            .format(" then ".join(
				"{:,} from {}".format(cint(x["mothers"]), x["week_start"])
				for x in steps)))
		bits.append(_("Order by {0}; first cut {1}; the block is cleared on {2}.")
		            .format(self.order_by_date, self.first_cut_date,
		                    self.line_end_date))
		if not self.covers:
			bits.append(_("Short by {0} cuttings across {1} weeks.")
			            .format("{:,}".format(self.shortfall),
			                    self.weeks_required - self.weeks_met))
		for a in ps._assumptions(
				frappe.get_cached_doc("Crop Protocol Version", self.protocol)):
			bits.append(a)
		self.notes = " ".join(bits)

		self.set("generation_table", [])
		for g in sch.get("generations") or []:
			self.append("generation_table", g)
		self.set("schedule", [])
		for w in sch.get("weeks_table") or []:
			self.append("schedule", w)

		# A later line keeps the TC and cycles agreed for it by hand; a figure
		# being tried (flags.sf_line_choice = {line: (tc, cycles, agree)}) wins.
		kept = {cint(l.line_no): (cint(l.tc_to_order) or None, cint(l.multiplications), 1)
		        for l in (self.get("lines") or []) if cint(l.set_by_hand) and cint(l.line_no) > 1}
		kept.update(self.flags.get("sf_line_choice") or {})
		self.set("lines", [])
		self.append("lines", self._line_row(1, windows[0] if windows else None, sch,
		                                    cint(sizing["establishment_weeks"])))
		for n, win in enumerate(windows[1:], start=2):
			plan.flags.sf_line_window = win
			tc, cyc, by_hand = kept.get(n, (None, None, 0))
			if tc and cyc in (None, ""):
				got = ps.multiplications_for_tc(plan, cint(tc))
				cyc = cint(got["needed"]) if got else None
			sz = ps.peak_sizing(plan, cycles=cyc if cyc not in (None, "") else None)
			if not sz:
				continue
			sc = ps.peak_schedule(plan, sz, cycles=cint(cyc) if cyc not in (None, "") else cint(sz["suggested"]),
			                      tc=cint(tc) or None)
			if not sc:
				continue
			row = self._line_row(n, win, sc, cint(sz["establishment_weeks"]))
			row["set_by_hand"] = 1 if by_hand else 0
			self.append("lines", row)
			for g in sc.get("generations") or []:
				g = dict(g)
				g["generation"] = cint(g.get("generation")) + 100 * (n - 1)
				self.append("generation_table", g)
			for w in sc.get("weeks_table") or []:
				w = dict(w)
				w["generations_live"] = ", ".join(
					"L%d-%s" % (n, x.strip()) for x in (w.get("generations_live") or "").split(",") if x.strip())
				self.append("schedule", w)
			self.weeks_met = cint(self.weeks_met) + cint(sc["weeks_met"])
			self.weeks_required = cint(self.weeks_required) + cint(sc["weeks"])
			self.shortfall = cint(self.shortfall) + cint(sc["shortfall"])
			self.covers = 1 if (self.covers and sc["covers"]) else 0
			self.plants_to_field = cint(self.plants_to_field) + cint(sc["to_field"])
			self.cuttings_spare = cint(self.cuttings_spare) + cint(sc.get("cuttings_spare"))
			self.mothers_removed = cint(self.mothers_removed) + cint(sc.get("mothers_removed"))
			self.cuttings_required = cint(self.cuttings_required) + cint(sz["season_cuttings"])
			self.peak_pool = max(cint(self.peak_pool), cint(sc["peak_pool"]))
			self.notes = (self.notes or "") + " " + _(
				"Line {0} serves sticking weeks {1} to {2}, which the first line cannot reach: "
				"{3} TC multiplied {4} time(s), ordered by {5}, first cut {6}, cleared {7}.").format(
				n, ps._iso_label(win[0]), ps._iso_label(win[1]), "{:,}".format(cint(sc["tc"])),
				cint(sc["cycles"]), sc["order_by"], sc["first_cut_date"], sc["line_end_date"])
		plan.flags.sf_line_window = None
		self._merge_weeks()
		return True

	def _merge_weeks(self):
		"""One schedule row per week. Lines overlap (the next one is built up
		while the last still cuts), and two rows for one week read as a TC
		joining every week."""
		SUM = ("mothers_standing", "cuttings_cut", "to_multiplication", "to_field",
		       "cuttings_spare", "mothers_removed", "demand", "shortfall")
		by_week = {}
		for r in sorted(self.schedule, key=lambda r: str(r.week_start)):
			k = str(r.week_start)
			if k not in by_week:
				by_week[k] = r
				continue
			a = by_week[k]
			for f in SUM:
				if a.meta.has_field(f):
					a.set(f, cint(a.get(f)) + cint(r.get(f)))
			gens = [g.strip() for g in (a.generations_live or "").split(",") if g.strip()]
			gens += [g.strip() for g in (r.generations_live or "").split(",") if g.strip() and g.strip() not in gens]
			a.generations_live = ", ".join(gens)
			if r.get("event"):
				a.event = "; ".join(x for x in (a.get("event"), r.event) if x)
		rows = list(by_week.values())
		running = 0
		for i, r in enumerate(rows, start=1):
			r.idx = i
			if r.meta.has_field("cumulative_to_field"):
				running += cint(r.to_field)
				r.cumulative_to_field = running
		self.set("schedule", rows)

	def _line_row(self, n, win, sch, estab_weeks):
		return {
			"line_no": n,
			"from_week": "%s-W%02d" % getdate(win[0]).isocalendar()[:2] if win else "",
			"to_week": "%s-W%02d" % getdate(win[1]).isocalendar()[:2] if win else "",
			"tc_to_order": cint(sch["tc"]), "multiplications": cint(sch["cycles"]),
			"order_by_date": sch["order_by"],
			"tc_arrival_date": add_days(getdate(sch["first_cut_date"]), -7 * cint(estab_weeks)),
			"first_cut_date": sch["first_cut_date"], "line_end_date": sch["line_end_date"],
			"weeks_met": cint(sch["weeks_met"]), "weeks_required": cint(sch["weeks"]),
			"shortfall": cint(sch["shortfall"]),
		}


@frappe.whitelist()
def for_plan(production_plan, tc_to_order=None, multiplications=None,
             divert_weeks=None, line=None):
	"""Make or refresh the motherstock plan behind a production plan.

	With line 2 or later, the TC and cycles are that line's, set by hand; line 1
	and the header are left as they were."""
	existing = frappe.db.get_value("Summer Flower Motherstock Plan",
	                               {"production_plan": production_plan}, "name")
	doc = (frappe.get_doc("Summer Flower Motherstock Plan", existing) if existing
	       else frappe.new_doc("Summer Flower Motherstock Plan"))
	doc.production_plan = production_plan
	if cint(line) > 1:
		doc.flags.sf_line_choice = {cint(line): (
			cint(tc_to_order) or None,
			cint(multiplications) if multiplications not in (None, "") else None, 1)}
		doc.rebuild()
		doc.save()
		return doc.name
	if tc_to_order not in (None, ""):
		doc.tc_to_order = cint(tc_to_order)
	if multiplications not in (None, ""):
		doc.multiplications = cint(multiplications)
	doc.rebuild()
	doc.save()
	return doc.name
