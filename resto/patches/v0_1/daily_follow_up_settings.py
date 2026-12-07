import frappe

# The daily follow-up settings that start on (D-326), set on sites that already have Resto Settings.
DEFAULTS = {
	"attention_box": 1,
	"long_table_minutes": 90,
	"kitchen_late_minutes": 20,
	"attention_reorder": 1,
	"waste_approval_card": 1,
	"sales_month_change": 1,
	"shift_checklist": 1,
	"sold_out_enabled": 1,
	"sold_out_cashier": 1,
	"sold_out_kitchen": 1,
}


def execute():
	for field, value in DEFAULTS.items():
		if frappe.db.get_value("Singles", {"doctype": "Resto Settings", "field": field}, "value") is None:
			frappe.db.set_single_value("Resto Settings", field, value)
