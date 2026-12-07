"""Editable prescribing guidance and deterministic quantity defaults."""

import json
import math

from auto_pex.ai.repeat import validate_pack_rules
from auto_pex.ai.schema import MAX_PACK_COUNT, DraftError

PROMPT_FIELDS = {
	"repeat_instructions": "Repeat Prescription Instructions",
	"quantity_instructions": "Quantity Instructions",
	"dosage_instructions": "Dosage and Directions Instructions",
	"review_instructions": "Review Explanation Instructions",
	"data_instructions": "Clinical Data Interpretation Instructions",
	"catalog_instructions": "Medicine Catalog Instructions",
}
BASE_PROMPT_FIELDS = {"draft_prompt": "Base Drafting Prompt", "report_prompt": "Report Reading Prompt"}
RESPONSE_LIMITS = {"draft_max_output_tokens": 6000, "report_max_output_tokens": 12000}
REQUEST_FIELDS = ("report_model", *RESPONSE_LIMITS)
QUANTITY_FIELDS = ("medication", "drug_code", "period", "dispensing_quantity", "dispensing_uom")


def response_limit(settings, field):
	value = settings.get(field)
	if value is None or value == "":
		return RESPONSE_LIMITS[field]
	if type(value) is not int or not 1000 <= value <= 32000:
		raise DraftError(f"{field} must be a whole number between 1,000 and 32,000.")
	return value


def quantity_defaults(settings):
	return [{key: row.get(key) for key in QUANTITY_FIELDS} for row in settings.get("quantity_defaults") or []]


def effective_rules(settings):
	"""Merge table rows with existing constraints; reject conflicting policy sources."""
	try:
		rules = json.loads(settings.get("medication_rules") or "{}")
		if not isinstance(rules, dict):
			raise ValueError
		for name, rule in rules.items():
			if (
				not name
				or not isinstance(rule, dict)
				or set(rule) - {"dosages", "periods", "drug_codes", "blocked", "repeat_dispensing"}
			):
				raise ValueError
			for key, value in rule.items():
				if key == "repeat_dispensing":
					validate_pack_rules(value)
				elif key == "blocked":
					if not isinstance(value, bool):
						raise ValueError
				elif not isinstance(value, list) or not all(isinstance(item, str) for item in value):
					raise ValueError
	except (ValueError, TypeError):
		raise DraftError("Enforced Medication Rules must match the documented JSON format.") from None
	for index, row in enumerate(quantity_defaults(settings), 1):
		if not all(
			isinstance(row[key], str) and row[key].strip()
			for key in ("medication", "drug_code", "period", "dispensing_uom")
		):
			raise DraftError(
				f"Quantity Defaults row {index}: select Medication, linked Item, duration and unit."
			)
		count = row["dispensing_quantity"]
		try:
			valid_count = (
				type(count) in (int, float)
				and math.isfinite(count)
				and 0 < count <= MAX_PACK_COUNT
				and count == int(count)
			)
		except OverflowError:
			valid_count = False
		if not valid_count:
			raise DraftError(
				f"Quantity Defaults row {index}: count must be a positive whole number within the ERP storage limit."
			)
		pack = {key: row[key] for key in QUANTITY_FIELDS if key != "medication"}
		pack["dispensing_quantity"] = int(count)
		try:
			validate_pack_rules([pack])
		except ValueError:
			raise DraftError(f"Quantity Defaults row {index}: unit must be PCS or Nos.") from None
		rule = rules.setdefault(row["medication"], {})
		packs = rule.setdefault("repeat_dispensing", [])
		if any(old["drug_code"] == pack["drug_code"] and old["period"] == pack["period"] for old in packs):
			raise DraftError(
				f"Quantity Defaults row {index}: duplicate Medication, Item and duration. Keep one rule in the table or Enforced Medication Rules."
			)
		if rule.get("blocked"):
			raise DraftError(
				f"Quantity Defaults row {index}: this Medication is blocked by Enforced Medication Rules."
			)
		packs.append(pack)
	return rules
