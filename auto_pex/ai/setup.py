import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def setup():
	from auto_pex.patches.add_operational_policy import execute as initialize_operational_policy
	from auto_pex.patches.add_potency_policy import execute as initialize_potency_policy
	from auto_pex.patches.add_prescription_policy import execute as initialize_prescription_policy

	initialize_prescription_policy()
	initialize_potency_policy()
	initialize_operational_policy()
	if frappe.db.exists("DocType", "File"):
		create_custom_fields(
			{
				"File": [
					{
						"fieldname": "auto_pex_attachment_purpose",
						"label": "Auto Pex Attachment Purpose",
						"fieldtype": "Select",
						"options": "\nClinical Report\nPayment Proof",
						"insert_after": "attached_to_field",
						"module": "Auto Pex",
						"description": "Classify by confirmed content or upload purpose. Payment Proof is excluded from AI clinical reports; leave unknown files unclassified.",
					}
				]
			}
		)
	if frappe.db.exists("DocType", "Drug Prescription"):
		create_custom_fields(
			{
				"Drug Prescription": [
					{
						"fieldname": "auto_pex_dispensing_quantity",
						"label": "Dispensing Quantity",
						"fieldtype": "Float",
						"insert_after": "period",
						"module": "Auto Pex",
						"hidden": 1,
						"read_only": 1,
						"print_hide": 1,
						"description": "Retained for historical records only. Auto Pex does not use dispensing quantity.",
					},
					{
						"fieldname": "auto_pex_dispensing_uom",
						"label": "Dispensing Unit",
						"fieldtype": "Link",
						"options": "UOM",
						"insert_after": "auto_pex_dispensing_quantity",
						"module": "Auto Pex",
					},
				]
			}
		)
	if not frappe.db.exists("Role", "Auto Pex AI Reviewer"):
		frappe.get_doc({"doctype": "Role", "role_name": "Auto Pex AI Reviewer", "desk_access": 1}).insert(
			ignore_permissions=True
		)
	if frappe.db.exists("DocType", "Patient Encounter"):
		create_custom_fields(
			{
				"Patient Encounter": [
					{
						"fieldname": "auto_pex_notes_ready",
						"label": "Clinical notes ready for AI",
						"fieldtype": "Check",
						"default": "0",
						"no_copy": 1,
						"hidden": 1,
						"insert_after": "sr_notes",
						"module": "Auto Pex",
						"depends_on": 'eval:doc.sr_encounter_type=="Order" && doc.sr_encounter_place=="Online" && doc.sr_sales_type=="Repeat"',
						"description": "Legacy field; AI drafts are generated automatically from eligible saved clinical notes.",
					}
				]
			}
		)
