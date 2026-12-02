"""Every copy of the supplier lead, rewritten from the protocol's Suppliers table.

Protocols and their versions -- superseded ones too, since a plan can still be
pinned to one -- carried leads from stage defaults (15 weeks for tissue
culture, 52 for roots) and from fields nobody could see. The table is now the
only source (leads.py); this brings the stored copies into line without
approving anything or writing a new version.
"""

import frappe


def execute():
	from upande_summer_flowers.summer_flowers import leads

	if not frappe.db.has_column("Crop Protocol", "custom_is_summer_flower"):
		return
	done = 0
	for doctype, filters in (("Crop Protocol", {"custom_is_summer_flower": 1}),
	                         ("Crop Protocol Version", {})):
		if not frappe.db.table_exists(doctype):
			continue
		for name in frappe.get_all(doctype, filters=filters, pluck="name"):
			doc = frappe.get_doc(doctype, name)
			if not leads.rows_of(doc):
				continue
			before = _copies(doc)
			leads.apply(doc)
			if _copies(doc) == before:
				continue
			for f in ("custom_sf_supplier_lead_weeks", "custom_sf_m1_lead_weeks",
			          "custom_sf_m2_lead_weeks", "supplier_lead_weeks"):
				if doc.meta.has_field(f):
					frappe.db.set_value(doctype, name, f, doc.get(f), update_modified=False)
			for table in ("custom_sf_ways", "custom_sf_material_route", "ways", "material_route"):
				for r in doc.get(table) or []:
					frappe.db.set_value(r.doctype, r.name, "lead_weeks", r.lead_weeks,
					                    update_modified=False)
			done += 1
	frappe.db.commit()
	print("supplier lead rewritten from the Suppliers table on %d records" % done)


def _copies(doc):
	out = [doc.get(f) for f in ("custom_sf_supplier_lead_weeks", "custom_sf_m1_lead_weeks",
	                            "custom_sf_m2_lead_weeks", "supplier_lead_weeks")]
	for table in ("custom_sf_ways", "custom_sf_material_route", "ways", "material_route"):
		out += [r.get("lead_weeks") for r in doc.get(table) or []]
	return out
