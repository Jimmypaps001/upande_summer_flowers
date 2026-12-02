# Copyright (c) 2026, James Kiruga and contributors
"""Supplier lead time, read from one place: the protocol's Suppliers table.

The lead used to be read from wherever a figure happened to be -- the hidden
supplier-lead field, the ways, the material route's bought row, the stage's
default (fifteen weeks for tissue culture), the settings -- and a supplier
row with 0 typed in fell through to whichever of those said 15. So a crop
whose suppliers deliver from stock was still planned fifteen weeks out.

Now the Suppliers and their cycles table is the only place a lead is typed:
Lead for tissue culture and anything else bought, Roots lead for roots.
Each house keeps its own lead for its own deliveries; where the plan needs
one figure for the crop it is the preferred house's, or else the longest,
so an order placed by it is in time for every house. No suppliers, no lead.

The other fields still exist because forty readers use them, but they are
written from the table on every save and never read as a source.
"""

import frappe
from frappe.utils import cint

SUPPLIERS = {"Crop Protocol": "custom_sf_suppliers", "Crop Protocol Version": "suppliers"}


def rows_of(doc):
	"""This farm's supplier rows: the farm's own, and the ones naming no farm."""
	dt = doc.get("doctype") or "Crop Protocol Version"
	rows = list(doc.get(SUPPLIERS.get(dt, "suppliers")) or [])
	if not rows and dt == "Crop Protocol Version":
		from upande_summer_flowers.summer_flowers.supply_cycles import _supplier_rows

		rows = _supplier_rows(doc)
	farm = doc.get("farm")
	return [r for r in rows if (r.get("supplier") or "").strip()
	        and (not r.get("farm") or not farm or r.get("farm") == farm)]


def is_roots(form):
	"""Roots, by stage or by form name. Roots taken off our own stock are not bought."""
	return (form or "").strip().lower() == "roots"


def field_for(form=None):
	"""The column a house's lead is read from for this form."""
	return "roots_lead_weeks" if is_roots(form) else "lead_weeks"


def lead(doc, form=None):
	"""The crop's lead in weeks for this form: the preferred house's, else the longest."""
	rows = rows_of(doc)
	if not rows:
		return 0
	field = field_for(form)
	preferred = [r for r in rows if cint(r.get("preferred"))]
	return max(cint(r.get(field)) for r in (preferred or rows))


def apply(doc, method=None):
	"""Write the table's lead into every field that carries a copy of it."""
	weeks = lead(doc)
	if doc.get("doctype") == "Crop Protocol":
		fields, ways, route = ("custom_sf_supplier_lead_weeks",), "custom_sf_ways", "custom_sf_material_route"
		for n in ("m1", "m2"):
			if doc.get("custom_sf_%s_entry" % n):
				doc.set("custom_sf_%s_lead_weeks" % n, weeks)
	else:
		fields, ways, route = ("supplier_lead_weeks",), "ways", "material_route"
	for f in fields:
		if doc.meta.has_field(f):
			doc.set(f, weeks)
	from upande_summer_flowers.summer_flowers.crop_routes import ROUTES

	for w in doc.get(ways) or []:
		if cint(w.get("bought")):
			w.lead_weeks = lead(doc, (ROUTES.get(w.route) or [None])[0])
	for r in doc.get(route) or []:
		if cint(r.get("is_purchase")):
			r.lead_weeks = lead(doc, r.get("stage"))
	return weeks
