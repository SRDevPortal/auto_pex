"""Editable prescribing guidance, form rules and unit defaults."""

import json
from pathlib import Path

from auto_pex.ai.operational_policy import allowed_uoms
from auto_pex.ai.repeat import validate_pack_rules
from auto_pex.ai.schema import DraftError, without_dispensing_quantity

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
QUANTITY_FIELDS = ("medication", "drug_code", "period", "dispensing_uom")
FORM_RULE_FIELDS = ("dosage_form", "dosage_meaning", "default_packs", "allow_order_override")
# Default Packs is a Frappe Int (signed SQL INT); explicit order counts use MAX_PACK_COUNT.
MAX_FORM_DEFAULT_PACKS = 2_147_483_647


def default_potency_policy():
	return json.loads(Path(__file__).with_name("default_potency_policy.json").read_text())


def potency_policy(settings):
	"""Saved repeat substitution policy; missing fields support legacy snapshots only."""
	result = default_potency_policy()
	for key in result:
		value = settings.get(f"repeat_potency_{key}")
		if value is not None:
			result[key] = value
	if type(result["enabled"]) not in (bool, int) or result["enabled"] not in (0, 1):
		raise DraftError("Enable Repeat Potency Rule must be checked or unchecked.")
	result["enabled"] = bool(result["enabled"])
	for key in ("source_potency", "replacement_potency"):
		value = result[key]
		if type(value) is not int or not 1 <= value <= MAX_FORM_DEFAULT_PACKS:
			raise DraftError(
				"Repeat potency values must be positive whole numbers within the ERP storage limit."
			)
	if result["source_potency"] == result["replacement_potency"]:
		raise DraftError("Source Potency and Replacement Potency must be different.")
	return result


def default_prescription_policy():
	"""Installation defaults, also used to interpret legacy saved catalog snapshots."""
	return json.loads(Path(__file__).with_name("default_prescription_policy.json").read_text())


def prescription_policy(settings):
	defaults = default_prescription_policy()
	optional = settings.get("dispensing_optional")
	optional = defaults["dispensing_optional"] if optional is None else optional
	if type(optional) not in (bool, int) or optional not in (0, 1):
		raise DraftError("Dispensing Unit Is Optional must be checked or unchecked.")
	rows = settings.get("prescription_form_rules")
	rows = defaults["form_rules"] if rows is None else rows
	if not isinstance(rows, list):
		raise DraftError("Medicine Form Rules must be a table.")
	result, seen = [], set()
	for index, row in enumerate(rows, 1):
		if not callable(getattr(row, "get", None)):
			raise DraftError(f"Medicine Form Rules row {index}: invalid table row.")
		values = {key: row.get(key) for key in FORM_RULE_FIELDS}
		form = values["dosage_form"]
		if not isinstance(form, str) or not form.strip() or form.strip().casefold() in seen:
			raise DraftError(f"Medicine Form Rules row {index}: enter a unique medicine form name.")
		values["dosage_form"] = form.strip()
		seen.add(form.strip().casefold())
		if values["dosage_meaning"] not in ("Administration Schedule", "Planned Packs"):
			raise DraftError(f"Medicine Form Rules row {index}: select a valid Dosage Meaning.")
		count = values["default_packs"]
		if type(count) not in (int, float) or not 0 < count <= MAX_FORM_DEFAULT_PACKS or count != int(count):
			raise DraftError(
				f"Medicine Form Rules row {index}: Default Packs must be a positive whole number within the ERP storage limit."
			)
		values["default_packs"] = int(count)
		if type(values["allow_order_override"]) not in (bool, int) or values["allow_order_override"] not in (
			0,
			1,
		):
			raise DraftError(
				f"Medicine Form Rules row {index}: Allow Order Override must be checked or unchecked."
			)
		values["allow_order_override"] = bool(values["allow_order_override"])
		result.append(values)
	return {"dispensing_optional": bool(optional), "form_rules": result}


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
	unit_names = {unit.casefold(): unit for unit in allowed_uoms(settings)}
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
					validate_pack_rules(value, allowed_uoms(settings))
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
			raise DraftError(f"Unit Defaults row {index}: select Medication, linked Item, duration and unit.")
		pack = {key: row[key] for key in QUANTITY_FIELDS if key != "medication"}
		try:
			validate_pack_rules([pack], allowed_uoms(settings))
		except ValueError:
			raise DraftError(
				f"Unit Defaults row {index}: unit must be selected in Allowed Item Units."
			) from None
		rule = rules.setdefault(row["medication"], {})
		packs = rule.setdefault("repeat_dispensing", [])
		if any(old["drug_code"] == pack["drug_code"] and old["period"] == pack["period"] for old in packs):
			raise DraftError(
				f"Unit Defaults row {index}: duplicate Medication, Item and duration. Keep one rule in the table or Enforced Medication Rules."
			)
		if rule.get("blocked"):
			raise DraftError(
				f"Unit Defaults row {index}: this Medication is blocked by Enforced Medication Rules."
			)
		packs.append(pack)
	for rule in rules.values():
		for pack in rule.get("repeat_dispensing", []):
			pack["dispensing_uom"] = unit_names[pack["dispensing_uom"].casefold()]
	return without_dispensing_quantity(rules)
