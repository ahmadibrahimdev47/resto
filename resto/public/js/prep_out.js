// A prepared ingredient ran out (D-327, D-328, D-330): one short line on a screen, whatever how many
// ran out and how many dishes use them; «عرض» lists them, each with its own «نفد اليوم» / «ليس الآن».
frappe.provide("resto.prep_out");

const SHOWN_DISHES = 5;
const esc = (s) => frappe.utils.escape_html(s == null ? "" : String(s));

// The first dishes and how many more: «أ، ب، ج، د، هـ و3 غيرها».
resto.prep_out.dish_names = function (dishes, shown = SHOWN_DISHES) {
	const names = (dishes || []).map((d) => esc(d.item_name || d.item_code));
	const more = names.length - shown;
	return names.slice(0, shown).join("، ") + (more > 0 ? ` ${__("and {0} more", [more], "Resto Sold Out")}` : "");
};

// «نفد من التحضير (2): أ، ب · الأطباق التي تستخدمها: 63»
resto.prep_out.summary = function (list) {
	const names = list.map((p) => esc(p.prep_name || p.prep_item));
	const dishes = new Set();
	list.forEach((p) => p.dishes.forEach((d) => dishes.add(d.item_code)));
	const shown = names.slice(0, 3).join("، ") + (names.length > 3 ? "…" : "");
	return `<b>${__("Ran out of prep ({0}): {1}", [list.length, shown], "Resto Sold Out")}</b>
		<span>· ${__("Dishes on the menu that use them: {0}", [dishes.size], "Resto Sold Out")}</span>`;
};

// «ليس الآن» on the line: every one shown, until each is stocked again and runs out again.
resto.prep_out.dismiss_all = function (list) {
	return frappe.xcall("resto.resto.sold_out.suggestion_dismiss_all", { prep_items: list.map((p) => p.prep_item) });
};

