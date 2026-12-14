import frappe
from frappe.model.document import Document


class AutoPexAIAuditSnapshot(Document):
	def validate(self):
		if not frappe.flags.auto_pex_audit_write or not self.is_new():
			frappe.throw("Audit evidence is immutable and managed by Auto Pex.", frappe.PermissionError)

	def on_trash(self):
		frappe.throw("Audit evidence cannot be deleted through the application.", frappe.PermissionError)
