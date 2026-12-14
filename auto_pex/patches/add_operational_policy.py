"""Initialize operational settings without overwriting existing site choices."""

import frappe

from auto_pex.ai.operational_policy import DEFAULT_PAYMENT_MAPPINGS, LIMITS, ROUTE_FIELDS


def execute():
	if not frappe.db.exists("DocType", "Auto Pex AI Settings"):
		return
	settings = frappe.get_single("Auto Pex AI Settings")
	if settings.get("operational_policy_initialized"):
		return
	defaults = {field: values[0] for field, values in LIMITS.items()}
	defaults.update({field: values[1] for field, values in ROUTE_FIELDS.items()})
	defaults["prescription_print_format"] = "Bharat Patient Encounter"
	stored = dict(
		frappe.db.sql(
			"select field, value from `tabSingles` where doctype=%s",
			("Auto Pex AI Settings",),
		)
	)
	for field, value in defaults.items():
		if field not in stored:
			frappe.db.set_single_value("Auto Pex AI Settings", field, value)
	for field, rows in (
		(
			"allowed_item_uoms",
			[{"uom": frappe.db.get_value("UOM", name, "name") or name} for name in ("PCS", "Nos")],
		),
		("payment_attachment_mappings", DEFAULT_PAYMENT_MAPPINGS),
	):
		if not settings.get(field):
			for values in rows:
				settings.append(field, dict(values)).db_insert()
	frappe.db.set_single_value("Auto Pex AI Settings", "operational_policy_initialized", 1)
	frappe.clear_cache(doctype="Auto Pex AI Settings")
