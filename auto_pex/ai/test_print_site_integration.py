"""Rollback-only print maintenance and Frappe-rendering smoke test.

Run: bench --site YOUR_LOCAL_SITE execute auto_pex.ai.test_print_site_integration.run
"""

import json
from unittest.mock import patch
from uuid import uuid4

import frappe

from auto_pex.ai import print_formats
from auto_pex.ai.test_print_formats import FIXTURE, synthetic_document


def run():
	name = "AUTO-PEX-PRINT-TEST-" + uuid4().hex[:10]
	frappe.db.savepoint("auto_pex_print_smoke")
	try:
		original = FIXTURE.read_text()
		frappe.get_doc(
			{
				"doctype": "Print Format",
				"name": name,
				"doc_type": "Patient Encounter",
				"custom_format": 1,
				"standard": "No",
				"print_format_type": "Jinja",
				"html": original,
			}
		).insert()
		with patch.object(print_formats, "FORMAT_NAME", name):
			preview = print_formats.update_bharat_print_format()
			assert preview["changed"] and preview["dry_run"]
			assert frappe.get_doc("Print Format", name).html == original
			result = print_formats.update_bharat_print_format(dry_run=False)
			assert result["changed"] and not result["dry_run"]
			saved = frappe.get_doc("Print Format", name).html
			assert saved == print_formats.patch_directions(original)
			version = frappe.get_all(
				"Version", filters={"ref_doctype": "Print Format", "docname": name}, pluck="data"
			)
			assert any(["html", original, saved] in json.loads(data).get("changed", []) for data in version)
			assert not print_formats.update_bharat_print_format(dry_run=False)["changed"]
			assert len(version) == frappe.db.count(
				"Version", {"ref_doctype": "Print Format", "docname": name}
			)
			for comment in ("Synthetic direction twice a day\nSecond line", "", None):
				rendered = frappe.render_template(
					saved,
					{"doc": synthetic_document(comment=comment, sr_drug_instruction="Legacy direction")},
				)
				assert rendered.count(comment or "Legacy direction") == 3
			frappe.db.set_value("Print Format", name, "html", "Unexpected custom layout")
			try:
				print_formats.update_bharat_print_format(dry_run=False)
			except ValueError:
				pass
			else:
				raise AssertionError("Unexpected template was not rejected")
			assert frappe.get_doc("Print Format", name).html == "Unexpected custom layout"
		return {
			"preview_save_version_idempotence": "passed",
			"frappe_render_three_classes": "passed",
			"unexpected_layout": "rejected",
			"records": "rolled back",
		}
	finally:
		frappe.db.rollback(save_point="auto_pex_print_smoke")
