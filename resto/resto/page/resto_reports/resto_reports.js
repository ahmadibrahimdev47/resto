// «التقارير» (D-306): the restaurant reports, grouped, each with the question it answers. In resto's
// look (D-346): the question first, the report's name under it, and a search over both.

frappe.pages["resto-reports"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Restaurant Reports"), single_column: true });
	$(wrapper).addClass("rs rr-page");
	$(page.body).html(`<style>
		.rr-page { background: var(--rs-bg); }
		.rr-page .layout-main-section { background: transparent; }
		.rr-top { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px 16px; margin: 8px 0 16px; }
		.rr-sub { color: var(--rs-muted); font-size: 14px; font-weight: 700; }
		.rr-search { min-height: 44px; width: min(360px, 100%); padding: 0 14px; border-radius: var(--rs-radius-md); border: 1px solid var(--rs-line-strong);
			background: var(--rs-surface); color: var(--rs-ink); font: inherit; font-size: 15px; }
		.rr-body { display: grid; grid-template-columns: repeat(auto-fill, minmax(340px, 1fr)); gap: 12px; align-items: start; }
		.rr-grp { background: var(--rs-surface); border: 1px solid var(--rs-line); border-radius: var(--rs-radius-lg); padding: 12px 16px; min-width: 0; }
		.rr-grp h3 { display: flex; align-items: center; gap: 8px; margin: 0 0 4px; font-size: 15px; font-weight: 800; color: var(--rs-ink); }
		.rr-grp h3 i { width: 10px; height: 10px; border-radius: var(--rs-radius-pill); background: var(--rr-dot, var(--rs-busy)); flex-shrink: 0; }
		.rr-q { display: flex; align-items: center; gap: 8px; min-height: 56px; padding: 8px 0; border-bottom: 1px solid var(--rs-line); color: var(--rs-ink); text-decoration: none; }
		.rr-q:last-child { border-bottom: 0; }
		.rr-q:hover, .rr-q:focus-visible { color: var(--rs-ink); text-decoration: none; }
		.rr-q:hover b { text-decoration: underline; }
		.rr-q > span { display: flex; flex-direction: column; gap: 2px; flex: 1; min-width: 0; }
		.rr-q b { font-size: 15px; font-weight: 700; line-height: 1.45; }
		.rr-q small { font-size: 12px; color: var(--rs-muted); }
		.rr-q::after { content: "←"; color: var(--rs-muted); font-weight: 700; }
		.rr-none { color: var(--rs-muted); grid-column: 1 / -1; }
		@media (max-width: 575px) { .rr-body { grid-template-columns: 1fr; } }
	</style>
	<div class="rr-top"><span class="rr-sub">${__("Choose the question you want answered", null, "Resto Reports Hub")}</span>
		<input type="search" class="rr-search" aria-label="${__("Search the reports", null, "Resto Reports Hub")}"
			placeholder="${__("Search: sales, drawer, supplier, waste…", null, "Resto Reports Hub")}"></div>
	<div class="rr-body"></div>`);
	// The desk router, not a page load: the route stays right whatever the desk prefix is.
	$(page.body).on("click", ".rr-q", (e) => {
		e.preventDefault();
		const name = $(e.currentTarget).attr("data-report");
		// A report that needs filters to open gets them from the hub (D-346).
		const row = groups.flatMap((g) => g.reports).find((x) => x.report === name);
		if (row && row.filters) frappe.set_route("query-report", name, row.filters);
		else frappe.set_route("query-report", name);
	});
	const DOTS = ["--rs-busy", "--rs-ready", "--rs-held", "--rs-bill", "--rs-away"];
	// Letters only: no tashkeel, one form of alef, ya and ta marbuta, so «الهالك» finds «هالك».
	const norm = (s) =>
		String(s || "")
			.toLowerCase()
			.replace(/[ً-ٰٟـ]/g, "")
			.replace(/[أإآ]/g, "ا")
			.replace(/ى/g, "ي")
			.replace(/ة/g, "ه");
	let groups = [];
	const draw = () => {
		const esc = frappe.utils.escape_html;
		const q = norm($(page.body).find(".rr-search").val()).trim();
		const html = groups
			.map((g, i) => {
				const rows = g.reports.filter((x) => !q || norm(`${x.question} ${x.title} ${g.group} ${x.keywords || ""}`).includes(q));
				if (!rows.length) return "";
				return `<section class="rr-grp" style="--rr-dot: var(${DOTS[i % DOTS.length]})"><h3><i aria-hidden="true"></i>${esc(g.group)}</h3>
					${rows
						.map(
							(x) => `<a class="rr-q" href="/desk/query-report/${encodeURIComponent(x.report)}" data-report="${esc(x.report)}">
								<span><b>${esc(x.question)}</b><small>${esc(x.title)}</small></span></a>`
						)
						.join("")}</section>`;
			})
			.join("");
		$(page.body)
			.find(".rr-body")
			.html(html || `<p class="rr-none">${groups.length ? __("No report matches the search", null, "Resto Reports Hub") : __("No reports to show")}</p>`);
	};
	$(page.body).on("input", ".rr-search", draw);
	frappe.call("resto.resto.reports_hub.get_reports").then((r) => {
		groups = r.message || [];
		draw();
	});
};
