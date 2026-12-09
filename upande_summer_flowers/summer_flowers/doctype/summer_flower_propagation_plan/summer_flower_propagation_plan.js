// Copyright (c) 2026, James Kiruga and contributors
// For license information, please see license.txt

frappe.ui.form.on("Summer Flower Propagation Plan", {
	refresh(frm) {
		if (frm.is_new() || frm.doc.docstatus === 2) return;
		const record = (event) => frappe.new_doc("Summer Flower Propagation Actual", {
			propagation_plan: frm.doc.name, event, warehouse: frm.doc.propagation_unit,
			actual_date: frappe.datetime.get_today(),
		});
		frm.add_custom_button(__("Material arrived"), () => record("TC Received"), __("Record actual"));
		frm.add_custom_button(__("Plants to the farm"), () => record("Plants To Farm"), __("Record actual"));
		frm.add_custom_button(__("Loss"), () => record("Loss"), __("Record actual"));
	},
});
