// The motherstock line for one production plan: TC -> multiplication cycles -> cuttings against demand.
// window.sfMotherstock.load(el, plan) draws it from planning_api.motherstock_line.
(function () {
	const M = "upande_summer_flowers.summer_flowers.planning_api.motherstock_line";
	const esc = (s) => frappe.utils.escape_html(s == null ? "" : String(s));
	const num = (n) => (n ? Number(n).toLocaleString() : "0");
	const day = (d) => (d ? frappe.datetime.str_to_user(d) : "");

	function isoWeek(d) {
		const t = new Date(d + "T00:00:00");
		t.setDate(t.getDate() + 4 - (t.getDay() || 7));
		const y = t.getFullYear();
		const w = Math.ceil(((t - new Date(y, 0, 1)) / 86400000 + 1) / 7);
		return `${y}-W${String(w).padStart(2, "0")}`;
	}

	const CSS = `<style>
		.sfms { font-size: 13px; }
		.sfms h5 { margin: 18px 0 8px; font-weight: 600; }
		.sfms .tiles { display: flex; flex-wrap: wrap; gap: 8px; }
		.sfms .tile { border: 1px solid var(--border-color); border-radius: 8px; padding: 8px 12px; min-width: 150px; }
		.sfms .tile b { display: block; font-size: 16px; }
		.sfms .tile span { color: var(--text-muted); font-size: 12px; }
		.sfms .bad { color: var(--red-600); }
		.sfms .good { color: var(--green-600); }
		.sfms .ramp { display: flex; gap: 6px; align-items: flex-end; height: 70px; }
		.sfms .ramp div { width: 46px; background: var(--green-100); border-radius: 4px 4px 0 0; text-align: center; font-size: 11px; display: flex; flex-direction: column; justify-content: flex-end; }
		.sfms .ramp-lbl { display: flex; gap: 6px; font-size: 11px; color: var(--text-muted); }
		.sfms .ramp-lbl span { width: 46px; text-align: center; }
		.sfms table { width: 100%; border-collapse: collapse; }
		.sfms th, .sfms td { padding: 4px 8px; border-bottom: 1px solid var(--border-color); text-align: right; white-space: nowrap; }
		.sfms th:first-child, .sfms td:first-child, .sfms td.txt, .sfms th.txt { text-align: left; }
		.sfms td.txt { white-space: normal; }
		.sfms .scroll { max-height: 420px; overflow: auto; border: 1px solid var(--border-color); border-radius: 8px; }
		.sfms .scroll th { position: sticky; top: 0; background: var(--fg-color); }
		.sfms tr.short td { background: var(--red-50); }
		.sfms tr.event td.txt { font-weight: 600; }
		.sfms .note { color: var(--text-muted); margin-top: 6px; }
		.sfms table.opts tr { cursor: pointer; }
		.sfms table.opts tr:hover td { background: var(--subtle-fg); }
		.sfms table.opts tr.on td { background: var(--green-50); font-weight: 600; }
		.sfms .delta { font-size: 12px; color: var(--text-muted); }
	</style>`;

	function tiles(c, r) {
		const f = r.protocol_figures || {};
		const t = (v, l, cls) => `<div class="tile"><b class="${cls || ""}">${v}</b><span>${l}</span></div>`;
		return `<div class="tiles">
			${t(num(c.tc), __("TC plants to order"))}
			${t(day(c.order_by), __("Order by"), c.order_late ? "bad" : "")}
			${t(`${c.multiplications} ${__("of")} ${f.max_multiplications || "?"}`, __("Multiplication cycles"))}
			${t(day(c.first_cut_date), __("First cut"))}
			${t(num(c.peak_pool), __("Most mothers at once"))}
			${t(`${c.weeks_met} ${__("of")} ${c.weeks}`, __("Demand weeks covered"), c.covers ? "good" : "bad")}
			${c.shortfall ? t(num(c.shortfall), __("Cuttings short"), "bad") : ""}
		</div>`;
	}

	function ramp(r) {
		const rows = r.ramp || [];
		if (!rows.length) return "";
		const f = r.protocol_figures || {};
		const bars = rows.map((x) => `<div style="height:${Math.max(12, x.pct * 0.7)}px">${x.pct}%</div>`).join("");
		const lbl = rows.map((x) => `<span>${__("Week")} ${x.week}</span>`).join("");
		return `<h5>${__("Build-up: how much a new mother cuts each week")}</h5>
			<div class="ramp">${bars}</div><div class="ramp-lbl">${lbl}</div>
			<div class="note">${__("After its first cut a mother gives this share of full cutting, reaching full at")} ${num(f.cuttings_per_mother_per_week)} ${__("cutting(s) per mother per week. Establishment before the first cut:")} ${f.establishment_weeks || 0} ${__("weeks. A mother lives")} ${f.mother_life_weeks || 0} ${__("weeks.")}</div>`;
	}

	function generations(c) {
		const g = c.generations || [];
		if (!g.length) return "";
		const rows = g.map((x) => `<tr>
			<td>${x.generation === 1 ? __("TC (generation 1)") : `${__("Cycle")} ${x.generation - 1} (${__("generation")} ${x.generation})`}</td>
			<td>${num(x.mothers)}</td>
			<td>${day(x.stuck_date)}</td><td>${day(x.first_cut_date)}</td>
			<td>${x.cutting_weeks}</td><td>${day(x.expiry_date)}</td></tr>`).join("");
		return `<h5>${__("Multiplication cycles")}</h5>
			<table><thead><tr><th>${__("Batch")}</th><th>${__("Mothers")}</th>
			<th>${__("Stuck")}</th><th>${__("First cut")}</th><th>${__("Weeks cutting")}</th><th>${__("Ends")}</th></tr></thead>
			<tbody>${rows}</tbody></table>
			<div class="note">${__("Each cycle takes a cutting from every standing mother and roots it, so the pool doubles: multiply once and you buy half the TC, twice and you buy a quarter. A round is cut just early enough to establish by the week demand needs it, and only as big as that demand. Everything raised from the first motherstock ends with it, one motherstock life after its first cut.")}</div>`;
	}

	function weeks(c) {
		const w = c.weeks_table || [];
		if (!w.length) return "";
		const rows = w.map((x) => {
			const cls = [x.shortfall ? "short" : "", x.event ? "event" : ""].join(" ");
			return `<tr class="${cls}">
				<td>${x.week_start ? isoWeek(x.week_start) : ""}</td>
				<td class="txt">${esc(x.event)}</td>
				<td>${num(x.mothers_standing)}</td><td>${num(x.cuttings_cut)}</td>
				<td>${num(x.to_multiplication)}</td><td>${num(x.to_field)}</td>
				<td>${num(x.demand)}</td><td class="${x.shortfall ? "bad" : ""}">${num(x.shortfall)}</td>
				<td>${num(x.cuttings_spare)}</td></tr>`;
		}).join("");
		return `<h5>${__("Cutting week by week, against demand")}</h5>
			<div class="scroll"><table><thead><tr><th>${__("Week")}</th><th class="txt">${__("What happens")}</th>
			<th>${__("Mothers")}</th><th>${__("Cut")}</th><th>${__("To next cycle")}</th><th>${__("To the field")}</th>
			<th>${__("Demand")}</th><th>${__("Short")}</th><th>${__("Spare")}</th></tr></thead>
			<tbody>${rows}</tbody></table></div>
			<div class="note">${__("Red rows are weeks the cuttings do not meet demand. Early weeks cut less because of the build-up above. Cuttings sent to the field root and then harden before planting; cuttings sent back to multiply do not harden.")}</div>`;
	}

	// Every cycle count side by side, so switching 0 -> 1 -> 2 shows what it does to
	// the TC bought, the order date, the time to a full pool and the demand covered.
	function options(r, c) {
		const opts = r.options || [];
		if (!opts.length) return "";
		const base = opts[0];
		const wk = (a, b) => Math.round((frappe.datetime.str_to_obj(b) - frappe.datetime.str_to_obj(a)) / 6048e5);
		const rows = opts.map((o) => {
			const on = o.cycles === c.multiplications ? "on" : "";
			const earlier = o.cycles && base.order_by ? wk(o.order_by, base.order_by) : 0;
			const saved = o.cycles ? base.buy - o.buy : 0;
			return `<tr class="${on}" data-cycles="${o.cycles}">
				<td>${o.cycles === 0 ? __("0 (buy it all)") : o.cycles}${o.cycles === (r.peak || {}).suggested ? " ★" : ""}</td>
				<td>${num(o.buy)}${saved ? `<div class="delta">${num(saved)} ${__("fewer")}</div>` : ""}</td>
				<td>${day(o.order_by)}${earlier ? `<div class="delta">${earlier} ${__("wk earlier")}</div>` : ""}</td>
				<td>${o.weeks_to_full_pool}</td>
				<td>${day(o.first_cut)}</td>
				<td>${num(o.pool)}</td>
				<td class="${o.covers_season ? "good" : "bad"}">${o.weeks_met} ${__("of")} ${(r.need || {}).weeks || c.weeks}</td>
				<td class="${o.shortfall ? "bad" : ""}">${num(o.shortfall)}</td></tr>`;
		}).join("");
		return `<h5>${__("Multiply how many times? Click a row to see its line")}</h5>
			<table class="opts"><thead><tr><th>${__("Cycles")}</th><th>${__("TC to buy")}</th><th>${__("Order by")}</th>
			<th>${__("Weeks from TC to full pool")}</th><th>${__("First cut")}</th><th>${__("Most mothers")}</th>
			<th>${__("Demand weeks covered")}</th><th>${__("Cuttings short")}</th></tr></thead><tbody>${rows}</tbody></table>
			<div class="note">${__("Each cycle halves the TC but adds a round of rooting and establishment, so the order goes in earlier. ★ = the protocol's cycles.")}</div>`;
	}


	// More than one motherstock line: the demand is further apart than one line
	// lives, so each stretch has its own TC order.
	function linesTable(r) {
		const L = r.lines || [];
		if (L.length < 2) return "";
		const d = (x) => (x ? frappe.datetime.str_to_user(String(x).slice(0, 10)) : "");
		return `<div style="margin:6px 0 10px;padding:8px 10px;border:1px solid var(--border-color);border-radius:6px">`
			+ `<b>${L.length} motherstock lines.</b> The demand is further apart than one line lives (52 weeks from its first cut), so each stretch gets its own TC order. Below is line ${r.line || 1}.`
			+ `<table class="table table-sm" style="font-size:12px;margin:6px 0 0"><thead><tr><th>Line</th><th>Sticking weeks</th><th class="text-right">TC</th><th class="text-right">Multiply</th><th>Order by</th><th>First cut</th><th>Cleared</th><th class="text-right">Weeks met</th></tr></thead><tbody>`
			+ L.map((l) => `<tr${l.line === (r.line || 1) ? ' style="font-weight:600"' : ""}><td>${l.line}</td><td>${l.from_label} – ${l.to_label}</td><td class="text-right">${(l.tc || 0).toLocaleString()}</td>`
				+ `<td class="text-right">${l.multiplications}</td><td>${d(l.order_by)}</td><td>${d(l.first_cut)}</td><td>${d(l.cleared)}</td>`
				+ `<td class="text-right"${l.shortfall ? ' style="color:var(--red-600)"' : ""}>${l.weeks_met} / ${l.weeks}</td></tr>`).join("")
			+ `</tbody></table></div>`;
	}

	function draw(el, r) {
		const c = r && r.chosen;
		if (!r || !r.plan) {
			el.innerHTML = `<div class="text-muted">${__("No production plan to read.")}</div>`;
			return;
		}
		if (r.propagates === false || !c) {
			el.innerHTML = `<div class="text-muted">${__("This crop has no motherstock line: it is not raised from TC mothers, or its protocol is missing the figures to work one out.")}</div>`;
			return;
		}
		const assumed = (r.assumed || []).map((a) => `<li>${esc(a)}</li>`).join("");
		el.innerHTML = `${CSS}<div class="sfms">${linesTable(r)}${options(r, c)}<h5>${__("The line at")} ${c.multiplications} ${__("cycle(s)")}</h5>${tiles(c, r)}${ramp(r)}${generations(c)}${weeks(c)}
			${assumed ? `<h5>${__("Assumed")}</h5><ul class="note">${assumed}</ul>` : ""}</div>`;
		el.querySelectorAll("table.opts tr[data-cycles]").forEach((tr) => {
			tr.addEventListener("click", () => window.sfMotherstock.load(el, r.plan, Number(tr.dataset.cycles)));
		});
	}

	window.sfMotherstock = {
		load(el, plan, cycles) {
			el.innerHTML = `<div class="text-muted">${__("Working out the motherstock line…")}</div>`;
			const args = { plan };
			if (cycles !== undefined && cycles !== null) args.multiplications = cycles;
			frappe.call({ method: M, args, type: "GET" })
				.then((res) => draw(el, res.message))
				.catch(() => { el.innerHTML = `<div class="text-muted">${__("Could not work out the motherstock line.")}</div>`; });
		},
		draw,
	};
})();
