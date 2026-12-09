// Copyright (c) 2026, James Kiruga and contributors
// For license information, please see license.txt

frappe.ui.form.on("Summer Flower Propagation Plan", {
	refresh(frm) {
		show_app_actuals(frm);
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

// What the propagation app recorded for this plan.
function show_app_actuals(frm) {
	const f = frm.fields_dict.app_html;
	if (!f) return;
	if (frm.is_new()) return f.$wrapper.html("");
	const esc = (v) => frappe.utils.escape_html(v == null ? "" : String(v));
	const n = (v) => (+v ? Math.round(+v).toLocaleString() : "");
	const link = (dt, name) => name ? `<a href="/app/${frappe.router.slug(dt)}/${encodeURIComponent(name)}">${esc(name)}</a>` : "";
	const table = (head, rows) => `<div style="overflow-x:auto"><table class="table table-bordered table-sm" style="font-size:12px">`
		+ `<thead><tr>${head.map((h) => `<th${h[1] ? ' style="text-align:right"' : ""}>${h[0]}</th>`).join("")}</tr></thead>`
		+ `<tbody>${rows.join("")}</tbody></table></div>`;
	const tr = (cells) => `<tr>${cells.map((c) => `<td${c[1] ? ' style="text-align:right"' : ""}>${c[0]}</td>`).join("")}</tr>`;
	f.$wrapper.html(`<div class="text-muted">Loading…</div>`);
	frappe.call("upande_summer_flowers.summer_flowers.propagation_actuals.app_actuals", { plan: frm.doc.name }).then((r) => {
		const d = r.message || {};
		if (!d.installed) return f.$wrapper.html(`<div class="text-muted">The propagation app is not installed on this site.</div>`);
		const t = d.totals;
		let h = `<div style="display:flex;gap:24px;flex-wrap:wrap;margin:6px 0 14px">`
			+ [["Arrived", t.arrived, `of ${n(t.planned_in) || 0} planned`], ["Put on the bench", t.put_in], ["Died", t.died],
				["Standing", t.standing], ["To the farm", t.to_farm, `of ${n(t.planned_out) || 0} planned`]]
				.map(([l, v, sub]) => `<div><div class="text-muted" style="font-size:11px">${l}</div><div style="font-size:18px;font-weight:600">${n(v) || 0}</div>${sub ? `<div class="text-muted" style="font-size:11px">${sub}</div>` : ""}</div>`).join("")
			+ `</div>`;
		if (!d.weeks.length) {
			h += `<div class="text-muted">Nothing recorded in the propagation app for this plan yet. Arrivals checked in against this plan, and the batches made from them, show here.</div>`;
			return f.$wrapper.html(h);
		}
		h += `<h6>Week by week</h6>` + table([["Week"], ["Arrived", 1], ["Put on the bench", 1], ["Died", 1], ["To the farm", 1]],
			d.weeks.map((w) => tr([[esc(w.week)], [n(w.arrived), 1], [n(w.put_in), 1], [n(w.died), 1], [n(w.to_farm), 1]])));
		h += `<h6>Arrivals</h6>` + table([["Consignment"], ["Arrived"], ["From"], ["Received", 1], ["Accepted", 1], ["Rejected", 1], ["Status"]],
			d.consignments.map((c) => tr([[link("Plant Consignment", c.name)], [esc(c.arrival_date)], [esc(c.supplier)], [n(c.qty_received), 1], [n(c.qty_accepted), 1], [n(c.qty_rejected), 1], [esc(c.status)]])));
		h += `<h6>Batches</h6>` + table([["Batch"], ["Started"], ["Stage"], ["Put in", 1], ["Died", 1], ["Standing", 1], ["To the farm", 1], ["Success", 1]],
			d.batches.map((b) => tr([[link("Propagation Batch", b.name)], [esc(b.start_date)], [esc(b.current_stage)], [n(b.total_cuttings_actual || b.total_cuttings_received), 1], [n(b.total_mortality), 1], [n(Math.max(0, (b.total_survived || 0) - (b.total_dispatched || 0))), 1], [n(b.total_dispatched), 1], [b.success_rate ? Math.round(b.success_rate) + "%" : "", 1]])));
		if (d.dispatches.length)
			h += `<h6>To the farm</h6>` + table([["Dispatch"], ["Date"], ["Batch"], ["Plants", 1], ["To"]],
				d.dispatches.map((s) => tr([[link("Seedling Dispatch", s.name)], [esc(s.dispatch_date)], [esc(s.propagation_batch)], [n(s.qty_dispatched), 1], [esc(s.target_greenhouse || s.farm)]])));
		f.$wrapper.html(h);
	});
}
