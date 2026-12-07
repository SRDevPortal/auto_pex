"""Transport schema and deterministic checks; no patient data or API calls at import."""

import hashlib
import json
import math

import frappe
from jsonschema import Draft202012Validator

TABLES = {
	"Ayurvedic Medicine": "drug_prescription",
	"Homeopathic Medicine": "sr_homeopathy_drug_prescription",
	"Allopathic Medicine": "sr_allopathy_drug_prescription",
}
NOTE_FIELDS = ("sr_complaints", "sr_observations", "sr_investigations", "sr_diagnosis", "sr_notes")
RX_FIELDS = (
	"medication",
	"drug_code",
	"dosage",
	"period",
	"dosage_form",
	"strength",
	"strength_uom",
	"dosage_by_interval",
	"interval",
	"interval_uom",
	"sr_drug_instruction",
	"comment",
	"auto_pex_dispensing_quantity",
	"auto_pex_dispensing_uom",
)
PROMPT_VERSION = "followup-v14-editable-draft-report-prompts"
# Frappe Float fields use DECIMAL(21,9): whole pack counts must fit 12 integer digits.
MAX_PACK_COUNT = 999_999_999_999


def object_schema(properties):
	return {
		"type": "object",
		"properties": properties,
		"required": list(properties),
		"additionalProperties": False,
	}


TEXT = {"type": "string"}
TEXT_LIST = {"type": "array", "items": TEXT}
ITEM_SCHEMA = object_schema(
	{
		"medication_class": {"type": "string", "enum": list(TABLES)},
		"medication": TEXT,
		"drug_code": TEXT,
		"dosage": TEXT,
		"period": TEXT,
		"dosage_form": TEXT,
		"dispensing_quantity": {"type": "number"},
		"dispensing_uom": TEXT,
		"instruction": TEXT,
		"rationale": TEXT,
		"source_ids": TEXT_LIST,
	}
)
PROPOSAL_SCHEMA = object_schema(
	{
		"outcome": {"type": "string", "enum": ["draft", "unable_to_draft"]},
		"summary": TEXT,
		"instruction": TEXT,
		"warnings": TEXT_LIST,
		"missing_information": TEXT_LIST,
		"items": {"type": "array", "items": ITEM_SCHEMA},
	}
)


class DraftError(frappe.ValidationError):
	"""Errors may contain fixed text and permitted ERP identifiers, never patient values."""


class ProposalValidationError(DraftError):
	"""Structured diagnostics contain schema field names, never rejected patient values."""

	def __init__(self, issues):
		self.issues = issues
		super().__init__(" ".join(issue_message(issue) for issue in issues))


def issue_message(issue):
	location = f"Medication row {issue['row']}" if issue.get("row") else "Proposal"
	message = f"{location}, field {issue['field']}: {issue['reason']}."
	if issue.get("allowed_values"):
		message += " Allowed values: " + ", ".join(issue["allowed_values"]) + "."
	for key, label in (("medication", "Medication"), ("source_id", "Source"), ("expected_value", "Expected")):
		if key in issue:
			message += f" {label}: {issue[key]}."
	return message


def proposal_issue(row, field, reason, **details):
	return {"row": row, "field": field, "reason": reason, **details}


def fingerprint(value):
	return hashlib.sha256(
		json.dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode()
	).hexdigest()


def matches_route(encounter):
	return all(
		str(encounter.get(key) or "").strip().lower() == expected
		for key, expected in (
			("sr_encounter_type", "order"),
			("sr_encounter_place", "online"),
			("sr_sales_type", "repeat"),
		)
	)


