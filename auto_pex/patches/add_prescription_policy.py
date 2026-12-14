"""Initialize editable policy once; never replace a site's saved choices or masters."""

import frappe

from auto_pex.ai.settings_policy import default_prescription_policy


def execute():
	if not frappe.db.exists("DocType", "Auto Pex AI Settings"):
		return
	settings = frappe.get_single("Auto Pex AI Settings")
	if settings.get("prescription_policy_initialized"):
		return
	defaults = default_prescription_policy()
	if not settings.get("prescription_form_rules"):
		for values in defaults["form_rules"]:
			row = settings.append("prescription_form_rules", values)
			row.db_insert()
	# get_single_value coerces an absent Check to 0; inspect storage to distinguish
	# a missing value from a user's deliberately unchecked setting.
	stored_optional = frappe.db.sql(
		"select value from `tabSingles` where doctype=%s and field=%s",
		("Auto Pex AI Settings", "dispensing_optional"),
	)
	if not stored_optional:
		frappe.db.set_single_value(
			"Auto Pex AI Settings", "dispensing_optional", int(defaults["dispensing_optional"])
		)
	frappe.db.set_single_value("Auto Pex AI Settings", "prescription_policy_initialized", 1)
	frappe.clear_cache(doctype="Auto Pex AI Settings")