// «عرض»: one row per ingredient. on_answer(prep_item, sold_out_state) when one is answered.
// Each row ticks the dishes to close (all at first, D-331) and, for whoever records prep, «تحضير».
resto.prep_out.dialog = function (list, { can_mark, station, on_answer }) {
	const left = list.slice();
	const d = new frappe.ui.Dialog({
		title: __("Ran out of prep", null, "Resto Sold Out"),
		size: "large",
		fields: [{ fieldname: "rows", fieldtype: "HTML" }],
	});
	// The dishes unticked per ingredient: kept when another row is answered and the list drawn again.
	const off = {};
	const dish = (p, x, hidden) =>
		`<label class="resto-po-dish${hidden ? " resto-po-more" : ""}"${hidden ? ' style="display:none"' : ""}>
			<input type="checkbox" data-dish="${esc(x.item_code)}" ${(off[p.prep_item] || new Set()).has(x.item_code) ? "" : "checked"}> ${esc(x.item_name || x.item_code)}</label>`;
	// «المحدد: 12 من 45» and «تحديد الكل» / «إلغاء الكل», over all the row's dishes, hidden ones too.
	const count = ($row) => {
		const $all = $row.find("[data-dish]");
		const on = $all.filter(":checked").length;
		$row.find(".resto-po-count").text(__("Ticked: {0} of {1}", [on, $all.length], "Resto Sold Out"));
		$row.find(".resto-po-toggle").text(on === $all.length ? __("Untick All", null, "Resto Sold Out") : __("Tick All", null, "Resto Sold Out"));
		off[$row.attr("data-prep")] = new Set($all.not(":checked").map((n, el) => $(el).attr("data-dish")).get());
	};
	const draw = () => {
		if (!left.length) return d.hide();
		d.fields_dict.rows.$wrapper.html(
			`<div class="resto-po-list">${left
				.map((p) => {
					const more = p.dishes.length - SHOWN_DISHES;
					return `<div class="resto-po-row" data-prep="${esc(p.prep_item)}">
						<div class="resto-po-head"><b>${__('"{0}" ran out of prep.', [esc(p.prep_name || p.prep_item)], "Resto Sold Out")}</b>
						<span class="text-muted small">${__("Tick the dishes to make «Sold Out Today»", null, "Resto Sold Out")}</span>
						<a href="#" class="resto-po-toggle small"></a><span class="resto-po-count text-muted small"></span></div>
						<div class="resto-po-dishes">${p.dishes.map((x, n) => dish(p, x, n >= SHOWN_DISHES)).join("")}
						${more > 0 ? `<a href="#" class="resto-po-all">${__("and {0} more", [more], "Resto Sold Out")}</a>` : ""}</div>
						<div class="resto-po-btns"><button class="btn btn-default btn-sm" data-act="suggestion_dismiss">${__("Not Now", null, "Resto Sold Out")}</button>
						${p.can_prep ? `<button class="btn btn-default btn-sm" data-act="prep">${__("Prep", null, "Resto Sold Out")}</button>` : ""}
						${can_mark ? `<button class="btn btn-warning btn-sm" data-act="suggestion_mark">${__("Sold Out Today")}</button>` : ""}</div></div>`;
				})
				.join("")}</div>
			<style>.resto-po-list{display:flex;flex-direction:column;gap:10px}
			.resto-po-row{display:flex;flex-direction:column;gap:6px;padding:8px 0;border-bottom:1px solid var(--border-color)}
			.resto-po-row:last-child{border-bottom:0}.resto-po-head{display:flex;flex-wrap:wrap;gap:8px;align-items:baseline}
			.resto-po-dishes{display:flex;flex-wrap:wrap;gap:4px 14px}.resto-po-dish{margin:0;font-weight:normal;cursor:pointer}
			.resto-po-btns{display:flex;gap:6px;justify-content:flex-end}</style>`
		);
		d.fields_dict.rows.$wrapper.find(".resto-po-row").each((n, el) => count($(el)));
	};
	const done = (prep_item, state) => {
		left.splice(left.findIndex((p) => p.prep_item === prep_item), 1);
		on_answer && on_answer(prep_item, state);
		draw();
	};
	const $w = d.fields_dict.rows.$wrapper;
	$w.on("click", ".resto-po-all", (e) => {
		e.preventDefault();
		$(e.currentTarget).hide().closest(".resto-po-dishes").find(".resto-po-more").show();
	});
	$w.on("change", "[data-dish]", (e) => count($(e.currentTarget).closest("[data-prep]")));
	$w.on("click", ".resto-po-toggle", (e) => {
		e.preventDefault();
		const $row = $(e.currentTarget).closest("[data-prep]");
		const $all = $row.find("[data-dish]");
		$all.prop("checked", $all.filter(":checked").length !== $all.length);
		count($row);
	});
	$w.on("click", "[data-act]", async (e) => {
		const $b = $(e.currentTarget);
		const $row = $b.closest("[data-prep]");
		const prep_item = $row.attr("data-prep");
		const method = $b.attr("data-act");
		if (method === "prep") return prep(left.find((p) => p.prep_item === prep_item), done);
		const args = { prep_item };
		if (method === "suggestion_mark") {
			args.station = station || null;
			args.dishes = $row.find("[data-dish]:checked").map((n, el) => $(el).attr("data-dish")).get();
			if (!args.dishes.length) return frappe.show_alert({ message: __("Tick at least one dish", null, "Resto Sold Out"), indicator: "orange" });
		}
		$row.find("button").prop("disabled", true);
		try {
			done(prep_item, await frappe.xcall(`resto.resto.sold_out.${method}`, args));
		} catch (err) {
			$row.find("button").prop("disabled", false);
		}
	});
	draw();
	d.show();
	return d;
};

// «تحضير»: the prepared quantity, recorded as the daily prep (D-331). In stock at once for whoever
// submits the prep; else waiting for the manager, and the run-out stays.
function prep(p, done) {
	if (!p) return;
	const hint = flt(p.yield_qty) ? __("Recipe yield: {0} {1}", [flt(p.yield_qty), __(p.yield_uom || p.uom || "")], "Resto Sold Out") : "";
	const d = new frappe.ui.Dialog({
		title: __("Prep {0}", [esc(p.prep_name || p.prep_item)], "Resto Sold Out"),
		fields: [
			{
				fieldname: "qty",
				fieldtype: "Float",
				label: __("Prepared Quantity ({0})", [__(p.uom || "")], "Resto Sold Out"),
				description: hint,
				reqd: 1,
			},
		],
		primary_action_label: __("Save"),
		primary_action: async ({ qty }) => {
			d.disable_primary_action();
			try {
				const r = await frappe.xcall("resto.resto.sold_out.quick_prep", { prep_item: p.prep_item, qty });
				d.hide();
				if (r.submitted) {
					const said = __("Prep recorded: {0}", [r.name], "Resto Sold Out");
					// Stock below zero before it: a short note, not the stock ledger's warning (D-332).
					if (r.note) frappe.msgprint({ title: __("Prep Recorded", null, "Resto Sold Out"), message: `${said}<br>${__("Note:", null, "Resto Sold Out")} ${r.note}`, indicator: "blue" });
					else frappe.show_alert({ message: said, indicator: "green" });
					done(p.prep_item, r.state);
				} else {
					frappe.msgprint(__("The prep is recorded and waits for the manager's approval", null, "Resto Sold Out"));
				}
			} finally {
				d.enable_primary_action();
			}
		},
	});
	d.show();
}