def encounter_snapshot(doc):
	from auto_pex.ai.reports import _attachment_refs

	fields = (
		"patient",
		"company",
		"encounter_date",
		"sr_encounter_type",
		"sr_encounter_place",
		"sr_sales_type",
		"submit_orders_on_save",
		"sr_pe_instruction",
		*NOTE_FIELDS,
	)
	result = {field: doc.get(field) for field in fields}
	result["attachment_fields"] = _attachment_refs(doc)
	result["order_items"] = [
		{
			key: row.get(key)
			for key in ("sr_item_code", "item_code", "sr_item_qty", "sr_item_rate", "qty", "rate")
		}
		for row in doc.get("sr_pe_order_items") or []
	]
	for table in TABLES.values():
		result[table] = [{key: row.get(key) for key in RX_FIELDS} for row in doc.get(table) or []]
	return result


def validate_proposal(proposal, source_ids, max_items=20):
	issues = []
	for error in Draft202012Validator(PROPOSAL_SCHEMA).iter_errors(proposal):
		path = list(error.absolute_path)
		row = path[1] + 1 if len(path) > 1 and path[0] == "items" and isinstance(path[1], int) else None
		properties = ITEM_SCHEMA["properties"] if row else PROPOSAL_SCHEMA["properties"]
		field = next((part for part in reversed(path) if part in properties), "items" if row else "response")
		if error.validator == "required":
			for required in error.validator_value:
				if required not in error.instance:
					issue = proposal_issue(row, required, "required field is missing")
					if issue not in issues:
						issues.append(issue)
		else:
			reason = {
				"type": "has an invalid type",
				"enum": "is not a permitted value",
				"additionalProperties": "contains unsupported fields",
			}.get(error.validator, "does not match the prescription schema")
			issues.append(proposal_issue(row, field, reason))
	if not isinstance(proposal, dict) or not isinstance(proposal.get("items"), list):
		raise ProposalValidationError(issues)
	items = proposal["items"]
	if len(items) > max_items or (proposal.get("outcome") == "draft" and not items):
		raise ProposalValidationError([proposal_issue(None, "items", "invalid number of medication rows")])
	if proposal.get("outcome") == "unable_to_draft" and items:
		raise ProposalValidationError(
			[proposal_issue(None, "items", "unable-to-draft responses must have no rows")]
		)
	seen = set()
	for index, row in enumerate(items, 1):
		if not isinstance(row, dict):
			continue
		quantity = row.get("dispensing_quantity")
		try:
			finite_quantity = math.isfinite(quantity) if isinstance(quantity, int | float) else False
		except OverflowError:
			finite_quantity = False
		if isinstance(quantity, int | float) and (
			not finite_quantity or isinstance(quantity, bool) or quantity <= 0
		):
			issues.append(proposal_issue(index, "dispensing_quantity", "must be a finite positive number"))
		elif (
			isinstance(quantity, int | float) and row.get("dispensing_uom") in ("PCS", "Nos") and quantity % 1
		):
			issues.append(proposal_issue(index, "dispensing_quantity", "pack count must be a whole number"))
		elif (
			isinstance(quantity, int | float)
			and row.get("dispensing_uom") in ("PCS", "Nos")
			and quantity > MAX_PACK_COUNT
		):
			issues.append(
				proposal_issue(index, "dispensing_quantity", "pack count exceeds the ERP storage limit")
			)
		for key in (
			"medication",
			"drug_code",
			"dosage",
			"period",
			"dosage_form",
			"dispensing_uom",
			"rationale",
		):
			if isinstance(row.get(key), str) and not row[key].strip():
				issues.append(proposal_issue(index, key, "required value is blank"))
		if isinstance(row.get("medication"), str):
			key = row["medication"].strip().casefold()
			if key in seen:
				issues.append(
					proposal_issue(index, "medication", "duplicate medication requires manual reconciliation")
				)
			seen.add(key)
		references = row.get("source_ids")
		if (
			isinstance(references, list)
			and all(isinstance(ref, str) for ref in references)
			and (not references or not set(references).issubset(source_ids))
		):
			issues.append(proposal_issue(index, "source_ids", "missing or unknown source references"))
	if issues:
		raise ProposalValidationError(issues)
	return proposal
