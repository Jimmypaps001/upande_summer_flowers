# Copyright (c) 2026, James Kiruga and contributors
"""Roots go in by the trough, so the plan has to ask for them by the trough.

A trough is set with roots out of the coldstore and hands its plants over in
the roots route's own lifts (say 80% at sixteen weeks, 10% at eighteen, 10% at
twenty). Its size is what it hands over across those lifts. The week after its
last lift it is empty and can be set again.

Roots are the lumpy, slow way in; tissue culture can be ordered to the plant.
So the troughs are timed first -- full where the weeks they pay into can take
them, paced so that over the season the roots carry their share -- and TC
fills whatever each week still needs."""

import datetime
import math

from frappe.utils import cint, flt

WEEK = datetime.timedelta(weeks=1)


def _schedule(lifts):
	"""[(weeks after setting, fraction)], fractions adding to 1."""
	sched = sorted(((cint(L.get("weeks_after")), flt(L.get("share_pct")))
	                for L in (lifts or []) if flt(L.get("share_pct")) > 0),
	               key=lambda x: x[0])
	total = sum(p for _a, p in sched)
	return [(a, p / total) for a, p in sched] if total > 0 else []


def _split(plants, sched):
	"""A setting's plants, lift by lift; the last lift takes the remainder."""
	out, used = [], 0
	for i, (after, frac) in enumerate(sched):
		qty = (plants - used) if i == len(sched) - 1 else int(round(plants * frac))
		used += qty
		out.append((after, qty))
	return out


def plan_troughs(need, lifts, capacities, plants_per_root, roots_share):
	"""Which troughs to set, when, and how full, for a season's root share.

	need: {Monday of the planting week: plants to plant that week, all ways}.
	plants_per_root: plants one root puts in the ground.
	roots_share: the part of the season the roots are to carry, 0-1.
	"""
	empty = {"settings": [], "delivered": {}, "roots_total": 0,
	         "plants_total": 0, "troughs_used": 0}
	sched = _schedule(lifts)
	ppr = flt(plants_per_root)
	left = {k: cint(q) for k, q in (need or {}).items() if cint(q) > 0}
	caps = sorted(cint(c) for c in (capacities or []) if cint(c) > 0)
	share = max(0.0, min(1.0, flt(roots_share)))
	if not (sched and ppr > 0 and left and caps and share > 0):
		return empty

	weeks = sorted(left)
	# What the roots should have carried by the end of each week.
	target, run = {}, 0.0
	for w in weeks:
		run += left[w] * share
		target[w] = run
	budget = int(run)

	free_from = [None] * len(caps)  # per trough: the week it can be set again
	delivered, settings = {}, []

	def scheduled_by(week):
		return sum(q for w, q in delivered.items() if w <= week)

	def target_by(week):
		got = 0.0
		for w in weeks:
			if w > week:
				break
			got = target[w]
		return got

	a1, f1 = sched[0]

	def room(s, slack=0):
		"""Most plants a setting in week s can hand over without planting more
		than any week needs, or running the roots ahead of their share by more
		than `slack` plants in the week its first lift lands."""
		lift_room = min((left.get(s + a * WEEK, 0) / frac) for a, frac in sched)
		at = s + a1 * WEEK
		pace = (target_by(at) - scheduled_by(at) + slack) / f1
		return max(0, int(min(lift_room, pace, budget - sum(delivered.values()))))

	def setting(s, i, plants):
		roots = int(plants // ppr)
		plants = int(round(roots * ppr))
		if roots <= 0 or plants <= 0:
			return False
		rows = []
		for after, qty in _split(plants, sched):
			wk = s + after * WEEK
			if qty <= 0:
				continue
			delivered[wk] = delivered.get(wk, 0) + qty
			left[wk] = max(0, left.get(wk, 0) - qty)
			rows.append({"week": wk, "plants": qty})
		free_from[i] = s + (sched[-1][0] + 1) * WEEK
		settings.append({"set_week": s, "trough": i, "capacity_plants": caps[i],
		                 "plants": plants, "roots": roots,
		                 "fill_pct": round(plants * 100.0 / caps[i], 1),
		                 "deliveries": rows})
		return True

	first = weeks[0] - sched[-1][0] * WEEK
	last = weeks[-1] - sched[0][0] * WEEK

	def set_weeks():
		s = first
		while s <= last:
			yield s
			s += WEEK

	def free(s):
		return [i for i in range(len(caps)) if free_from[i] is None or free_from[i] <= s]

	# Full troughs first: set one wherever the weeks it pays into can take all
	# of it and the roots are a trough behind their share.
	for s in set_weeks():
		while True:
			idle = free(s)
			if not idle:
				break
			# A full trough may run the roots up to half its first lift ahead.
			want = room(s, slack=f1 * max(caps[i] for i in idle) / 2.0)
			fits = [i for i in idle if caps[i] <= want]
			if not fits:
				break
			i = max(fits, key=lambda i: caps[i])
			if not setting(s, i, caps[i]):
				break
	# Then part-filled ones, for what full troughs could not reach -- in the
	# smallest trough that takes it, so it is as full as it can be.
	for s in set_weeks():
		while True:
			want = room(s)
			if want < ppr:
				break
			idle = free(s)
			if not idle:
				break
			bigger = [i for i in idle if caps[i] >= want]
			i = (min(bigger, key=lambda i: caps[i]) if bigger
			     else max(idle, key=lambda i: caps[i]))
			if not setting(s, i, min(caps[i], want)):
				break

	settings.sort(key=lambda x: x["set_week"])
	return {
		"settings": settings,
		"delivered": delivered,
		"roots_total": sum(x["roots"] for x in settings),
		"plants_total": sum(x["plants"] for x in settings),
		"troughs_used": len(settings),
		"troughs_set": len({x["trough"] for x in settings}),
		"share_target": budget,
	}
