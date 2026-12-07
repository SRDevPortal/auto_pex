import frappe
from frappe.model.document import Document

from auto_pex.ai.pasted_catalog import additional_ids, validate_mapping, validate_settings_content
from auto_pex.ai.provider import validate_url
from auto_pex.ai.schema import DraftError
from auto_pex.ai.settings_policy import effective_rules


class AutoPexAISettings(Document):
	def onload(self):
		from auto_pex.ai.provider import SYSTEM_PROMPT
		from auto_pex.ai.reports import EXTRACTION_PROMPT

		self.set_onload(
			"default_prompts", {"draft_prompt": SYSTEM_PROMPT, "report_prompt": EXTRACTION_PROMPT}
		)

	def validate(self):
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
					pack["dispensing_uom"] not in (_linked_item_uoms(linked) or [])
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
