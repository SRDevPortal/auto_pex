import frappe
from frappe.model.document import Document

from auto_pex.ai.operational_policy import ROUTE_FIELDS, policy
from auto_pex.ai.pasted_catalog import additional_ids, validate_mapping, validate_settings_content
from auto_pex.ai.provider import validate_url
from auto_pex.ai.schema import DraftError
from auto_pex.ai.settings_policy import effective_rules


class AutoPexAISettings(Document):
	def route_options(self):
		meta = frappe.get_meta("Patient Encounter")
		return {
			field: meta.get_field(target).options
			for field, (target, _) in ROUTE_FIELDS.items()
			if meta.get_field(target) and meta.get_field(target).fieldtype == "Select"
		}

	def before_validate(self):
		for field, options in self.route_options().items():
			self.meta.get_field(field).options = options

	def onload(self):
		from auto_pex.ai.provider import SYSTEM_PROMPT
		from auto_pex.ai.reports import EXTRACTION_PROMPT

		self.set_onload(
			"default_prompts", {"draft_prompt": SYSTEM_PROMPT, "report_prompt": EXTRACTION_PROMPT}
		)
		self.set_onload("route_options", self.route_options())

	def validate(self):
		operations = policy(self)
		meta = frappe.get_meta("Patient Encounter")
		for target, value in operations["route"].items():
			field = meta.get_field(target)
			if (
				not field
				or (field.fieldtype == "Select" and value not in (field.options or "").splitlines())
				or (field.fieldtype == "Link" and not frappe.db.exists(field.options, value))
			):
				frappe.throw(f"Select an existing encounter value for {target}.")
		for uom in operations["allowed_item_uoms"]:
			if not frappe.db.exists("UOM", uom):
				frappe.throw(f"Allowed Item Unit {uom} does not exist.")
		print_type = frappe.db.get_value("Print Format", operations["prescription_print_format"], "doc_type")
		if print_type and print_type != "Patient Encounter":
			frappe.throw("Prescription Print Format must belong to Patient Encounter.")
		rows = validate_settings_content(self, require_content=bool(self.enabled))
		for row in rows:
			validate_mapping(row)
		for name in additional_ids(self):
			validate_mapping({"medication_id": name})
		rules = effective_rules(self)
		for name, rule in rules.items():
			for pack in rule.get("repeat_dispensing", []):
				from auto_pex.ai.history import _linked_item_uoms

				medicine = validate_mapping({"medication_id": name, "drug_code": pack["drug_code"]})
				linked = next(row for row in medicine.get("linked_items") if row.item == pack["drug_code"])
				if (
					pack["dispensing_uom"] not in (_linked_item_uoms(linked, self) or [])
					or not frappe.db.exists("Prescription Duration", pack["period"])
					or ("drug_codes" in rule and pack["drug_code"] not in rule["drug_codes"])
					or ("periods" in rule and pack["period"] not in rule["periods"])
				):
					frappe.throw(
						"Repeat pack rules require a permitted linked Item, UOM and prescription duration."
					)
		for field, minimum, maximum in (
			("history_days", 1, 3650),
			("history_limit", 1, 100),
			("request_timeout", 10, 120),
			("retry_limit", 0, 2),
			("max_medications", 1, 50),
		):
			value = self.get(field)
			if value is None or not minimum <= int(value) <= maximum:
				frappe.throw(f"{field} must be between {minimum} and {maximum}.")
		if not self.enabled:
			return
		for field in (
			"eligible_status",
			"review_status",
			"approved_status",
			"model",
			"prescribing_constraints",
		):
			if not (self.get(field) or "").strip():
				frappe.throw(f"Configure {field} before enabling AI drafts.")
		if len({self.eligible_status, self.review_status, self.approved_status}) != 3:
			frappe.throw("Eligible, review, and approved statuses must be different.")
		if not self.get_password("openai_api_key", raise_exception=False):
			frappe.throw("Configure the OpenAI API key before enabling AI drafts.")
		if self.history_source == "Remote read-only API":
			try:
				validate_url(self.history_url)
			except DraftError as exc:
				frappe.throw(str(exc))
			if not self.get_password("history_authorization", raise_exception=False):
				frappe.throw("Configure the read-only history Authorization header.")
		for status in (self.eligible_status, self.review_status, self.approved_status):
			if frappe.db.get_value("SR Encounter Status", status, "is_active") == 0:
				frappe.throw("AI workflow statuses must be active.")
		if self.auto_generate:
			if not self.automation_user:
				frappe.throw("Select an automation user before enabling generation on save.")
			from auto_pex.ai.workflow import check_reviewer

			check_reviewer(self.automation_user)
