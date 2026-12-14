"""Targeted, explicit maintenance for Bharat's custom prescription print format."""

import hashlib
import re

COMMENT_PREFIX = "((row.comment or '') | trim) or "
OUTPUT = '<span style="white-space: pre-line; overflow-wrap: anywhere;">{{ instr_txt | forceescape }}</span>'
ASSIGNMENT = re.compile(
	r"({%\s*set\s+instr_txt\s*=\s*)"
	r"(row\.sr_drug_instruction\s+or\s+row\.instructions\s+or\s+row\.remarks\s+or\s+"
	r"row\.custom_instruction\s+or\s+(?:\"\"|\"-\"))"
	r"(\s*%})"
)
RENDER = re.compile(r"{{\s*instr_txt\s*}}")
TABLES = ("drug_prescription", "sr_homeopathy_drug_prescription", "sr_allopathy_drug_prescription")


def patch_directions(html):
	"""Preserve the entire layout; refuse partial or unrecognized instruction blocks."""
	if not isinstance(html, str) or not html.strip():
		raise ValueError("The print format has no HTML to update.")
	if COMMENT_PREFIX in html or OUTPUT in html:
		if html.count(COMMENT_PREFIX) != 3 or html.count(OUTPUT) != 3:
			raise ValueError("The print format is only partially patched; review its instruction blocks.")
		original = html.replace(COMMENT_PREFIX, "").replace(OUTPUT, "{{ instr_txt }}")
		if patch_directions(original) != html:
			raise ValueError("The patched print format has unexpected instruction blocks.")
		return html
	if len(ASSIGNMENT.findall(html)) != 3 or len(RENDER.findall(html)) != 3:
		raise ValueError("Expected three recognized prescription instruction assignments and outputs.")
	# Each medicine class must have its own assignment and output inside its row loop.
	for table in TABLES:
		loops = re.findall(
			r"{%\s*for\s+row\s+in\s+doc\." + table + r"\s*%}(.*?){%\s*endfor\s*%}",
			html,
			re.S,
		)
		if (
			sum(len(ASSIGNMENT.findall(loop)) for loop in loops) != 1
			or sum(len(RENDER.findall(loop)) for loop in loops) != 1
		):
			raise ValueError(f"Unrecognized instruction layout for {table}; no changes were applied.")
	updated = ASSIGNMENT.sub(lambda match: match[1] + COMMENT_PREFIX + match[2] + match[3], html)
	return RENDER.sub(lambda match: OUTPUT, updated)


def update_bharat_print_format(dry_run=True):
	"""Run explicitly with bench execute on the intended site; preview by default.

	No network calls, automatic migration hook, or changes to prescriptions/settings.
	"""
	import frappe

	if type(dry_run) is not bool:
		raise ValueError("dry_run must be a Boolean.")
	from auto_pex.ai.operational_policy import policy

	settings = frappe.get_single("Auto Pex AI Settings")
	doc = frappe.get_doc("Print Format", policy(settings)["prescription_print_format"])
	doc.check_permission("write")
	if doc.doc_type != "Patient Encounter" or not doc.custom_format or doc.standard == "Yes":
		raise ValueError("Expected a custom, non-standard Patient Encounter print format.")
	before = doc.html
	after = patch_directions(before)
	changed = after != before
	if changed and not dry_run:
		# Preserve the old HTML in Frappe's Version history even if tracking was disabled.
		doc.html = after
		doc.save(ignore_version=True)
		frappe.get_doc(
			{
				"doctype": "Version",
				"ref_doctype": "Print Format",
				"docname": doc.name,
				"data": frappe.as_json({"changed": [["html", before, after]]}),
			}
		).insert(ignore_permissions=True)
	return {
		"print_format": doc.name,
		"dry_run": dry_run,
		"changed": changed,
		"before_sha256": hashlib.sha256(before.encode()).hexdigest(),
		"after_sha256": hashlib.sha256(after.encode()).hexdigest(),
	}
