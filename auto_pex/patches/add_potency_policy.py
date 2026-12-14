"""Seed existing repeat behavior once, preserving all stored site choices."""

import frappe

from auto_pex.ai.settings_policy import default_potency_policy


def execute():
	if not frappe.db.exists("DocType", "Auto Pex AI Settings"):
		return
	if frappe.get_single("Auto Pex AI Settings").get("repeat_potency_initialized"):
		return
	for key, value in default_potency_policy().items():
		field = f"repeat_potency_{key}"
		stored = frappe.db.sql(
			"select value from `tabSingles` where doctype=%s and field=%s",
			("Auto Pex AI Settings", field),
		)
		if not stored:
			frappe.db.set_single_value("Auto Pex AI Settings", field, int(value))
	frappe.db.set_single_value("Auto Pex AI Settings", "repeat_potency_initialized", 1)
	frappe.clear_cache(doctype="Auto Pex AI Settings")
