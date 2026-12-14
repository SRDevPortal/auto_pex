import frappe
from frappe.model.document import Document

from auto_pex.ai import audit_storage, history, prescriptions
from auto_pex.ai.workflow import EDITABLE, check_reviewer, proposal_from_draft


class AutoPexAIDraft(Document):
	def validate(self):
		if frappe.flags.auto_pex_service_write:
			return
		check_reviewer()
		if self.is_new():
			frappe.throw("Create AI drafts using Generate AI Draft on an encounter.", frappe.PermissionError)
		before = self.get_doc_before_save()
		if not before or before.status not in ("Ready", "Needs Review"):
			frappe.throw("Only a draft awaiting review can be edited.")
		for field in self.meta.fields:
			if field.fieldname not in EDITABLE and field.fieldtype not in (
				"HTML",
				"Section Break",
				"Column Break",
			):
				if self.get(field.fieldname) != before.get(field.fieldname):
					frappe.throw(
						"Draft source, lifecycle, and audit fields cannot be edited.", frappe.PermissionError
					)
		self.check_permission("write")
		proposal = proposal_from_draft(self)
		context = audit_storage.read_json(self, "context_json")
		settings = frappe.get_single("Auto Pex AI Settings")
		prescriptions.validate_complete(
			proposal,
			audit_storage.read_json(self, "catalog_json"),
			history.source_ids(context),
			settings.max_medications,
			context,
		)

	def before_save(self):
		audit_storage.compact(self)

	def save_version(self):
		# Legacy inline evidence has already been archived. Track references and clinician
		# edits, without copying the old inline evidence into another Version record.
		before = self._doc_before_save
		values = {key: before.get(key) for key in audit_storage.FIELDS} if before else {}
		try:
			if before:
				for key in values:
					before.set(key, None)
			super().save_version()
		finally:
			if before:
				for key, value in values.items():
					before.set(key, value)

	def on_trash(self):
		frappe.throw(
			"AI draft audit records cannot be deleted through the application.", frappe.PermissionError
		)
