// «التقارير» (D-306): the restaurant reports, grouped, each with the question it answers.

frappe.pages["resto-reports"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Restaurant Reports"), single_column: true });
	$(page.body).html(`<style>
		.rr-title { margin: 18px 0 8px; color: var(--text-muted); font-weight: 600; }
		.rr-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 10px; }
		.rr-card { display: block; background: var(--card-bg); border: 1px solid var(--border-color); border-radius: 10px; padding: 12px 14px; color: inherit; }
		.rr-card:hover, .rr-card:focus { border-color: var(--primary); text-decoration: none; color: inherit; }
		.rr-name { font-weight: 600; }
		.rr-question { color: var(--text-muted); font-size: var(--text-sm); margin-top: 4px; }
	</style><div class="rr-body"></div>`);
	// The desk router, not a page load: the route stays right whatever the desk prefix is.
	$(page.body).on("click", ".rr-card", (e) => {
		e.preventDefault();
		frappe.set_route("query-report", $(e.currentTarget).attr("data-report"));
	});
	frappe.call("resto.resto.reports_hub.get_reports").then((r) => {
		const esc = frappe.utils.escape_html;
		$(page.body)
			.find(".rr-body")
			.html(
				(r.message || [])
					.map(
						(g) => `<h5 class="rr-title">${esc(g.group)}</h5><div class="rr-grid">${g.reports
							.map(
								(x) => `<a class="rr-card" href="/desk/query-report/${encodeURIComponent(x.report)}" data-report="${esc(x.report)}">
									<div class="rr-name">${esc(x.title)}</div>
									<div class="rr-question">${esc(x.question)}</div>
								</a>`
							)
							.join("")}</div>`
					)
					.join("") || `<p class="text-muted">${__("No reports to show")}</p>`
			);
	});
};
