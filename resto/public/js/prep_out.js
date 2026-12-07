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

// «عرض»: one row per ingredient. on_answer(prep_item, sold_out_state) after each answer.
resto.prep_out.dialog = function (list, { can_mark, station, on_answer }) {
	const left = list.slice();
	const d = new frappe.ui.Dialog({
		title: __("Ran out of prep", null, "Resto Sold Out"),
		fields: [{ fieldname: "rows", fieldtype: "HTML" }],
	});
	const draw = () => {
		if (!left.length) return d.hide();
		d.fields_dict.rows.$wrapper.html(
			`<div class="resto-po-list">${left
				.map(
					(p) => `<div class="resto-po-row" data-prep="${esc(p.prep_item)}">
						<div><b>${__('"{0}" ran out of prep.', [esc(p.prep_name || p.prep_item)], "Resto Sold Out")}</b>
						<div class="text-muted small">${__("The dishes that use it: {0}. Make them «Sold Out Today»?", [resto.prep_out.dish_names(p.dishes)], "Resto Sold Out")}</div></div>
						<div class="resto-po-btns"><button class="btn btn-default btn-sm" data-act="suggestion_dismiss">${__("Not Now", null, "Resto Sold Out")}</button>
						${can_mark ? `<button class="btn btn-warning btn-sm" data-act="suggestion_mark">${__("Sold Out Today")}</button>` : ""}</div></div>`
				)
				.join("")}</div>
			<style>.resto-po-list{display:flex;flex-direction:column;gap:10px}
			.resto-po-row{display:flex;flex-wrap:wrap;gap:8px;align-items:center;justify-content:space-between;padding:8px 0;border-bottom:1px solid var(--border-color)}
			.resto-po-row:last-child{border-bottom:0}.resto-po-row>div:first-child{flex:1;min-width:200px}
			.resto-po-btns{display:flex;gap:6px}</style>`
		);
	};
	d.fields_dict.rows.$wrapper.on("click", "[data-act]", async (e) => {
		const $b = $(e.currentTarget);
		const $row = $b.closest("[data-prep]");
		const prep_item = $row.attr("data-prep");
		const method = $b.attr("data-act");
		$row.find("button").prop("disabled", true);
		try {
			const r = await frappe.xcall(`resto.resto.sold_out.${method}`, {
				prep_item,
				...(method === "suggestion_mark" ? { station: station || null } : {}),
			});
			left.splice(left.findIndex((p) => p.prep_item === prep_item), 1);
			on_answer && on_answer(prep_item, r);
			draw();
		} catch (err) {
			$row.find("button").prop("disabled", false);
		}
	});
	draw();
	d.show();
	return d;
};
