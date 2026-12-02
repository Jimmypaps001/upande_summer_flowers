"""Seed each supplier's Roots lead from the Roots lead the protocol carries today.

The Suppliers table gains a Roots lead column. Where a protocol or version buys
roots, the lead its bought Roots row holds now (52 weeks on most) is copied to
its supplier rows, so the rewrite from the table that follows keeps it instead
of overwriting it with the tissue-culture lead. Runs before
lead_from_suppliers_table.
"""

import frappe
from frappe.utils import cint


def execute():
	if not frappe.db.has_column("Summer Flower Protocol Supplier", "roots_lead_weeks"):
		return
	done = 0
	for doctype, route in (("Crop Protocol", "custom_sf_material_route"),
	                       ("Crop Protocol Version", "material_route")):
		if not frappe.db.table_exists(doctype):
			continue
		rows = frappe.get_all("Crop Material Stage",
		                      filters={"parenttype": doctype, "parentfield": route,
		                               "is_purchase": 1, "stage": "Roots"},
		                      fields=["parent", "lead_weeks"])
		for r in rows:
			if not cint(r.lead_weeks):
				continue
			for s in frappe.get_all("Summer Flower Protocol Supplier",
			                        filters={"parenttype": doctype, "parent": r.parent,
			                                 "roots_lead_weeks": ["in", (0, None)]},
			                        pluck="name"):
				frappe.db.set_value("Summer Flower Protocol Supplier", s, "roots_lead_weeks",
				                    cint(r.lead_weeks), update_modified=False)
				done += 1
	frappe.db.commit()
	print("Roots lead seeded on %d supplier rows" % done)
