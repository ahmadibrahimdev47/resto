// The item setup sheet (D-299, D-335): each item on one row, a column per price list (the base list
// and each order type's own, D-298), then the item's default warehouse, its reorder level and
// quantity there, and what that warehouse holds now. Typed cells are saved together. Enter goes down
// a column, Tab along a row. A column pasted from a spreadsheet fills down from the cell; rows
// starting with an item's name fill that item's row whatever the order.

frappe.pages["resto-prices"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Item Setup", null, "Resto Prices"), single_column: true });
	wrapper.resto_prices = new RestoPrices(page);
};

frappe.pages["resto-prices"].on_page_show = function (wrapper) {
	const p = wrapper.resto_prices;
	if (p && p.loaded && !p.dirty_count()) p.load();
};

const NA = "—";

class RestoPrices {
	constructor(page) {
		this.page = page;
		this.items = [];
		this.cols = [];
		const esc = frappe.utils.escape_html;
		page.set_primary_action(__("Save", null, "Resto Prices"), () => this.save(), "save");
		page.add_inner_button(__("Suggest Reorder Levels", null, "Resto Prices"), () => this.suggest());
		page.add_inner_button(__("Items", null, "Resto Prices"), () => frappe.set_route("resto-items"));
		page.add_inner_button(__("Resto Settings"), () => frappe.set_route("Form", "Resto Settings"));
		const kinds = [
			["menu", __("Menu Dishes", null, "Resto Prices")],
			["raw", __("Raw Materials", null, "Resto Prices")],
			["prep", __("Prepared Items", null, "Resto Prices")],
			["all", __("All", null, "Resto Prices")],
		];
		$(page.body).html(`<style>${RestoPrices.css()}</style>
			<div class="rp-filters">
				<input type="search" class="form-control input-sm rp-search" placeholder="${esc(__("Search by name or code", null, "Resto Items"))}">
				<select class="form-control input-sm rp-kind" title="${esc(__("Kind", null, "Resto Prices"))}">${kinds
					.map(([v, l]) => `<option value="${v}">${esc(l)}</option>`)
					.join("")}</select>
				<select class="form-control input-sm rp-group"><option value="">${esc(__("All Groups", null, "Resto Items"))}</option></select>
				<span class="rp-state text-muted"></span>
			</div>
			<div class="rp-bulk" style="display:none">
				<span class="rp-bulk-n"></span>
				<label>${esc(__("Default Warehouse", null, "Resto Prices"))}</label>
				<select class="form-control input-sm rp-bulk-wh"></select>
				<button class="btn btn-sm btn-default rp-bulk-apply">${esc(__("Apply", null, "Resto Prices"))}</button>
			</div>
			<p class="rp-hint text-muted">${esc(
				__(
					"An empty cell in an order type's list sells the dish at the base price (shown faded). «—»: not for this item (no price for an item not sold, no warehouse or reorder for an item not stocked). Enter goes down, Tab goes across. Paste a column from a spreadsheet into a cell to fill down from it, or rows that start with the item name to fill each item's row.",
					null,
					"Resto Prices"
				)
			)}</p>
			<div class="rp-wrap"><table class="rp-table"><thead></thead><tbody></tbody></table></div>
			<div class="rp-more text-muted"></div>`);
		this.$body = $(page.body);
		this.$table = this.$body.find(".rp-table");
		let timer;
		this.$body.find(".rp-search").on("input", () => {
			clearTimeout(timer);
			timer = setTimeout(() => this.reload(), 300);
		});
		this.$body.find(".rp-group").on("change", () => this.reload());
		this.$body.find(".rp-kind").on("change", () => this.reload(true));
		this.$table.on("input change", ".rp-cell", (e) => this.changed($(e.currentTarget)));
		this.$table.on("keydown", ".rp-cell", (e) => this.keydown(e));
		this.$table.on("paste", ".rp-cell", (e) => this.paste(e));
		this.$table.on("focus", "input.rp-cell", (e) => e.currentTarget.select());
		this.$table.on("change", ".rp-tick", () => this.ticked());
		this.$table.on("change", ".rp-tick-all", (e) => {
			this.$table.find(".rp-tick").prop("checked", e.currentTarget.checked);
			this.ticked();
		});
		this.$table.on("click", "[data-other]", (e) => this.other_reorder(cint($(e.currentTarget).attr("data-other"))));
		this.$body.find(".rp-bulk-apply").on("click", () => this.apply_warehouse());
		$(document).on("keydown.resto_prices", (e) => {
			if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s" && frappe.get_route_str() === "resto-prices") {
				e.preventDefault();
				this.save();
			}
		});
		this.load();
	}

	// A change typed or pasted would be lost: asked first.
	reload(groups) {
		const go = () => {
			if (groups) this.$body.find(".rp-group").val("").find("option:not(:first)").remove();
			this.load();
		};
		if (!this.dirty_count()) return go();
		frappe.confirm(__("Changes you made are not saved yet. Drop them?", null, "Resto Prices"), go);
	}

	load(then) {
		const seq = (this.seq = (this.seq || 0) + 1);
		const b = this.$body;
		return frappe
			.call("resto.resto.prices.get_grid", {
				search: b.find(".rp-search").val(),
				item_group: b.find(".rp-group").val(),
				kind: b.find(".rp-kind").val(),
			})
			.then((r) => {
				if (seq !== this.seq) return;
				const d = r.message;
				this.loaded = true;
				this.items = d.items;
				this.warehouses = d.warehouses || [];
				this.kitchen = d.kitchen_warehouse;
				this.auto_reorder = d.auto_reorder;
				this.cols = [
					...d.columns.map((c) => ({ ...c, type: "price", key: `p:${c.price_list}` })),
					{ type: "warehouse", key: "warehouse" },
					{ type: "level", key: "level" },
					{ type: "qty", key: "qty" },
				];
				const $g = b.find(".rp-group");
				if ($g.find("option").length === 1) {
					const esc = frappe.utils.escape_html;
					$g.append(d.groups.map((g) => `<option value="${esc(g)}">${esc(__(g))}</option>`).join(""));
				}
				const esc = frappe.utils.escape_html;
				b.find(".rp-bulk-wh").html(this.warehouses.map((w) => `<option value="${esc(w)}">${esc(w)}</option>`).join(""));
				this.render();
				b.find(".rp-more").text(d.more ? __("Only the first {0} items are shown: search or choose a group.", [d.items.length], "Resto Prices") : "");
				then && then();
			});
	}

	// The saved value of a cell.
	was(it, col) {
		if (col.type === "price") return it.prices ? it.prices[col.price_list] : undefined;
		if (col.type === "warehouse") return it.warehouse || "";
		if (col.type === "level") return it.reorder_level;
		if (col.type === "qty") return it.reorder_qty;
	}

	applies(it, col) {
		return col.type === "price" ? !!it.prices : !!it.is_stock_item;
	}

	render() {
		const esc = frappe.utils.escape_html;
		const base = this.cols.find((c) => c.base);
		const head = this.cols
			.map((c) => {
				if (c.type !== "price") {
					const label = { warehouse: __("Default Warehouse", null, "Resto Prices"), level: __("Reorder Level", null, "Resto Items"), qty: __("Quantity to Order", null, "Resto Items") }[c.type];
					return `<th class="${c.type === "warehouse" ? "rp-wh" : "rp-num"}"><div class="rp-cname">${esc(label)}</div></th>`;
				}
				const types = c.types.map((t) => __(t, null, "Resto")).join(" · ");
				return `<th class="rp-num"><div class="rp-cname">${esc(c.price_list)}</div>
					<div class="rp-ctypes">${c.base ? `<b>${esc(__("Base", null, "Resto Prices"))}</b>${types ? " · " : ""}` : ""}${esc(types)}</div>
					<div class="rp-ctypes">${esc(c.currency || "")}</div></th>`;
			})
			.join("");
		this.$table.find("thead").html(`<tr><th class="rp-tick-th"><input type="checkbox" class="rp-tick-all"></th>
			<th class="rp-item">${esc(__("Item"))}</th><th>${esc(__("Unit", null, "Resto Prices"))}</th>${head}
			<th class="rp-num"><div class="rp-cname">${esc(__("Available Now", null, "Resto Prices"))}</div></th></tr>`);
		if (!this.items.length) {
			this.$table.find("tbody").html(`<tr><td colspan="${this.cols.length + 4}" class="rp-empty text-muted">${esc(__("No item matches", null, "Resto Items"))}</td></tr>`);
			return this.state();
		}
		this.$table.find("tbody").html(
			this.items
				.map((it, r) => {
					const fallback = base && it.prices ? it.prices[base.price_list] : null;
					const cells = this.cols
						.map((c, ci) => {
							if (!this.applies(it, c)) return `<td class="rp-num rp-na">${NA}</td>`;
							const v = this.was(it, c);
							if (c.type === "warehouse") {
								const opts = [
									...(it.warehouse ? [] : [`<option value="">${esc(this.kitchen ? `(${this.kitchen})` : "")}</option>`]),
									...this.warehouses.map((w) => `<option value="${esc(w)}" ${w === v ? "selected" : ""}>${esc(w)}</option>`),
								];
								const other = it.reorder_other
									? ` <a href="#" class="rp-other" data-other="${r}" title="${esc(__("Reorder levels in other warehouses", null, "Resto Prices"))}">+${it.reorder_other}</a>`
									: "";
								return `<td class="rp-wh"><select class="rp-cell rp-sel" data-r="${r}" data-c="${ci}">${opts.join("")}</select>${other}</td>`;
							}
							const ph = c.type === "price" && !c.base && fallback != null ? RestoPrices.show(fallback) : "";
							return `<td class="rp-num"><input type="text" inputmode="decimal" class="rp-cell rp-in" data-r="${r}" data-c="${ci}"
								value="${v == null ? "" : RestoPrices.show(v)}" placeholder="${esc(ph)}"></td>`;
						})
						.join("");
					const code = it.item_name && it.item_name !== it.name ? `<div class="rp-code">${esc(it.name)}</div>` : "";
					return `<tr data-item="${esc(it.name)}"><td class="rp-tick-td"><input type="checkbox" class="rp-tick" data-r="${r}"></td>
						<td class="rp-item"><div class="rp-iname">${esc(it.item_name || it.name)}</div>${code}</td>
						<td class="rp-uom">${esc(__(it.stock_uom || ""))}</td>${cells}${this.available(it)}</tr>`;
				})
				.join("")
		);
		this.ticked();
		this.state();
	}

	// «المتاح الآن»: red at or below the reorder level.
	available(it) {
		if (!it.is_stock_item) return `<td class="rp-num rp-na">${NA}</td>`;
		const low = it.reorder_level != null && flt(it.actual_qty) <= flt(it.reorder_level);
		return `<td class="rp-num rp-avail ${low ? "rp-low" : ""}">${RestoPrices.show(it.actual_qty, 3)}</td>`;
	}

	cell(r, c) {
		return this.$table.find(`.rp-cell[data-r="${r}"][data-c="${c}"]`);
	}

	// What a cell holds: a number, null (empty), or NaN (not a number).
	static parse(text) {
		const t = String(text == null ? "" : text)
			.replace(/[٠-٩]/g, (d) => d.charCodeAt(0) - 0x0660)
			.replace(/[۰-۹]/g, (d) => d.charCodeAt(0) - 0x06f0)
			.replace(/٫/g, ".")
			.replace(/[\s,٬ ]/g, "")
			.replace(/[^\d.\-]/g, (ch) => (/[a-z؀-ۿ]/i.test(ch) ? "x" : ""));
		if (!t) return null;
		const n = Number(t);
		return Number.isFinite(n) && n >= 0 ? n : NaN;
	}

	static show(v, places = 2) {
		const f = Math.pow(10, places);
		return String(Math.round(flt(v) * f) / f);
	}

	// Equal as shown: prices to 2 places, quantities to 3.
	static same(a, b, eps = 0.005) {
		if (a == null || b == null) return a == null && b == null;
		return Math.abs(a - b) < eps;
	}

	changed($cell) {
		const r = cint($cell.attr("data-r"));
		const c = cint($cell.attr("data-c"));
		const st = this.cell_state(this.items[r], this.cols[c], $cell.val());
		// Booleans only: jQuery's toggleClass flips the class on any other second argument.
		$cell.closest("td").toggleClass("rp-dirty", st.dirty).toggleClass("rp-bad", st.bad);
		$cell.attr("title", st.why ? __(st.why, null, "Resto Prices") : "");
		$cell.closest("tr").removeClass("rp-row-bad").removeAttr("title");
		this.state();
	}

	// A cell's state from what is in it: changed from what is saved, or not right (a word, a negative
	// number, the base list emptied, a warehouse not in the list).
	cell_state(it, col, text) {
		const was = this.was(it, col);
		if (col.type === "warehouse") {
			const bad = !!text && !this.warehouses.includes(text);
			return { now: text, bad, dirty: !bad && text !== was, why: bad ? "Not a warehouse" : "" };
		}
		const now = RestoPrices.parse(text);
		const why = Number.isNaN(now)
			? col.type === "price"
				? "Not a price"
				: "Not a quantity"
			: col.base && now == null && was != null
			? "The base list needs a price"
			: "";
		const bad = !!why;
		return { now, bad, dirty: !bad && !RestoPrices.same(was, now, col.type === "price" ? 0.005 : 0.0005), why };
	}

	dirty_count() {
		return this.$table ? this.$table.find("td.rp-dirty").length : 0;
	}

	state() {
		const n = this.dirty_count();
		const bad = this.$table.find("td.rp-bad").length;
		const parts = [];
		if (n) parts.push(__("{0} unsaved", [n], "Resto Prices"));
		if (bad) parts.push(__("{0} to fix", [bad], "Resto Prices"));
		this.$body.find(".rp-state").text(parts.join(" · ")).toggleClass("rp-warn", !!(n || bad));
	}

	keydown(e) {
		const $cell = $(e.currentTarget);
		const r = cint($cell.attr("data-r"));
		const c = cint($cell.attr("data-c"));
		const select = $cell.is("select");
		let to = null;
		if (e.key === "Enter") to = [e.shiftKey ? r - 1 : r + 1, c];
		else if (!select && e.key === "ArrowDown") to = [r + 1, c];
		else if (!select && e.key === "ArrowUp") to = [r - 1, c];
		else if (e.key === "Escape") {
			const was = this.was(this.items[r], this.cols[c]);
			$cell.val(was == null ? "" : select ? was : RestoPrices.show(was));
			return this.changed($cell);
		}
		if (!to) return;
		e.preventDefault();
		// Down the column, past the rows where the cell is «—».
		for (let rr = to[0]; rr >= 0 && rr < this.items.length; rr += to[0] > r ? 1 : -1) {
			const $to = this.cell(rr, c);
			if ($to.length) return $to.trigger("focus");
		}
	}

	// A warehouse pasted as text: the one whose name reads the same.
	match_warehouse(text) {
		const t = RestoPrices.norm(text);
		return this.warehouses.find((w) => RestoPrices.norm(w) === t) || this.warehouses.find((w) => RestoPrices.norm(w).startsWith(t)) || text;
	}

	static norm(v) {
		return String(v || "")
			.trim()
			.toLowerCase()
			.replace(/\s+/g, " ")
			.replace(/[ً-ْـ]/g, "")
			.replace(/[أإآ]/g, "ا")
			.replace(/ة/g, "ه")
			.replace(/ى/g, "ي");
	}

	set_cell($cell, value) {
		if ($cell.is("select")) {
			const w = value ? this.match_warehouse(value) : "";
			if (w && !$cell.find(`option[value="${CSS.escape(w)}"]`).length) $cell.append($("<option>").val(w).text(w));
			$cell.val(w);
		} else {
			$cell.val(value);
		}
		this.changed($cell);
	}

	// Pasted cells (D-299): rows of tab-separated values. A first cell that is not a number names the
	// item; otherwise the rows fill down from this cell, the values across from its column.
	paste(e) {
		const text = (e.originalEvent.clipboardData || window.clipboardData).getData("text") || "";
		if (!/[\t\n]/.test(text.replace(/\n+$/, ""))) return; // one value: typed as usual
		e.preventDefault();
		const $cell = $(e.currentTarget);
		const r0 = cint($cell.attr("data-r"));
		const c0 = cint($cell.attr("data-c"));
		const lines = text.replace(/\r/g, "").replace(/\n+$/, "").split("\n").map((l) => l.split("\t"));
		const named = lines.every((cells) => !cells[0].trim() || (cells.length > 1 && Number.isNaN(RestoPrices.parse(cells[0]))));
		const by_name = {};
		this.items.forEach((it, r) => {
			by_name[RestoPrices.norm(it.item_name)] = r;
			by_name[RestoPrices.norm(it.name)] = r;
		});
		let placed = 0;
		let skipped = 0;
		const missing = [];
		lines.forEach((cells, i) => {
			let r = r0 + i;
			let values = cells;
			if (named) {
				if (!cells[0].trim()) return;
				r = by_name[RestoPrices.norm(cells[0])];
				values = cells.slice(1);
				if (r == null) return missing.push(cells[0].trim());
			}
			values.forEach((v, j) => {
				const $to = this.cell(r, c0 + j);
				if (!$to.length) return skipped++;
				this.set_cell($to, v.trim());
				placed++;
			});
		});
		const msg = [__("{0} cells pasted", [placed], "Resto Prices")];
		if (skipped) msg.push(__("{0} outside the grid or not for the item were left out", [skipped], "Resto Prices"));
		if (missing.length) msg.push(__("Not found: {0}", [missing.slice(0, 5).map(frappe.utils.escape_html).join("، ")], "Resto Prices"));
		frappe.show_alert({ message: msg.join(" · "), indicator: missing.length || skipped ? "orange" : "green" }, 7);
	}

	ticked_rows() {
		return this.$table
			.find(".rp-tick:checked")
			.map((_, el) => cint(el.dataset.r))
			.get();
	}

	ticked() {
		const n = this.ticked_rows().length;
		this.$body.find(".rp-bulk").toggle(!!n);
		this.$body.find(".rp-bulk-n").text(__("{0} ticked", [n], "Resto Prices"));
		const all = this.$table.find(".rp-tick").length;
		this.$table.find(".rp-tick-all").prop("checked", !!all && n === all);
	}

	col_index(type) {
		return this.cols.findIndex((c) => c.type === type);
	}

	// «تطبيق على المحدد»: the warehouse chosen in the ticked rows, not saved yet.
	apply_warehouse() {
		const w = this.$body.find(".rp-bulk-wh").val();
		const c = this.col_index("warehouse");
		let n = 0;
		this.ticked_rows().forEach((r) => {
			const $cell = this.cell(r, c);
			if (!$cell.length) return;
			this.set_cell($cell, w);
			n++;
		});
		frappe.show_alert({ message: __("Set on {0} items: save to keep it", [n], "Resto Prices"), indicator: "blue" });
	}

	// «اقتراح الحد»: the ticked stock rows (all those shown when none is ticked), from what each used.
	suggest() {
		const wc = this.col_index("warehouse");
		const lc = this.col_index("level");
		let rows = this.ticked_rows();
		if (!rows.length) rows = this.items.map((_, r) => r);
		rows = rows.filter((r) => this.cell(r, lc).length);
		if (!rows.length) return frappe.msgprint(__("No stock item is shown", null, "Resto Prices"));
		frappe.prompt(
			[
				{
					fieldname: "days",
					fieldtype: "Int",
					label: __("Days", null, "Resto Prices"),
					default: 3,
					reqd: 1,
					description: __("The level is the average used a day over the last 30 days, times this many days.", null, "Resto Prices"),
				},
			],
			(v) => {
				const args = rows.map((r) => ({ item_code: this.items[r].name, warehouse: this.cell(r, wc).val() || this.kitchen }));
				frappe.xcall("resto.resto.prices.suggest_levels", { rows: JSON.stringify(args), days: v.days }).then((out) => {
					let n = 0;
					rows.forEach((r) => {
						const level = out[this.items[r].name];
						if (level == null) return;
						this.set_cell(this.cell(r, lc), RestoPrices.show(level, 3));
						n++;
					});
					frappe.show_alert(
						{ message: __("{0} levels suggested, {1} with nothing used left empty: check them, then save", [n, rows.length - n], "Resto Prices"), indicator: "blue" },
						8
					);
				});
			},
			__("Suggest Reorder Levels", null, "Resto Prices"),
			__("Suggest", null, "Resto Prices")
		);
	}

	// «+N»: the item's reorder levels in its other warehouses, in the reorder dialog.
	other_reorder(r) {
		const it = this.items[r];
		resto.reorder_dialog(it, {
			kitchen: this.kitchen,
			auto_reorder: this.auto_reorder,
			on_saved: () => {
				if (!this.dirty_count()) this.load();
			},
		});
		return false;
	}

	save() {
		if (this._saving) return;
		if (this.$table.find("td.rp-bad").length) {
			return frappe.msgprint(__("Fix the cells marked in red first", null, "Resto Prices"));
		}
		const changes = [];
		const reorder = new Set();
		this.$table.find("td.rp-dirty .rp-cell").each((_, el) => {
			const it = this.items[cint(el.dataset.r)];
			const col = this.cols[cint(el.dataset.c)];
			if (col.type === "price") changes.push({ item_code: it.name, price_list: col.price_list, rate: RestoPrices.parse(el.value) });
			else if (col.type === "warehouse") changes.push({ item_code: it.name, warehouse: el.value });
			else reorder.add(cint(el.dataset.r));
		});
		// The level and the quantity go together, as the row holds them.
		const [lc, qc] = [this.col_index("level"), this.col_index("qty")];
		reorder.forEach((r) => {
			changes.push({ item_code: this.items[r].name, level: RestoPrices.parse(this.cell(r, lc).val()), qty: RestoPrices.parse(this.cell(r, qc).val()) });
		});
		if (!changes.length) return frappe.show_alert({ message: __("Nothing changed", null, "Resto Prices"), indicator: "blue" });
		this._saving = true;
		frappe
			.call({ method: "resto.resto.prices.save_setup", args: { changes: JSON.stringify(changes) }, freeze: true })
			.then((r) => {
				const d = r.message || {};
				const failed = {};
				(d.errors || []).forEach((e) => (failed[e.item_code] = e.message));
				// What did not save is kept on the screen, as typed, with why.
				const keep = {};
				this.$table.find("td.rp-dirty .rp-cell").each((_, el) => {
					const it = this.items[cint(el.dataset.r)];
					if (!failed[it.name]) return;
					(keep[it.name] = keep[it.name] || {})[this.cols[cint(el.dataset.c)].key] = el.value;
				});
				this.load(() => {
					this.items.forEach((it, rr) => {
						if (!keep[it.name]) return;
						this.cols.forEach((col, ci) => {
							if (col.key in keep[it.name]) this.set_cell(this.cell(rr, ci), keep[it.name][col.key]);
						});
						this.$table.find(`tr[data-item="${CSS.escape(it.name)}"]`).addClass("rp-row-bad").attr("title", $("<div>").html(failed[it.name]).text());
					});
				});
				const saved = (d.saved || []).length;
				if (d.errors && d.errors.length) {
					frappe.msgprint({
						title: __("Some items were not saved", null, "Resto Prices"),
						message: `<p>${__("{0} items saved. These were not:", [saved], "Resto Prices")}</p><ul>${d.errors
							.map((e) => `<li><b>${frappe.utils.escape_html(e.item_code)}</b>: ${e.message}</li>`)
							.join("")}</ul>`,
						indicator: "orange",
					});
				} else {
					frappe.show_alert({ message: __("{0} items saved", [saved], "Resto Prices"), indicator: "green" });
				}
			})
			.always(() => {
				this._saving = false;
			});
	}

	static css() {
		return `
		.rp-filters { display:flex; flex-wrap:wrap; align-items:center; gap:8px; margin-bottom:8px; }
		.rp-filters .rp-search { flex:1 1 220px; min-width:180px; }
		.rp-filters select { flex:0 1 200px; min-width:140px; }
		.rp-state { font-size:12px; }
		.rp-state.rp-warn { color:var(--text-on-orange, #b25e09); font-weight:600; }
		.rp-bulk { display:flex; flex-wrap:wrap; align-items:center; gap:8px; margin-bottom:8px; padding:6px 10px; border-radius:8px; background:var(--subtle-fg, var(--control-bg)); }
		.rp-bulk label { margin:0; }
		.rp-bulk select { width:auto; min-width:160px; }
		.rp-hint { font-size:12px; margin:0 0 10px; }
		.rp-wrap { overflow:auto; max-height:calc(100vh - 260px); border:1px solid var(--border-color); border-radius:8px; }
		.rp-table { width:100%; border-collapse:separate; border-spacing:0; font-size:13px; }
		.rp-table th, .rp-table td { border-bottom:1px solid var(--border-color); padding:4px 8px; background:var(--card-bg); }
		.rp-table thead th { position:sticky; top:0; z-index:2; vertical-align:bottom; background:var(--subtle-fg, var(--control-bg)); }
		.rp-table .rp-item { position:sticky; inset-inline-start:0; z-index:1; min-width:180px; max-width:280px; }
		.rp-table thead .rp-item { z-index:3; }
		.rp-tick-th, .rp-tick-td { width:28px; text-align:center; }
		.rp-iname { font-weight:600; }
		.rp-code { font-size:11px; color:var(--text-muted); }
		.rp-uom { white-space:nowrap; color:var(--text-muted); }
		.rp-cname { font-weight:700; white-space:nowrap; }
		.rp-ctypes { font-size:11px; font-weight:400; color:var(--text-muted); white-space:nowrap; }
		.rp-num { text-align:end; min-width:110px; }
		.rp-wh { min-width:170px; white-space:nowrap; }
		.rp-na { color:var(--text-muted); text-align:center; }
		.rp-in, .rp-sel { border:1px solid transparent; border-radius:6px; background:var(--control-bg); padding:3px 8px; color:var(--text-color); }
		.rp-in { width:100px; text-align:end; font-variant-numeric:tabular-nums; }
		.rp-sel { max-width:160px; }
		.rp-in:focus, .rp-sel:focus { outline:none; border-color:var(--primary, #2490ef); background:var(--card-bg); }
		.rp-in::placeholder { color:var(--text-muted); opacity:.55; }
		.rp-other { margin-inline-start:4px; font-size:12px; }
		.rp-avail { font-variant-numeric:tabular-nums; }
		.rp-low { color:var(--red-600, #c92a2a); font-weight:700; }
		td.rp-dirty .rp-cell { background:var(--bg-yellow, #fff7d6); color:var(--text-on-yellow, #7a5a00); font-weight:700; }
		td.rp-bad .rp-cell { background:var(--bg-red, #fde8e8); border-color:var(--red-500, #e24c4c); }
		tr.rp-row-bad td { background:var(--bg-red, #fde8e8); }
		.rp-empty { text-align:center; padding:30px; }
		.rp-more { margin:8px 0; font-size:12px; }`;
	}
}
